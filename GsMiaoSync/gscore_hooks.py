"""GsCore native success hooks. Events contain hashes/identifiers only, never tokens."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from .adapters import GsCoreAdapter
from .consumer import event_dir
from .events import classify_refresh_error
from .storage import load_config, readiness

_INSTALLED = "__gsmiao_sync_original__"


async def _emit(kind: str, qq: str, ltuid: str, uid: str = "", result: str = "success", nonce: str = "", detail: str = "") -> None:
    try:
        cfg = load_config()
        if not readiness(cfg)["ready"] or not qq.isdigit() or not ltuid.isdigit(): return
        root = event_dir(cfg); root.mkdir(parents=True, exist_ok=True, mode=0o700)
        raw = f"{kind}\0gscore\0{qq}\0{ltuid}\0{nonce}"
        eid = hashlib.sha256(raw.encode()).hexdigest()[:24]
        ev = {"event_id": eid, "kind": kind, "source": "gscore", "qq": qq, "ltuid": ltuid, "uid": uid, "result": result, "at": time.time(), "detail_code": detail[:80]}
        target = root / f"{eid}.json"
        if target.exists(): return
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


async def _accounts_for_credential(cfg: dict[str, Any], by: dict[str, Any]) -> list[Any]:
    snap = await asyncio.to_thread(GsCoreAdapter(cfg["gscore_db"], cfg["gscore_bot_id"]).snapshot)
    wanted_uid, wanted_mys, wanted_qq = str(by.get("uid") or ""), str(by.get("mys_id") or ""), str(by.get("user_id") or "")
    out = []
    for acc in snap.values():
        if wanted_qq and acc.qq != wanted_qq: continue
        for cred in acc.credentials.values():
            if (wanted_mys and cred.ltuid == wanted_mys) or (wanted_uid and wanted_uid in acc.owned.get("gs", set())):
                out.append((acc, cred))
    return out


async def install_gscore_hooks() -> bool:
    try:
        from gsuid_core.utils.database.models import GsUser
    except Exception:
        return False
    if getattr(GsUser, _INSTALLED, False): return False
    setattr(GsUser, _INSTALLED, True)
    cfg = load_config()

    for method_name in ("update_data_by_xx", "insert_data"):
        original = getattr(GsUser, method_name)

        async def wrapped(cls: Any, *args: Any, __orig: Any = original, __name: str = method_name, **kwargs: Any) -> Any:
            ret = await __orig(*args, **kwargs)
            touched = "cookie" in kwargs or "stoken" in kwargs or __name == "insert_data"
            if ret in (0, None) and touched:
                try:
                    by = args[0] if args and isinstance(args[0], dict) else {k: kwargs[k] for k in ("user_id", "mys_id", "uid") if k in kwargs}
                    for acc, cred in await _accounts_for_credential(cfg, by):
                        await _emit("mys_login_success", acc.qq, cred.ltuid, acc.primary.get("gs", ""), nonce=cred.fingerprint().get("cookie_token", ""))
                except Exception:
                    pass
            return ret
        setattr(GsUser, method_name, classmethod(wrapped))

    try:
        mod = next((m for name, m in sys.modules.items() if name.endswith("GenshinUID.genshinuid_enka.to_data_by_mys") and m is not None), None)
        if mod is None: return True
        original_data = mod.mys_to_data

        async def wrapped_data(uid: str, *args: Any, **kwargs: Any) -> Any:
            try:
                ret = await original_data(uid, *args, **kwargs)
                result = "auth_failed" if isinstance(ret, str) and classify_refresh_error(ret) == "auth_failed" else ("success" if isinstance(ret, list) else "other_failed")
                if result in {"success", "auth_failed"}:
                    snap = await asyncio.to_thread(GsCoreAdapter(cfg["gscore_db"], cfg["gscore_bot_id"]).snapshot)
                    for acc in snap.values():
                        if uid in acc.binds.get("gs", set()):
                            for cred in acc.credentials.values():
                                kind = "panel_refresh_success" if result == "success" else "panel_refresh_auth_failed"
                                await _emit(kind, acc.qq, cred.ltuid, uid, result=result, nonce=f"{cred.fingerprint().get('cookie_token','')}:{int(time.time()//60)}")
                return ret
            except Exception as exc:
                if classify_refresh_error(exc) == "auth_failed":
                    snap = await asyncio.to_thread(GsCoreAdapter(cfg["gscore_db"], cfg["gscore_bot_id"]).snapshot)
                    for acc in snap.values():
                        if uid in acc.binds.get("gs", set()):
                            for cred in acc.credentials.values(): await _emit("panel_refresh_auth_failed", acc.qq, cred.ltuid, uid, result="auth_failed", nonce=f"{cred.fingerprint().get('cookie_token','')}:{int(time.time()//60)}", detail=str(exc))
                raise
        mod.mys_to_data = wrapped_data
    except Exception:
        pass
    return True


def start_gscore_hooks() -> None:
    try: asyncio.get_running_loop().create_task(install_gscore_hooks(), name="GsMiaoSync-gscore-hooks")
    except RuntimeError: pass
