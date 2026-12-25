"""Read-only adapters. They never log raw credential columns."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import yaml

from .canonical import GAMES, Account, Credential, Snapshot, parse_cookie, pick

QQ_RE = re.compile(r"^[1-9][0-9]{4,14}$")
INVALID_CREDENTIAL_STATUSES = {"error", "invalid", "expired", "failed"}


class _ClosingConnection(sqlite3.Connection):
    """sqlite3.Connection's context manager commits but does not close on Windows."""

    def __exit__(self, exc_type, exc, tb):  # type: ignore[no-untyped-def]
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def _connect_ro(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(path)
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5, factory=_ClosingConnection)
    con.row_factory = sqlite3.Row
    return con


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    return con.execute("select 1 from sqlite_master where type='table' and name=?", (name,)).fetchone() is not None


def _split_uids(raw: Any) -> set[str]:
    if raw is None:
        return set()
    return {x for x in str(raw).split("_") if x.isdigit()}


class GsCoreAdapter:
    def __init__(self, db_path: str | Path, bot_id: str = "onebot"):
        self.path = Path(db_path)
        self.bot_id = bot_id

    def snapshot(self) -> dict[str, Account]:
        accounts: dict[str, Account] = Snapshot()
        with _connect_ro(self.path) as con:
            for table in ("gsuser", "gsbind"):
                if not _table_exists(con, table):
                    raise ValueError(f"GsCore 数据库缺少 {table} 表")
            bind_cols = {r[1] for r in con.execute("pragma table_info(gsbind)")}
            user_cols = {r[1] for r in con.execute("pragma table_info(gsuser)")}
            accounts.supported_bind_games = {g for g in GAMES if ("uid" if g == "gs" else g + "_uid") in bind_cols}
            accounts.supported_primary_games = {g for g in GAMES if ("uid" if g == "gs" else g + "_uid") in user_cols}
            for row in con.execute("select * from gsuser where bot_id=?", (self.bot_id,)):
                qq = str(row["user_id"] or "")
                if not QQ_RE.fullmatch(qq):
                    continue
                d = dict(row)
                status = str(d.get("status") or "").strip().lower()
                if status in INVALID_CREDENTIAL_STATUSES:
                    # Never republish records GsCore already marked invalid (historical stale rows included).
                    continue
                acc = accounts.setdefault(qq, Account("gscore", qq, self.bot_id))
                ck = parse_cookie(d.get("cookie"))
                sk = parse_cookie(d.get("stoken"))
                cred_hint = str(d.get("mys_id") or "").strip()
                ltuid = cred_hint if cred_hint.isdigit() else (pick(ck, "account_id") or pick(sk, "account_id"))
                if ltuid and (ck or sk):
                    acc.credentials[ltuid] = Credential(ltuid, "mys", ck, sk, str(d.get("device_id") or ""))
                    acc.owned_by_credential.setdefault(ltuid, {g: set() for g in GAMES})
                for game in GAMES:
                    column = "uid" if game == "gs" else game + "_uid"
                    value = str(d.get(column) or "").strip()
                    if value.isdigit():
                        acc.primary[game] = value
                        acc.owned[game].add(value)
                        if ltuid in acc.owned_by_credential: acc.owned_by_credential[ltuid][game].add(value)
            primary_seen: dict[tuple[str, str], str] = {}
            for row in con.execute("select * from gsbind where bot_id=?", (self.bot_id,)):
                qq = str(row["user_id"] or "")
                if not QQ_RE.fullmatch(qq):
                    continue
                acc = accounts.setdefault(qq, Account("gscore", qq, self.bot_id))
                for game in GAMES:
                    column = "uid" if game == "gs" else game + "_uid"
                    if column not in row.keys():
                        continue
                    for uid in _split_uids(row[column]):
                        acc.binds[game].add(uid)
                        primary_seen.setdefault((qq, game), uid)  # first is GsCore primary
            for (qq, game), uid in primary_seen.items():
                accounts[qq].primary.setdefault(game, uid)
            if _table_exists(con, "gsuid"):
                for row in con.execute("select * from gsuid"):
                    main = str(row["main_uid"] or "")
                    game = str(row["game_name"] or "gs")
                    if game not in GAMES:
                        continue
                    aliases = {str(row[k]) for k in ("uid_1", "uid_2", "uid_3", "uid_4") if k in row.keys() and row[k]}
                    for acc in accounts.values():
                        if main in acc.binds[game]:
                            acc.owned[game].update(x for x in aliases if x.isdigit())
        return accounts


class MiaoAdapter:
    def __init__(self, db_path: str | Path, sk_dir: str | Path):
        self.path = Path(db_path)
        self.sk_dir = Path(sk_dir)
        self.warnings: list[str] = []

    def _read_sk(self, qq: str) -> dict[str, dict[str, str]]:
        path = self.sk_dir / f"{qq}.yaml"
        if not path.is_file():
            return {}
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            self.warnings.append(f"Miao SK YAML 无法读取：{qq}（{type(exc).__name__}）")
            return {}
        if not isinstance(data, dict):
            return {}
        by_account: dict[str, dict[str, str]] = {}
        for entry in data.values():
            if not isinstance(entry, dict):
                continue
            entry = {str(k): str(v) for k, v in entry.items() if v is not None and str(v) != ""}
            current = entry.get("stoken_v2") or entry.get("stoken") or ""
            if not current:
                continue
            owner = str(entry.get("stuid_v2") or entry.get("stuid") or entry.get("account_id") or "")
            if not owner.isdigit():
                self.warnings.append(f"Miao SK YAML 条目缺少归属 ltuid，已跳过：{qq}")
                continue
            previous = by_account.get(owner)
            if previous and (previous.get("stoken_v2") or previous.get("stoken")) != current:
                self.warnings.append(f"Miao SK YAML 同一账号存在冲突 Stoken，已采用第一条：{qq}/{owner}")
                continue
            by_account.setdefault(owner, entry)
        return by_account

    def snapshot(self) -> dict[str, Account]:
        accounts: dict[str, Account] = Snapshot()
        with _connect_ro(self.path) as con:
            for table in ("Users", "MysUsers"):
                if not _table_exists(con, table):
                    raise ValueError(f"Miao 数据库缺少 {table} 表")
            for row in con.execute("select * from Users"):
                qq = str(row["id"] or "")
                if str(row["type"] or "qq").lower() != "qq" or not QQ_RE.fullmatch(qq):
                    continue
                acc = accounts.setdefault(qq, Account("miao", qq))
                try:
                    games = json.loads(row["games"] or "{}") or {}
                except (TypeError, ValueError):
                    self.warnings.append(f"Miao Users.games JSON 损坏：{qq}")
                    games = {}
                for game in GAMES:
                    gd = games.get(game) if isinstance(games, dict) else None
                    if not isinstance(gd, dict):
                        continue
                    primary = str(gd.get("uid") or "")
                    if primary.isdigit(): acc.primary[game] = primary
                    registered = gd.get("data") or {}
                    if isinstance(registered, dict):
                        for uid, item in registered.items():
                            value = str(item.get("uid") if isinstance(item, dict) else uid)
                            if value.isdigit(): acc.binds[game].add(value)
                ltuids = [x.strip() for x in str(row["ltuids"] or "").split(",") if x.strip().isdigit()]
                sk_by_account = self._read_sk(qq)
                for ltuid in ltuids:
                    m = con.execute("select * from MysUsers where ltuid=?", (int(ltuid),)).fetchone()
                    if m is None:
                        self.warnings.append(f"Miao 用户引用了不存在的米游社账号：{qq}")
                        continue
                    ck = parse_cookie(m["ck"])
                    sk_for_account = sk_by_account.get(str(ltuid), {})
                    acc.credentials[ltuid] = Credential(ltuid, str(m["type"] or "mys"), ck, sk_for_account, str(m["device"] or ""))
                    try:
                        owned = json.loads(m["uids"] or "{}") or {}
                    except (TypeError, ValueError):
                        self.warnings.append(f"Miao MysUsers.uids JSON 损坏：{ltuid}")
                        owned = {}
                    if isinstance(owned, dict):
                        per_cred = acc.owned_by_credential.setdefault(ltuid, {g: set() for g in GAMES})
                        for game in GAMES:
                            vals = owned.get(game) or []
                            if isinstance(vals, list):
                                clean = {str(x) for x in vals if str(x).isdigit()}
                                acc.owned[game].update(clean); per_cred[game].update(clean)
                # Miao 的 CK-Uid 绑定包含账号拥有的 UID；注册 UID 只来自 games.data。
                for game in GAMES:
                    acc.binds[game].update(acc.owned[game])
        return accounts
