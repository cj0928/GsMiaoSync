"""Read-only SK validation used only when two different non-empty SKs exist."""
from __future__ import annotations

import time
from typing import Any

from .canonical import Account
from .storage import load_json, save_json

CACHE_TTL_SEC = 600


async def validate_sk(cred: Any) -> bool | None:
    """Exchange SK for a derived token. No database is modified here."""
    s = cred.semantic()
    if not (s.get("stoken") and s.get("account_id") and s.get("mid")):
        return False
    try:
        from gsuid_core.utils.api.mys_api import mys_api
        app_cookie = f"stuid={s['account_id']};stoken={s['stoken']};mid={s['mid']}"
        data = await mys_api.get_cookie_token_by_stoken(s["stoken"], s["account_id"], app_cookie)
        if isinstance(data, dict) and data.get("cookie_token") and data.get("retcode", 0) == 0:
            return True
        code = data.get("retcode") if isinstance(data, dict) else data
        if str(code) in {"-100", "-1001", "10001"}:
            return False
        # 429, captcha 1034, timeouts, maintenance and malformed replies are unknown, never invalid.
        return None
    except Exception:
        return None  # network/protocol failure is not proof that SK expired


async def check_conflicts(g: dict[str, Account], m: dict[str, Account], conflicts: list[Any]) -> dict[str, bool | None]:
    cache: dict[str, Any] = load_json("health_cache.json") or {}
    now = time.time(); result: dict[str, bool | None] = {}; dirty = False
    for action in conflicts:
        if action.kind != "conflict" or action.target != "sk": continue
        qq, lt = action.qq, str(action.detail["ltuid"])
        for peer, source in (("gscore", g), ("miao", m)):
            key = f"{qq}:{lt}:{peer}"
            cred = source[qq].credentials[lt]
            item = cache.get(key)
            if isinstance(item, dict) and item.get("stoken_hash") == cred.fingerprint().get("stoken") and now - float(item.get("at", 0)) < CACHE_TTL_SEC:
                result[key] = item.get("valid")
            else:
                valid = await validate_sk(cred); result[key] = valid
                cache[key] = {"stoken_hash": cred.fingerprint().get("stoken"), "at": now, "valid": valid}; dirty = True
    if dirty: save_json("health_cache.json", cache)
    return result
