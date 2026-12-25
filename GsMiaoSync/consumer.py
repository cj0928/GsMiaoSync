"""Background consumer for Miao native events. Only GsCore writes GsCore DB."""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .adapters import GsCoreAdapter, MiaoAdapter
from .engine import apply_miao_to_gscore, build_plan
from .events import EventLedger, event_from_dict, plan_for_event
from .health import validate_sk
from .storage import backup, load_config, readiness, save_json, sync_lock

_TASK: asyncio.Task[None] | None = None


def event_dir(cfg: dict[str, Any]) -> Path:
    return Path(cfg["miao_yunzai_dir"]) / "data" / "gsmiao-sync" / "events"


def inbox_dir(cfg: dict[str, Any]) -> Path:
    return Path(cfg["miao_yunzai_dir"]) / "data" / "gsmiao-sync" / "inbox"


def _safe_unlink(path: Path) -> None:
    try: path.unlink()
    except OSError: pass


def _archive(root: Path, name: str, processing: Path, payload: dict[str, Any]) -> None:
    dest = root / name; dest.mkdir(parents=True, exist_ok=True)
    target = dest / processing.name.split(".processing.")[0]
    os.replace(processing, target)
    # Keep diagnostics bounded; never store raw credentials in status files.
    summary = dest / "results.jsonl"
    with summary.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(), "file": target.name, **payload}, ensure_ascii=False) + "\n")


def _directive_for(action: Any, g: dict[str, Any], directive_id: str) -> dict[str, Any] | None:
    """Create a private local handoff for Miao's native adapter. Raw secrets never leave this file."""
    if action.target != "miao" or action.kind not in {"publish_sk_to_miao", "rotate_miao_credential", "refresh_derived_ck_miao", "create_miao_credential"}:
        return None
    acc = g.get(action.qq); cred = acc.credentials.get(str(action.detail["ltuid"])) if acc else None
    if cred is None: return None
    sem = cred.semantic()
    return {
        "directive_id": directive_id, "kind": "apply_credential", "qq": action.qq, "ltuid": str(action.detail["ltuid"]),
        "ck": cred.miao_cookie(),
        "sk_fields": {"stuid": sem.get("account_id", ""), "stoken": sem.get("stoken", ""), "ltoken": sem.get("ltoken", ""), "mid": sem.get("mid", "")},
        "device": cred.device,
        "uids": {game: sorted(values) for game, values in acc.owned_by_credential.get(str(action.detail["ltuid"]), {}).items() if values},
        "created_at": time.time(),
    }


def _prune_archives(root: Path, now: float | None = None) -> None:
    """Bound archived event files; diagnostics summaries remain for audit."""
    now = time.time() if now is None else now
    for folder, ttl in (("processed", 7 * 86400), ("failed", 30 * 86400)):
        base = root / folder
        if not base.is_dir(): continue
        for item in base.iterdir():
            try:
                if item.is_file() and item.name != "results.jsonl" and now - item.stat().st_mtime > ttl: item.unlink()
            except OSError: pass


async def _process_once_unlocked(cfg: dict[str, Any] | None = None, *, validator=validate_sk) -> dict[str, int]:
    cfg = cfg or load_config(); gate = readiness(cfg)
    counts = {"processed": 0, "noop": 0, "directed": 0, "retried": 0, "failed": 0}
    root = event_dir(cfg)
    if not gate["ready"] or not root.is_dir(): return counts
    max_attempts = max(1, int(cfg.get("event_max_attempts", 3)))
    # Recover claims left by a crashed process; recent claims may belong to a live worker.
    for stale in root.glob("*.processing.*"):
        try:
            if time.time() - stale.stat().st_mtime > 300:
                original_name = stale.name.split(".processing.")[0]; dest = root / original_name
                if not dest.exists(): os.replace(stale, dest)
                else: stale.unlink()
        except OSError: pass
    files = sorted(root.glob("*.json")); backed_up = False
    ledger = EventLedger()
    for original in files:
        raw: Any = None
        processing = original.with_name(original.name + f".processing.{os.getpid()}")
        try:
            os.replace(original, processing)  # atomic claim; other workers skip it
        except OSError:
            continue
        try:
            raw = json.loads(processing.read_text(encoding="utf-8")); ev = event_from_dict(raw)
            if ledger.contains(ev.event_id):
                counts["noop"] += 1; _archive(root, "processed", processing, {"event_id": ev.event_id, "kind": ev.kind, "outcome": "duplicate"}); continue
            g = await asyncio.to_thread(GsCoreAdapter(cfg["gscore_db"], cfg["gscore_bot_id"]).snapshot)
            ma = MiaoAdapter(cfg["miao_db"], cfg["miao_sk_dir"]); m = await asyncio.to_thread(ma.snapshot)
            plan = await plan_for_event(ev, g, m, validator)
            gs_actions = [a for a in plan.actions if a.target == "gscore" and a.kind in {"create_gscore_user", "add_binding", "set_primary", "create_gscore_credential", "publish_sk_to_gscore", "refresh_derived_ck_gscore"}]
            miao_actions = [a for a in plan.actions if a.target == "miao" and a.kind in {"publish_sk_to_miao", "rotate_miao_credential", "refresh_derived_ck_miao", "create_miao_credential"}]
            if (gs_actions or miao_actions) and not backed_up:
                await asyncio.to_thread(backup, cfg); backed_up = True
            if gs_actions:
                counts_applied = await asyncio.to_thread(apply_miao_to_gscore, g, m, cfg["gscore_db"], cfg["gscore_bot_id"], plan)
                if sum(counts_applied.values()) == 0:
                    raise RuntimeError("planned_gscore_action_made_no_change")
            directed = 0
            if miao_actions:
                inbox = inbox_dir(cfg); inbox.mkdir(parents=True, exist_ok=True, mode=0o700)
                for action in miao_actions:
                    directive = _directive_for(action, g, ev.event_id)
                    if directive is None: raise RuntimeError("native_directive_unavailable")
                    safe_part = f"{ev.event_id}-{action.qq}-{action.detail['ltuid']}-{action.kind}"
                    target = inbox / f"{safe_part}.json"; tmp = inbox / f".{safe_part}.{os.getpid()}.tmp"
                    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    try:
                        with os.fdopen(fd, "w", encoding="utf-8") as fh:
                            json.dump(directive, fh, ensure_ascii=False); fh.flush(); os.fsync(fh.fileno())
                        os.replace(tmp, target); directed += 1
                    finally:
                        try: tmp.unlink(missing_ok=True)
                        except OSError: pass
                counts["directed"] += directed
            outcome = "directed" if directed else ("processed" if gs_actions else "noop")
            ledger.accept(ev)
            if directed: counts["processed"] += 1  # original event is durably handed to Miao inbox
            else: counts[outcome] += 1
            _archive(root, "processed", processing, {"event_id": ev.event_id, "kind": ev.kind, "outcome": outcome, "gscore_writes": counts_applied if gs_actions else {}, "directed": directed})
        except Exception as exc:
            import re
            prior = int(match.group(1)) if (match := re.search(r"\.retry(\d+)\.json$", original.name)) else 0
            attempts = max(prior, int(raw.get("attempts", 0)) if isinstance(raw, dict) else 0) + 1
            if attempts >= max_attempts:
                try:
                    if isinstance(raw, dict): processing.write_text(json.dumps({**raw, "attempts": attempts, "last_error": type(exc).__name__}, ensure_ascii=False, indent=2), encoding="utf-8")
                    # Corrupt non-JSON input is archived byte-for-byte for diagnosis, never overwritten.
                    _archive(root, "failed", processing, {"attempts": attempts, "error": type(exc).__name__})
                except OSError: pass
                counts["failed"] += 1
            else:
                try:
                    if isinstance(raw, dict): processing.write_text(json.dumps({**raw, "attempts": attempts}, ensure_ascii=False, indent=2), encoding="utf-8")
                    base = re.sub(r"\.retry\d+", "", original.stem)
                    retry = original.with_name(f"{base}.retry{attempts}.json"); os.replace(processing, retry)
                except OSError: _safe_unlink(processing)
                counts["retried"] += 1
    _prune_archives(root)
    return counts


async def process_once(cfg: dict[str, Any] | None = None, *, validator=validate_sk) -> dict[str, int]:
    cfg = cfg or load_config()
    root = event_dir(cfg)
    if (not readiness(cfg)["ready"] or not root.is_dir()
            or (not any(root.glob("*.json")) and not any(root.glob("*.processing.*")))):
        return {"processed": 0, "noop": 0, "directed": 0, "retried": 0, "failed": 0}
    lock_ctx = sync_lock(cfg); await asyncio.to_thread(lock_ctx.__enter__)
    try: return await _process_once_unlocked(cfg, validator=validator)
    finally: await asyncio.to_thread(lock_ctx.__exit__, None, None, None)


async def run_forever() -> None:
    while True:
        try:
            cfg = load_config(); await process_once(cfg)
            try:
                from .gscore_hooks import install_gscore_hooks
                await install_gscore_hooks()
            except Exception: pass
            await asyncio.sleep(max(1.0, float(cfg.get("event_poll_sec", 3))))
        except asyncio.CancelledError: raise
        except Exception: await asyncio.sleep(5)


def start_background_consumer() -> bool:
    global _TASK
    try: loop = asyncio.get_running_loop()
    except RuntimeError: return False
    if _TASK is None or _TASK.done(): _TASK = loop.create_task(run_forever(), name="GsMiaoSync-event-consumer")
    return True
