"""Canonical account records and secret-safe serializers."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

GAMES = ("gs", "sr", "zzz", "bbb", "bb", "wd", "pp")
ALIASES = {
    "account_id": ("account_id_v2", "account_id", "stuid_v2", "stuid", "ltuid_v2", "ltuid", "login_uid_v2", "login_uid"),
    "mid": ("account_mid_v2", "ltmid_v2", "mid", "ltmid", "stmid_v2", "stmid"),
    "cookie_token": ("cookie_token_v2", "cookie_token"),
    "ltoken": ("ltoken_v2", "ltoken"),
    "stoken": ("stoken_v2", "stoken"),
}


def parse_cookie(raw: str | bytes | None) -> dict[str, str]:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    out: dict[str, str] = {}
    for chunk in str(raw or "").replace("\r", ";").replace("\n", ";").split(";"):
        if "=" not in chunk:
            continue
        key, value = chunk.split("=", 1)
        key, value = key.strip(), value.strip().strip("'\"")
        if key and value and key not in out:
            out[key] = value
    return out


def pick(fields: dict[str, str], canonical: str) -> str:
    return next((fields[a] for a in ALIASES[canonical] if fields.get(a)), "")


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16] if value else ""


@dataclass(frozen=True)
class Credential:
    ltuid: str
    kind: str = "mys"
    ck_fields: dict[str, str] = field(default_factory=dict)
    sk_fields: dict[str, str] = field(default_factory=dict)
    device: str = ""

    @property
    def account_id(self) -> str:
        return pick(self.ck_fields, "account_id") or pick(self.sk_fields, "account_id")

    def semantic(self) -> dict[str, str]:
        return {
            "account_id": self.account_id,
            "mid": pick(self.ck_fields, "mid") or pick(self.sk_fields, "mid"),
            "cookie_token": pick(self.ck_fields, "cookie_token"),
            "ltoken": pick(self.ck_fields, "ltoken") or pick(self.sk_fields, "ltoken"),
            "stoken": pick(self.sk_fields, "stoken"),
        }

    def fingerprint(self) -> dict[str, str]:
        return {k: digest(v) for k, v in self.semantic().items() if v}

    def redacted(self) -> dict[str, Any]:
        return {"ltuid": self.ltuid, "kind": self.kind, "fields": sorted(set(self.ck_fields) | set(self.sk_fields)), "hashes": self.fingerprint()}

    def miao_cookie(self) -> str:
        s = self.semantic()
        p = []
        v2 = s["cookie_token"].startswith("v2_") or bool(self.ck_fields.get("cookie_token_v2"))
        if s["account_id"]:
            p.append(f"ltuid={s['account_id']}")
            if v2: p.append(f"ltuid_v2={s['account_id']}")
        if s["mid"] and v2: p += [f"account_mid_v2={s['mid']}", f"ltmid_v2={s['mid']}"]
        if s["cookie_token"]: p.append(("cookie_token_v2=" if v2 else "cookie_token=") + s["cookie_token"])
        if s["ltoken"]:
            lv2 = s["ltoken"].startswith("v2_") or bool(self.ck_fields.get("ltoken_v2")) or bool(self.sk_fields.get("ltoken_v2"))
            p.append(("ltoken_v2=" if lv2 else "ltoken=") + s["ltoken"])
        return ";".join(p)

    def gscore_cookie(self) -> str:
        s = self.semantic(); p = []
        v2 = s["cookie_token"].startswith("v2_") or bool(self.ck_fields.get("cookie_token_v2"))
        if s["account_id"]:
            p += [f"account_id={s['account_id']}", f"ltuid={s['account_id']}"]
            if v2: p += [f"account_id_v2={s['account_id']}", f"ltuid_v2={s['account_id']}"]
        if s["cookie_token"]:
            if v2: p += [f"cookie_token={s['cookie_token']}", f"cookie_token_v2={s['cookie_token']}"]
            else: p.append(f"cookie_token={s['cookie_token']}")
        if s["ltoken"]:
            lv2 = s["ltoken"].startswith("v2_") or bool(self.ck_fields.get("ltoken_v2")) or bool(self.sk_fields.get("ltoken_v2"))
            if lv2: p += [f"ltoken={s['ltoken']}", f"ltoken_v2={s['ltoken']}"]
            else: p.append(f"ltoken={s['ltoken']}")
        if s["mid"] and v2: p += [f"account_mid_v2={s['mid']}", f"ltmid_v2={s['mid']}"]
        return ";".join(p)

    def gscore_stoken(self) -> str:
        s = self.semantic(); p = []
        if s["account_id"]: p.append(f"stuid={s['account_id']}")
        if s["stoken"]: p.append(f"stoken={s['stoken']}")
        if s["mid"]: p.append(f"mid={s['mid']}")
        return ";".join(p)


@dataclass
class Account:
    peer: str
    qq: str
    bot_id: str = ""
    primary: dict[str, str] = field(default_factory=dict)
    binds: dict[str, set[str]] = field(default_factory=lambda: {g: set() for g in GAMES})
    owned: dict[str, set[str]] = field(default_factory=lambda: {g: set() for g in GAMES})
    owned_by_credential: dict[str, dict[str, set[str]]] = field(default_factory=dict)
    credentials: dict[str, Credential] = field(default_factory=dict)


class Snapshot(dict):
    """Account map plus schema capabilities discovered from the target database."""
    def __init__(self, *args: Any, bind_games: set[str] | None = None, primary_games: set[str] | None = None, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.supported_bind_games = set(GAMES if bind_games is None else bind_games)
        self.supported_primary_games = set(GAMES if primary_games is None else primary_games)
