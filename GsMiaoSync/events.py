"""Trusted native-event decisions for login and explicit panel refreshes."""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass
from typing import Awaitable, Callable

from .canonical import Account, digest
from .engine import Action, SyncPlan, build_plan
from .storage import load_json, save_json

VALID_KINDS = {"mys_login_success", "panel_refresh_success", "panel_refresh_auth_failed"}
AUTH_FAILURE_RE = re.compile(r"(-100|登录失效|登录过期|请重新登录|cookie已经失效|cookie已失效|stoken失效|stoken已失效|invalid.*cookie|invalid.*token)", re.I)


@dataclass(frozen=True)
class NativeEvent:
    event_id: str
    kind: str
    source: str              # gscore | miao
    qq: str
    ltuid: str
    uid: str = ""
    result: str = "success"  # success | auth_failed | other_failed
    at: float = 0.0
    detail_code: str = ""

    def safe(self) -> dict[str, object]:
        d = asdict(self); return d


def classify_refresh_error(error: object) -> str:
    """Only explicit authentication failures grant repair; everything else is non-auth."""
    text = str(error or "")
    if AUTH_FAILURE_RE.search(text): return "auth_failed"
    return "other_failed"


def stable_event_id(kind: str, source: str, qq: str, ltuid: str, stoken_hash: str) -> str:
    raw = "\0".join((kind, source, qq, ltuid, stoken_hash))
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


class EventLedger:
    """Bounded idempotency ledger; stores no credentials or message bodies."""
    def __init__(self, ttl_sec: int = 7 * 86400, limit: int = 2000):
        self.ttl_sec, self.limit = ttl_sec, limit
        raw = load_json("event_ledger.json") or {}
        self.items: dict[str, float] = {str(k): float(v) for k, v in raw.items() if isinstance(v, (int, float))}

    def accept(self, ev: NativeEvent) -> bool:
        now = time.time(); self.items = {k: v for k, v in self.items.items() if now - v <= self.ttl_sec}
        if ev.event_id in self.items: return False
        self.items[ev.event_id] = now
        if len(self.items) > self.limit:
            self.items = dict(sorted(self.items.items(), key=lambda kv: kv[1])[-self.limit:])
        save_json("event_ledger.json", self.items)
        return True

    def contains(self, event_id: str) -> bool:
        now = time.time()
        self.items = {k: v for k, v in self.items.items() if now - v <= self.ttl_sec}
        return event_id in self.items


Validator = Callable[[object], Awaitable[bool | None]]


async def plan_for_event(ev: NativeEvent, g: dict[str, Account], m: dict[str, Account], validator: Validator) -> SyncPlan:
    """Return desired account actions; caller must apply via native target adapter.

    A successful native login/refresh proves only that side. A different SK on
    the peer is validated read-only before any replacement is allowed.
    """
    if ev.kind not in VALID_KINDS or ev.source not in {"gscore", "miao"}: raise ValueError("unsupported_event")
    if ev.kind == "panel_refresh_auth_failed" and ev.result != "auth_failed": raise ValueError("failure_event_not_confirmed_auth")
    source = g if ev.source == "gscore" else m
    peer_name = "miao" if ev.source == "gscore" else "gscore"
    peer = m if ev.source == "gscore" else g
    if ev.qq not in source or ev.ltuid not in source[ev.qq].credentials:
        raise ValueError("event_credential_not_in_native_snapshot")
    cred = source[ev.qq].credentials[ev.ltuid]; shash = cred.fingerprint().get("stoken", "")
    if not shash: raise ValueError("event_has_no_stoken")

    health: dict[str, bool | None] = {}
    peer_cred = peer.get(ev.qq, Account(peer_name, ev.qq)).credentials.get(ev.ltuid)
    if ev.kind in {"mys_login_success", "panel_refresh_success"}:
        health[f"{ev.qq}:{ev.ltuid}:{ev.source}"] = True
        if peer_cred:
            phash = peer_cred.fingerprint().get("stoken", "")
            if phash != shash: health[f"{ev.qq}:{ev.ltuid}:{peer_name}"] = await validator(peer_cred)
        # If peer is missing, build_plan creates the missing peer account from this valid session.
    else:
        # Refresh says source auth failed; confirm its current SK is really invalid.
        health[f"{ev.qq}:{ev.ltuid}:{ev.source}"] = await validator(cred)
        if peer_cred:
            health[f"{ev.qq}:{ev.ltuid}:{peer_name}"] = await validator(peer_cred)
    # A native event authorizes work for exactly one QQ/ltuid, never a library-wide sweep.
    gs = {ev.qq: g[ev.qq]} if ev.qq in g else {}
    ms = {ev.qq: m[ev.qq]} if ev.qq in m else {}
    plan = build_plan(gs, ms, [], health)
    # Even within one QQ, a credential event authorizes only its ltuid session.
    plan.actions = [a for a in plan.actions if str(a.detail.get("ltuid", ev.ltuid)) == str(ev.ltuid)]
    return plan


def event_from_dict(raw: dict[str, object]) -> NativeEvent:
    allowed = {k: raw.get(k, "") for k in NativeEvent.__dataclass_fields__}
    ev = NativeEvent(**allowed)  # type: ignore[arg-type]
    if ev.kind not in VALID_KINDS or ev.source not in {"gscore", "miao"}: raise ValueError("unsupported_event")
    if not re.fullmatch(r"[1-9][0-9]{4,14}", ev.qq) or not str(ev.ltuid).isdigit(): raise ValueError("bad_identity")
    if ev.result not in {"success", "auth_failed", "other_failed"}: raise ValueError("bad_result")
    if ev.kind == "panel_refresh_auth_failed" and ev.result != "auth_failed": raise ValueError("bad_failure_result")
    if not re.fullmatch(r"[0-9a-f]{16,64}", ev.event_id): raise ValueError("bad_event_id")
    return ev
