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
from .events import event_from_dict, plan_for_event
from .health import validate_sk
from .storage import load_config, readiness, save_json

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
        "ck": cred.miao_cookie(), "sk_fields": cred.sk_fields, "device": cred.device,
        "uids": {game: sorted(acc.owned[game]) for game in acc.owned if acc.owned[game]},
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


async def process_once(cfg: dict[str, Any] | None = None, *, validator=validate_sk) -> dict[str, int]:
    cfg = cfg or load_config(); gate = readiness(cfg)
    counts = {"processed": 0, "noop": 0, "directed": 0, "retried": 0, "failed": 0}
    root = event_dir(cfg)
    if not gate["ready"] or not root.is_dir(): return counts
    max_attempts = max(1, int(cfg.get("event_max_attempts", 3)))
    for original in sorted(root.glob("*.json")):
        raw: Any = None
        processing = original.with_name(original.name + f".processing.{os.getpid()}")
        try:
            os.replace(original, processing)  # atomic claim; other workers skip it
        except OSError:
            continue
        try:
            raw = json.loads(processing.read_text(encoding="utf-8")); ev = event_from_dict(raw)
            if ev.source != "miao": raise ValueError("consumer_only_accepts_miao_events")
            g = GsCoreAdapter(cfg["gscore_db"], cfg["gscore_bot_id"]).snapshot()
            ma = MiaoAdapter(cfg["miao_db"], cfg["miao_sk_dir"]); m = ma.snapshot()
            plan = await plan_for_event(ev, g, m, validator)
            gs_actions = [a for a in plan.actions if a.target == "gscore" and a.kind in {"create_gscore_user", "add_binding", "set_primary", "create_gscore_credential", "publish_sk_to_gscore", "refresh_derived_ck_gscore"}]
            if gs_actions:
                counts_applied = apply_miao_to_gscore(g, m, cfg["gscore_db"], cfg["gscore_bot_id"], plan)
                if sum(counts_applied.values()) == 0:
                    raise RuntimeError("planned_gscore_action_made_no_change")
            miao_actions = [a for a in plan.actions if a.target == "miao" and a.kind in {"publish_sk_to_miao", "rotate_miao_credential", "refresh_derived_ck_miao", "create_miao_credential"}]
            directed = 0
            if miao_actions:
                inbox = inbox_dir(cfg); inbox.mkdir(parents=True, exist_ok=True, mode=0o700)
                for action in miao_actions:
                    directive = _directive_for(action, g, ev.event_id)
                    if directive is None: raise RuntimeError("native_directive_unavailable")
                    target = inbox / f"{ev.event_id}.json"; tmp = inbox / f".{ev.event_id}.{os.getpid()}.tmp"
                    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        json.dump(directive, fh, ensure_ascii=False); fh.flush(); os.fsync(fh.fileno())
                    os.replace(tmp, target); directed += 1
                counts["directed"] += directed
            outcome = "directed" if directed else ("processed" if gs_actions else "noop")
            if directed: counts["processed"] += 1  # original event is durably handed to Miao inbox
            else: counts[outcome] += 1
            _archive(root, "processed", processing, {"event_id": ev.event_id, "kind": ev.kind, "outcome": outcome, "gscore_writes": counts_applied if gs_actions else {}, "directed": directed})
        except Exception as exc:
            attempts = int(raw.get("attempts", 0)) + 1 if isinstance(raw, dict) else 1
            if attempts >= max_attempts:
                raw = raw if isinstance(raw, dict) else {}; raw["attempts"] = attempts; raw["last_error"] = type(exc).__name__
                try: processing.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8"); _archive(root, "failed", processing, {"attempts": attempts, "error": type(exc).__name__})
                except OSError: pass
                counts["failed"] += 1
            else:
                try:
                    raw = raw if isinstance(raw, dict) else {}; raw["attempts"] = attempts
                    processing.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
                    retry = original.with_name(f"{original.stem}.retry{attempts}.json"); os.replace(processing, retry)
                except OSError: _safe_unlink(processing)
                counts["retried"] += 1
    _prune_archives(root)
    return counts


async def run_forever() -> None:
    while True:
        try:
            cfg = load_config(); await process_once(cfg)
            await asyncio.sleep(max(1.0, float(cfg.get("event_poll_sec", 3))))
        except asyncio.CancelledError: raise
        except Exception: await asyncio.sleep(5)


def start_background_consumer() -> bool:
    global _TASK
    try: loop = asyncio.get_running_loop()
    except RuntimeError: return False
    if _TASK is None or _TASK.done(): _TASK = loop.create_task(run_forever(), name="GsMiaoSync-event-consumer")
    return True
