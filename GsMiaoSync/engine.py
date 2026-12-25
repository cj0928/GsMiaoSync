"""Planning and offline-safe writers. Reports contain hashes/counts, never secrets."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .adapters import GsCoreAdapter, MiaoAdapter
from .canonical import GAMES, Account, Credential, digest, parse_cookie

MIAO_CRED_ACTIONS = {
    "create_miao_credential", "publish_sk_to_miao", "rotate_miao_credential",
    "complete_miao_credential", "refresh_derived_ck_miao",
}
GSCORE_CRED_ACTIONS = {"create_gscore_credential", "publish_sk_to_gscore", "refresh_derived_ck_gscore"}


@dataclass
class Action:
    kind: str
    target: str
    qq: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class SyncPlan:
    actions: list[Action] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    generated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @property
    def changes(self) -> bool:
        return any(a.kind not in {"conflict", "warning", "skip", "panel_refresh_required"} for a in self.actions)

    def safe_dict(self) -> dict[str, Any]:
        return {"generated_at": self.generated_at, "warnings": self.warnings, "actions": [vars(a) for a in self.actions]}


def choose_sk_source(gscore_valid: bool | None = None, miao_valid: bool | None = None) -> str | None:
    """Choose one whole SK session; never merge fields from two sessions.

    Only a confirmed valid source may replace a confirmed invalid source.
    Both valid, any unknown state, and both invalid all wait for a later check.
    """
    if gscore_valid is True and miao_valid is False: return "gscore"
    if miao_valid is True and gscore_valid is False: return "miao"
    return None


def build_plan(g: dict[str, Account], m: dict[str, Account], miao_warnings: list[str] | None = None, health: dict[str, bool | None] | None = None) -> SyncPlan:
    plan = SyncPlan(warnings=list(miao_warnings or []))
    for qq in sorted(set(g) | set(m)):
        ga, ma = g.get(qq), m.get(qq)
        if ga and not ma:
            plan.actions.append(Action("create_miao_user", "miao", qq))
            ma = Account("miao", qq)  # plan the rest of the missing side symmetrically
        elif ma and not ga:
            if not any(c.semantic().get("stoken") and c.semantic().get("cookie_token") for c in ma.credentials.values()):
                plan.actions.append(Action("skip", "gscore", qq, {"reason": "miao_user_without_complete_credential"}))
                continue
            plan.actions.append(Action("create_gscore_user", "gscore", qq))
            ga = Account("gscore", qq, "")
        for game in GAMES:
            gb, mb = ga.binds[game] | ga.owned[game], ma.binds[game] | ma.owned[game]
            bind_games = getattr(g, "supported_bind_games", set(GAMES))
            primary_games = getattr(g, "supported_primary_games", set(GAMES))
            for uid in sorted(gb - mb):
                plan.actions.append(Action("add_binding", "miao", qq, {"game": game, "uid": uid}))
            if game in bind_games:
                for uid in sorted(mb - gb):
                    plan.actions.append(Action("add_binding", "gscore", qq, {"game": game, "uid": uid}))
            gp, mp = ga.primary.get(game, ""), ma.primary.get(game, "")
            if gp and mp and gp != mp:
                plan.actions.append(Action("conflict", "primary_uid", qq, {"game": game, "gscore": gp, "miao": mp, "reason": "different_primary_uid_kept_unchanged"}))
            elif gp and not mp and game in primary_games:
                plan.actions.append(Action("set_primary", "miao", qq, {"game": game, "uid": gp}))
            elif mp and not gp and game in primary_games and (ga.credentials or any(c.semantic().get("stoken") and c.semantic().get("cookie_token") for c in ma.credentials.values())):
                owners = [lt for lt, per in ma.owned_by_credential.items() if mp in per.get(game, set())]
                if len(owners) == 1:
                    plan.actions.append(Action("set_primary", "gscore", qq, {"game": game, "uid": mp, "ltuid": owners[0]}))
        for ltuid in sorted(set(ga.credentials) | set(ma.credentials)):
            gc, mc = ga.credentials.get(ltuid), ma.credentials.get(ltuid)
            if gc and not mc:
                if gc.semantic().get("stoken") and gc.semantic().get("cookie_token"):
                    plan.actions.append(Action("create_miao_credential", "miao", qq, {"ltuid": ltuid, "hashes": gc.fingerprint()}))
                else:
                    plan.actions.append(Action("conflict", "credential", qq, {"ltuid": ltuid, "reason": "gscore_sk_or_derived_ck_missing"}))
            elif mc and not gc:
                if mc.semantic().get("stoken") and mc.semantic().get("cookie_token"):
                    plan.actions.append(Action("create_gscore_credential", "gscore", qq, {"ltuid": ltuid, "hashes": mc.fingerprint()}))
                else:
                    plan.actions.append(Action("conflict", "credential", qq, {"ltuid": ltuid, "reason": "miao_sk_or_derived_ck_missing"}))
            elif gc and mc:
                gs, ms = gc.semantic(), mc.semantic()
                gsk, msk = gs.get("stoken", ""), ms.get("stoken", "")
                if gsk and not msk:
                    if gs.get("cookie_token"): plan.actions.append(Action("publish_sk_to_miao", "miao", qq, {"ltuid": ltuid, "stoken_hash": digest(gsk)}))
                    else: plan.actions.append(Action("conflict", "credential", qq, {"ltuid": ltuid, "reason": "gscore_derived_ck_missing"}))
                elif msk and not gsk:
                    if ms.get("cookie_token"): plan.actions.append(Action("publish_sk_to_gscore", "gscore", qq, {"ltuid": ltuid, "stoken_hash": digest(msk)}))
                    else: plan.actions.append(Action("conflict", "credential", qq, {"ltuid": ltuid, "reason": "miao_derived_ck_missing"}))
                elif gsk != msk:
                    # Two real scans issue different SKs. Never combine fields from different sessions.
                    health = health or {}
                    chosen = choose_sk_source(health.get(f"{qq}:{ltuid}:gscore"), health.get(f"{qq}:{ltuid}:miao"))
                    if chosen == "gscore" and gsk and gs.get("cookie_token"):
                        plan.actions.append(Action("publish_sk_to_miao", "miao", qq, {"ltuid": ltuid, "stoken_hash": digest(gsk), "replaces": digest(msk)}))
                    elif chosen == "miao" and msk and ms.get("cookie_token"):
                        plan.actions.append(Action("publish_sk_to_gscore", "gscore", qq, {"ltuid": ltuid, "stoken_hash": digest(msk), "replaces": digest(gsk)}))
                    else:
                        plan.actions.append(Action("conflict", "sk", qq, {"ltuid": ltuid, "gscore": digest(gsk), "miao": digest(msk), "reason": "different_sk_choose_authority", "health": {"gscore": health.get(f"{qq}:{ltuid}:gscore"), "miao": health.get(f"{qq}:{ltuid}:miao")}},))
                elif gsk and gsk == msk:
                    # CK is derived. Different CKs are fine if both exist; missing ones need native refresh.
                    if gs.get("cookie_token") and not ms.get("cookie_token"):
                        plan.actions.append(Action("refresh_derived_ck_miao", "miao", qq, {"ltuid": ltuid, "from_sk": digest(gsk)}))
                    if ms.get("cookie_token") and not gs.get("cookie_token"):
                        plan.actions.append(Action("refresh_derived_ck_gscore", "gscore", qq, {"ltuid": ltuid, "from_sk": digest(gsk)}))
    return plan


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f +00:00")


def _atomic_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".gsmiao-", suffix=".yaml", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            yaml.safe_dump(data, fh, allow_unicode=True, sort_keys=False)
            fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, path)
        try: os.chmod(path, 0o600)
        except OSError: pass
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def apply_gscore_to_miao(
    g_accounts: dict[str, Account], miao_db: str | Path, sk_dir: str | Path, plan: SyncPlan
) -> dict[str, int]:
    """Apply only planned GsCore-authoritative account changes while Miao is offline."""
    counts = {"users": 0, "bindings": 0, "credentials": 0, "sk_files": 0}
    relevant = [a for a in plan.actions if a.target == "miao" and (a.kind in MIAO_CRED_ACTIONS or a.kind in {"create_miao_user", "add_binding", "set_primary"})]
    if not relevant:
        return counts
    con = sqlite3.connect(str(miao_db), timeout=10)
    con.row_factory = sqlite3.Row
    try:
        con.execute("begin immediate")
        by_qq: dict[str, list[Action]] = {}
        for a in relevant: by_qq.setdefault(a.qq, []).append(a)
        now = _now()
        for qq, actions in by_qq.items():
            acc = g_accounts[qq]
            row = con.execute("select * from Users where id=? and type='qq'", (qq,)).fetchone()
            try: games = json.loads(row["games"] or "{}") if row else {}
            except (TypeError, ValueError): games = {}
            if not isinstance(games, dict): games = {}
            original_games = json.loads(json.dumps(games))  # safe normalized copy; never re-parse bad JSON later
            ltuids = [x for x in str(row["ltuids"] or "").split(",") if x] if row else []
            for a in actions:
                if a.kind == "add_binding":
                    game, uid = a.detail["game"], a.detail["uid"]
                    gd = games.setdefault(game, {"uid": "", "data": {}})
                    data = gd.setdefault("data", {})
                    if isinstance(data, list):  # tolerate legacy list form
                        data = {str(x.get("uid")): x for x in data if isinstance(x, dict) and x.get("uid")}
                    if uid not in data:
                        data[uid] = {"uid": uid, "type": "reg"}; counts["bindings"] += 1
                    gd["data"] = data
                    if not gd.get("uid"): gd["uid"] = acc.primary.get(game, uid)
                elif a.kind == "set_primary":
                    gd = games.setdefault(a.detail["game"], {"uid": "", "data": {}})
                    if not gd.get("uid"): gd["uid"] = a.detail["uid"]
            if row is None:
                con.execute("insert into Users(id,type,name,face,ltuids,games,data,createdAt,updatedAt) values(?,?,?,?,?,?,?,?,?)", (qq, "qq", "", "", ",".join(ltuids), json.dumps(games, ensure_ascii=False, separators=(",", ":")), "", now, now))
                counts["users"] += 1
            elif games != original_games:
                con.execute("update Users set games=?,updatedAt=? where id=? and type='qq'", (json.dumps(games, ensure_ascii=False, separators=(",", ":")), now, qq))
                counts["users"] += 1
            for a in actions:
                if a.kind not in MIAO_CRED_ACTIONS:
                    continue
                cred = acc.credentials[a.detail["ltuid"]]
                if not cred.account_id or not cred.semantic().get("cookie_token"):
                    continue
                ltuid = int(a.detail["ltuid"])
                if str(ltuid) not in ltuids: ltuids.append(str(ltuid))
                existing = con.execute("select * from MysUsers where ltuid=?", (ltuid,)).fetchone()
                old_uids = {}
                if existing:
                    try: old_uids = json.loads(existing["uids"] or "{}") or {}
                    except (TypeError, ValueError): old_uids = {}
                if not isinstance(old_uids, dict): old_uids = {}
                per_cred = acc.owned_by_credential.get(str(ltuid), {})
                for game in GAMES:
                    if per_cred.get(game):
                        old_uids[game] = sorted(set(old_uids.get(game) or []) | per_cred[game])
                uids_json = json.dumps(old_uids, ensure_ascii=False, separators=(",", ":"))
                cookie = cred.miao_cookie()
                if existing is None:
                    con.execute("insert into MysUsers(ltuid,type,ck,device,uids,createdAt,updatedAt) values(?,?,?,?,?,?,?)", (ltuid, cred.kind or "mys", cookie, cred.device or str(uuid.uuid4()), uids_json, now, now)); counts["credentials"] += 1
                else:
                    old_sem = Credential(str(ltuid), str(existing["type"] or "mys"), parse_cookie(existing["ck"]), {}, str(existing["device"] or "")).semantic()
                    new_sem = cred.semantic()
                    if any(old_sem[k] != new_sem[k] for k in ("account_id", "mid", "cookie_token", "ltoken") if new_sem[k]) or uids_json != (existing["uids"] or "{}"):
                        con.execute("update MysUsers set ck=?,uids=?,updatedAt=? where ltuid=?", (cookie, uids_json, now, ltuid)); counts["credentials"] += 1
            if ltuids:
                joined = ",".join(dict.fromkeys(ltuids))
                if row is None or joined != (row["ltuids"] or ""):
                    con.execute("update Users set ltuids=?,updatedAt=? where id=? and type='qq'", (joined, now, qq))
        con.commit()
    except Exception:
        con.rollback(); raise
    finally: con.close()

    # xiaoyao stores multiple ltuid sessions in one QQ YAML. Update only the entry owned
    # by the credential being published; never fan one account's SK out to other entries.
    sk_root = Path(sk_dir)
    for qq in {a.qq for a in relevant if a.kind in MIAO_CRED_ACTIONS}:
        acc = g_accounts[qq]
        path = sk_root / f"{qq}.yaml"
        old: dict[str, Any] = {}
        if path.is_file():
            try: loaded = yaml.safe_load(path.read_text(encoding="utf-8")); old = loaded if isinstance(loaded, dict) else {}
            except (OSError, yaml.YAMLError): old = {}
        changed = False
        allowed_ltuids = {str(a.detail["ltuid"]) for a in relevant if a.qq == qq and a.kind in MIAO_CRED_ACTIONS}
        for key, entry in list(old.items()):
            if not isinstance(entry, dict): continue
            owner = str(entry.get("stuid") or entry.get("stuid_v2") or entry.get("account_id") or "")
            if owner not in allowed_ltuids:
                continue  # conflict-protected or not approved in this plan
            cred = acc.credentials.get(owner)
            if cred is None:
                continue  # account not present on GsCore side: preserve untouched
            sem = cred.semantic()
            target = {"stuid": sem["account_id"], "stoken": sem["stoken"], "ltoken": sem["ltoken"], "mid": sem["mid"], "uid": str(entry.get("uid") or key), "userId": qq, "is_sign": True}
            for k, v in target.items():
                if v and entry.get(k) != v: entry[k] = v; changed = True
        # Create entries only for published credentials not already represented.
        owners = {str(e.get("stuid") or e.get("stuid_v2") or e.get("account_id") or "") for e in old.values() if isinstance(e, dict)}
        for action in relevant:
            if action.qq != qq or action.kind not in MIAO_CRED_ACTIONS: continue
            lt = str(action.detail["ltuid"]); cred = acc.credentials.get(lt); sem = cred.semantic() if cred else {}
            if not cred or lt in owners or not (sem.get("stoken") and sem.get("mid")): continue
            per_cred = acc.owned_by_credential.get(lt, {})
            hint = next((uid for g in ("zzz", "sr", "gs") for uid in sorted(per_cred.get(g, set())) if uid not in old), "")
            if not hint:
                continue  # ambiguous ownership is not guessed into an existing YAML
            old[hint] = {"stuid": sem["account_id"], "stoken": sem["stoken"], "ltoken": sem["ltoken"], "mid": sem["mid"], "uid": hint, "userId": qq, "is_sign": True}; changed = True
        if changed:
            _atomic_yaml(path, old); counts["sk_files"] += 1
    return counts


def apply_miao_to_gscore(g_accounts: dict[str, Account], m_accounts: dict[str, Account], gs_db: str | Path, bot_id: str, plan: SyncPlan) -> dict[str, int]:
    """Publish Miao's SK root to GsCore; CK comes from that same session and can be refreshed later."""
    counts = {"users": 0, "bindings": 0, "credentials": 0, "primary": 0}
    wanted_bind = [a for a in plan.actions if a.target == "gscore" and a.kind == "add_binding"]
    wanted_cred = [a for a in plan.actions if a.target == "gscore" and a.kind in GSCORE_CRED_ACTIONS]
    wanted_primary = [a for a in plan.actions if a.target == "gscore" and a.kind == "set_primary"]
    if not wanted_bind and not wanted_cred and not wanted_primary:
        return counts
    con = sqlite3.connect(str(gs_db), timeout=10); con.row_factory = sqlite3.Row
    try:
        con.execute("begin immediate")
        for a in wanted_primary:
            owner = str(a.detail.get("ltuid") or "")
            if not owner: continue  # ownership ambiguous: never guess a gsuser row
            col = "uid" if a.detail["game"] == "gs" else a.detail["game"] + "_uid"
            if col not in {r[1] for r in con.execute("pragma table_info(gsuser)")}: continue
            row = con.execute(f"select id,{col} from gsuser where bot_id=? and user_id=? and mys_id=? order by id", (bot_id, a.qq, owner)).fetchone()
            if row is None:
                candidates = con.execute(f"select id,{col} from gsuser where bot_id=? and user_id=? and mys_id is null order by id", (bot_id, a.qq)).fetchall()
                if len(candidates) == 1: row = candidates[0]  # unique legacy row without mys_id only
            if row is not None and not row[1]:
                con.execute(f"update gsuser set {col}=? where id=?", (str(a.detail["uid"]), row[0])); counts["primary"] += 1
        for a in wanted_bind:
            # New GsCore users are created atomically by the credential action below,
            # including all of their game bindings and ownership columns.
            if a.qq not in g_accounts:
                continue
            col = "uid" if a.detail["game"] == "gs" else a.detail["game"] + "_uid"
            if col not in {r[1] for r in con.execute("pragma table_info(gsbind)")}: continue
            row = con.execute("select id,%s from gsbind where bot_id=? and user_id=?" % col, (bot_id, a.qq)).fetchone()
            if row is None:
                # The schema is stable in supported GsCore 0.x; insert only when at least one UID is known.
                con.execute("insert into gsbind(bot_id,user_id,group_id,%s) values(?,?,?,?)" % col, (bot_id, a.qq, None, str(a.detail["uid"]))); counts["bindings"] += 1; continue
            vals = [x for x in str(row[1] or "").split("_") if x]
            if str(a.detail["uid"]) not in vals:
                vals.append(str(a.detail["uid"])); con.execute(f"update gsbind set {col}=? where id=?", ("_".join(vals), row[0])); counts["bindings"] += 1
        for a in wanted_cred:
            if a.qq not in m_accounts: continue
            cred = m_accounts[a.qq].credentials.get(a.detail["ltuid"])
            if not cred: continue
            row = con.execute("select id,cookie,stoken from gsuser where bot_id=? and user_id=? and mys_id=?", (bot_id, a.qq, a.detail["ltuid"])).fetchone()
            if row is None:
                candidates = con.execute("select id,cookie,stoken from gsuser where bot_id=? and user_id=? and mys_id is null", (bot_id, a.qq)).fetchall()
                if len(candidates) == 1: row = candidates[0]  # ambiguity is never resolved by guessing
            if row is None:
                ma = m_accounts[a.qq]; sem = cred.semantic()
                if not (sem.get("stoken") and sem.get("cookie_token")): continue
                cols = {r[1] for r in con.execute("pragma table_info(gsuser)")}
                vals = {
                    "bot_id": bot_id, "user_id": a.qq, "cookie": cred.gscore_cookie(), "stoken": cred.gscore_stoken(),
                    "mys_id": a.detail["ltuid"], "status": None, "push_switch": "off", "sign_switch": "off",
                    "sr_sign_switch": "off", "zzz_sign_switch": "off", "sr_push_switch": "off", "zzz_push_switch": "off",
                    "bbs_switch": "off", "draw_switch": "off",
                }
                for game in GAMES:
                    key = ("uid" if game == "gs" else game + "_uid")
                    if key in cols:
                        owned = ma.owned_by_credential.get(str(a.detail["ltuid"]), {}).get(game, set())
                        preferred = ma.primary.get(game)
                        vals[key] = preferred if preferred in owned else (sorted(owned)[0] if owned else None)
                keys = [k for k in vals if k in cols]
                con.execute(f"insert into gsuser({','.join(keys)}) values({','.join('?' for _ in keys)})", [vals[k] for k in keys]); counts["credentials"] += 1
                if not con.execute("select 1 from gsbind where bot_id=? and user_id=?", (bot_id, a.qq)).fetchone():
                    bvals = {"bot_id": bot_id, "user_id": a.qq, "group_id": None, "mys_id": a.detail["ltuid"]}
                    bcols = {r[1] for r in con.execute("pragma table_info(gsbind)")}
                    for game in GAMES:
                        col = "uid" if game == "gs" else game + "_uid"
                        if col in bcols and ma.binds[game]: bvals[col] = "_".join(sorted(ma.binds[game]))
                    bkeys = [k for k in bvals if k in bcols]; con.execute(f"insert into gsbind({','.join(bkeys)}) values({','.join('?' for _ in bkeys)})", [bvals[k] for k in bkeys]); counts["users"] += 1
                continue
            cookie, stoken = str(row[1] or ""), str(row[2] or "")
            changed = False
            sem = cred.semantic()
            if (not cookie or a.kind in {"publish_sk_to_gscore", "refresh_derived_ck_gscore"}) and sem.get("cookie_token"): cookie = cred.gscore_cookie(); changed = True
            if (not stoken or a.kind == "publish_sk_to_gscore") and sem.get("stoken"): stoken = cred.gscore_stoken(); changed = True
            if changed:
                con.execute("update gsuser set cookie=?,stoken=?,mys_id=coalesce(mys_id,?) where id=?", (cookie, stoken, a.detail["ltuid"], row[0])); counts["credentials"] += 1
        con.commit()
    except Exception:
        con.rollback(); raise
    finally: con.close()
    return counts
