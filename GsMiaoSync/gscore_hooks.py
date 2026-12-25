"""GsCore native login/refresh hooks. No credential value is written to events."""
from __future__ import annotations

import asyncio, hashlib, json, os, sys, time, uuid
from typing import Any

from .adapters import GsCoreAdapter
from .consumer import event_dir, start_background_consumer
from .events import classify_refresh_error
from .storage import load_config, readiness

_LOGIN_MARK = "__gsmiao_sync_login_hooks__"
_PANEL_MARK = "__gsmiao_sync_panel_hook__"


async def _emit(kind: str, qq: str, ltuid: str, uid: str = "", result: str = "success", nonce: str = "", detail: str = "") -> None:
    try:
        cfg = load_config()
        if not readiness(cfg)["ready"] or not qq.isdigit() or not ltuid.isdigit(): return
        start_background_consumer()
        root = event_dir(cfg); root.mkdir(parents=True, exist_ok=True, mode=0o700)
        eid = hashlib.sha256(f"{kind}\0gscore\0{qq}\0{ltuid}\0{nonce}".encode()).hexdigest()[:24]
        target = root / f"{eid}.json"
        if target.exists(): return
        ev = {"event_id": eid, "kind": kind, "source": "gscore", "qq": qq, "ltuid": ltuid, "uid": uid, "result": result, "at": time.time(), "detail_code": detail[:80]}
        tmp = root / f".{eid}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(ev, fh, ensure_ascii=False); fh.flush(); os.fsync(fh.fileno())
            os.replace(tmp, target)
        finally:
            try: tmp.unlink(missing_ok=True)
            except OSError: pass
    except Exception:
        pass


def _snapshot_sync() -> tuple[dict[str, Any], dict[str, Any]]:
    cfg = load_config()
    if not readiness(cfg)["ready"]: return cfg, {}
    return cfg, GsCoreAdapter(cfg["gscore_db"], cfg["gscore_bot_id"]).snapshot()


async def _accounts_for_credential(by: dict[str, Any]) -> list[Any]:
    cfg, snap = await asyncio.to_thread(_snapshot_sync)
    wanted_uids = {str(by[k]) for k in ("uid", "sr_uid", "zzz_uid") if by.get(k)}
    wanted_mys, wanted_qq = str(by.get("mys_id") or ""), str(by.get("user_id") or "")
    out = []
    for acc in snap.values():
        if wanted_qq and acc.qq != wanted_qq: continue
        for cred in acc.credentials.values():
            owned = acc.owned_by_credential.get(cred.ltuid, {})
            if wanted_mys: matched = cred.ltuid == wanted_mys
            elif wanted_uids: matched = any(uid in owned.get(game, set()) for uid in wanted_uids for game in owned)
            elif wanted_qq: matched = len(acc.credentials) == 1
            else: matched = False
            if matched: out.append((acc, cred))
    return out


async def _accounts_owning_uid(uid: str) -> list[Any]:
    cfg, snap = await asyncio.to_thread(_snapshot_sync)
    out = []
    for acc in snap.values():
        for cred in acc.credentials.values():
            if uid in acc.owned_by_credential.get(cred.ltuid, {}).get("gs", set()): out.append((acc, cred))
    return out


def _by_from_call(args: tuple[Any, ...], kwargs: dict[str, Any], method_name: str) -> dict[str, Any]:
    by = dict(args[0]) if args and isinstance(args[0], dict) else {}
    if isinstance(kwargs.get("by"), dict): by.update(kwargs["by"])
    if method_name == "insert_data" and args and not isinstance(args[0], dict): by["user_id"] = args[0]
    by.update({k: kwargs[k] for k in ("user_id", "mys_id", "uid", "sr_uid", "zzz_uid") if k in kwargs})
    return by


def _install_login_hooks() -> bool:
    try:
        from gsuid_core.utils.database.models import GsUser
    except Exception:
        return False
    if getattr(GsUser, _LOGIN_MARK, False): return True
    setattr(GsUser, _LOGIN_MARK, True)
    for method_name in ("update_data_by_xx", "insert_data"):
        original = getattr(GsUser, method_name)

        async def wrapped(cls: Any, *args: Any, __orig: Any = original, __name: str = method_name, **kwargs: Any) -> Any:
            ret = await __orig(*args, **kwargs)
            touched = "cookie" in kwargs or "stoken" in kwargs or __name == "insert_data"
            if ret in (0, None) and touched:
                try:
                    by = _by_from_call(args, kwargs, __name)
                    for acc, cred in await _accounts_for_credential(by):
                        fp = cred.fingerprint(); sem = cred.semantic()
                        if fp.get("stoken") and fp.get("cookie_token"):
                            await _emit("mys_login_success", acc.qq, cred.ltuid, acc.primary.get("gs", ""), nonce=f"{fp['cookie_token']}:{fp['stoken']}")
                except Exception:
                    pass
            return ret
        setattr(GsUser, method_name, classmethod(wrapped))
    return True


def _install_panel_hook() -> bool:
    mod = next((m for name, m in sys.modules.items() if name.endswith("GenshinUID.genshinuid_enka.to_data_by_mys") and m is not None), None)
    if mod is None or getattr(mod, _PANEL_MARK, False): return mod is not None
    original = mod.mys_to_data
    setattr(mod, _PANEL_MARK, True)

    async def wrapped(uid: str, *args: Any, **kwargs: Any) -> Any:
        caught: BaseException | None = None
        try:
            ret = await original(uid, *args, **kwargs)
            result = "auth_failed" if isinstance(ret, str) and classify_refresh_error(ret) == "auth_failed" else ("success" if isinstance(ret, list) else "other_failed")
        except Exception as exc:
            if classify_refresh_error(exc) != "auth_failed": raise
            caught = exc; result = "auth_failed"; ret = None
        if result in {"success", "auth_failed"}:
            kind = "panel_refresh_success" if result == "success" else "panel_refresh_auth_failed"
            for acc, cred in await _accounts_owning_uid(uid):
                fp = cred.fingerprint(); await _emit(kind, acc.qq, cred.ltuid, uid, result=result, nonce=f"{fp.get('cookie_token','')}:{fp.get('stoken','')}:{int(time.time()//60)}", detail=str(caught or (ret if isinstance(ret, str) else "")))
        if caught is not None: raise caught
        return ret

    # Patch module attribute and callers that already imported the original function object.
    for module in list(sys.modules.values()):
        if module is not None and getattr(module, "mys_to_data", None) is original:
            try: setattr(module, "mys_to_data", wrapped)
            except Exception: pass
    return True


async def install_gscore_hooks() -> bool:
    login = _install_login_hooks(); panel = _install_panel_hook()
    return login and panel


def start_gscore_hooks() -> None:
    _install_login_hooks(); _install_panel_hook()
