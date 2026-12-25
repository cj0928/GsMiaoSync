from __future__ import annotations

import asyncio
import json
from collections import Counter
from typing import Any

from gsuid_core.bot import Bot
from gsuid_core.models import Event
from gsuid_core.sv import SV
from gsuid_core.logger import logger

from .adapters import GsCoreAdapter, MiaoAdapter
from .engine import apply_gscore_to_miao, apply_miao_to_gscore, build_plan
from .storage import backup, load_config, load_json, path_diagnostics, plan_id, readiness, save_json, sync_lock
from .capabilities import render_capabilities
from .health import check_conflicts
from .consumer import start_background_consumer

sv = SV("GsMiao互通", pm=6, priority=1)


def _is_master(ev: Event) -> bool:
    try:
        level = getattr(ev, "user_pm", None)
        if isinstance(level, int): return level <= 1
        root = load_config().get("gsuid_core_dir", "")
        raw = __import__("pathlib").Path(__import__("os").path.expanduser(root)) / "data" / "config.json"
        cfg = json.loads(raw.read_text(encoding="utf-8"))
        return str(ev.user_id) in {str(x) for x in cfg.get("masters", [])}
    except (OSError, ValueError):
        return False


def _snapshots(cfg: dict[str, Any]):
    g = GsCoreAdapter(cfg["gscore_db"], cfg["gscore_bot_id"]).snapshot()
    ma = MiaoAdapter(cfg["miao_db"], cfg["miao_sk_dir"]); m = ma.snapshot()
    return g, m, build_plan(g, m, ma.warnings)


async def _verified_snapshots(cfg: dict[str, Any]):
    g, m, plan = await asyncio.to_thread(_snapshots, cfg)
    conflicts = [a for a in plan.actions if a.kind == "conflict" and a.target == "sk"]
    if conflicts:
        health = await check_conflicts(g, m, conflicts)
        warnings = list(plan.warnings)
        plan = build_plan(g, m, warnings, health)
    return g, m, plan


def _summary(g: dict, m: dict, plan) -> str:
    ac = Counter(a.kind for a in plan.actions)
    return (f"GsCore 用户 {len(g)}，Miao 用户 {len(m)}；\n"
            f"待处理：绑定 {ac['add_binding']}，凭据 {sum(v for k,v in ac.items() if 'credential' in k or k.startswith('publish_sk_') or k.startswith('refresh_derived_ck_'))}，冲突 {ac['conflict']}，跳过 {ac['skip']}，警告 {len(plan.warnings)}。")


@sv.on_fullmatch(("互通状态", "gs互通状态"), block=True)
async def status(bot: Bot, ev: Event):
    if not _is_master(ev):
        await bot.send("仅主人可以查看本地账号桥状态。"); return
    start_background_consumer()
    try:
        cfg = load_config(); gate = readiness(cfg)
        if not gate["ready"]:
            await bot.send("互通同步未启动：\n" + "\n".join("• " + r for r in gate["reasons"])); return
        g, m, plan = await _verified_snapshots(cfg)
        last = load_json("last_result.json")
        text = f"本地数据桥：{'启用' if cfg.get('enabled') else '关闭（仅预检）'}\n" + _summary(g, m, plan)
        if last: text += f"\n上次应用：{last.get('at','')}，写入 {last.get('counts',{})}"
        text += "\n\n数据范围：\n" + render_capabilities()
        await bot.send(text)
    except Exception as exc:
        logger.warning(f"[GsMiaoSync] status: {type(exc).__name__}: {exc}")
        await bot.send(f"互通状态读取失败：{type(exc).__name__}")


@sv.on_fullmatch(("互通路径", "gs互通路径"), block=True)
async def paths(bot: Bot, ev: Event):
    if not _is_master(ev):
        await bot.send("仅主人可以查看本地账号桥路径。"); return
    rows = path_diagnostics(load_config())
    lines = [f"{'OK' if r['exists'] else '缺失'} [{r['source']}] {r['key']}: {r['path']}" for r in rows]
    await bot.send("\n".join(lines))


@sv.on_fullmatch(("互通预检", "gs互通预检"), block=True)
async def dry_run(bot: Bot, ev: Event):
    if not _is_master(ev):
        await bot.send("仅主人可以执行互通预检。"); return
    start_background_consumer()
    try:
        cfg = load_config(); gate = readiness(cfg)
        if not gate["ready"]:
            await bot.send("互通同步未启动：\n" + "\n".join("• " + r for r in gate["reasons"])); return
        g, m, plan = await _verified_snapshots(cfg)
        safe = plan.safe_dict(); pid = plan_id(safe); safe["plan_id"] = pid; await asyncio.to_thread(save_json, "last_plan.json", safe)
        text = _summary(g, m, plan) + f"\n预检编号：{pid}\n未写入任何数据库。"
        if plan.warnings: text += "\n" + "\n".join("⚠ " + w for w in plan.warnings[:5])
        text += f"\n确认应用：互通同步确认 {pid}"
        await bot.send(text)
    except Exception as exc:
        logger.warning(f"[GsMiaoSync] dry-run: {type(exc).__name__}: {exc}")
        await bot.send(f"互通预检失败：{type(exc).__name__}")


@sv.on_regex(r"^(?:gs)?互通同步确认\s+([0-9a-f]{12})$", block=True)
async def apply(bot: Bot, ev: Event):
    if not _is_master(ev):
        await bot.send("仅主人可以应用互通变更。"); return
    start_background_consumer()
    import re
    match = re.search(r"([0-9a-f]{12})", str(getattr(ev, "raw_text", "") or getattr(ev, "text", "")))
    provided = match.group(1) if match else ""
    cfg = load_config(); gate = readiness(cfg)
    if not gate["ready"]:
        await bot.send("互通同步未启动：\n" + "\n".join("• " + r for r in gate["reasons"])); return
    lock_ctx = sync_lock(cfg); stage = "preflight"; dest = None; m_counts = None; g_counts = None
    try:
        await asyncio.to_thread(lock_ctx.__enter__)
        try:
            g, m, plan = await _verified_snapshots(cfg)
            safe = plan.safe_dict(); current = plan_id(safe)
            if not plan.changes:
                await bot.send("预检后数据已经一致，无需写入。"); return
            if provided != current:
                await bot.send("预检编号已过期：账号数据发生了变化，请重新执行互通预检。"); return
            stage = "backup"
            dest = await asyncio.to_thread(backup, cfg)
            stage = "miao_write"
            m_counts = await asyncio.to_thread(apply_gscore_to_miao, g, cfg["miao_db"], cfg["miao_sk_dir"], plan)
            stage = "gscore_write"
            g_counts = await asyncio.to_thread(apply_miao_to_gscore, g, m, cfg["gscore_db"], cfg["gscore_bot_id"], plan)
            result = {"at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(), "plan_id": current, "backup": dest.name, "counts": {"miao": m_counts, "gscore": g_counts}}
            await asyncio.to_thread(save_json, "last_result.json", result)
            await bot.send(f"互通已应用。Miao 写入：{m_counts}；GsCore 补充：{g_counts}。\n备份：{dest.name}\n请重启两个 bot 使内存缓存重新加载；面板数据请各自刷新，不跨格式覆盖。")
        finally:
            await asyncio.to_thread(lock_ctx.__exit__, None, None, None)
    except Exception as exc:
        logger.warning(f"[GsMiaoSync] apply: {type(exc).__name__}: {exc}")
        if stage == "gscore_write" and m_counts is not None:
            await bot.send(f"互通部分失败：Miao 已写入 {m_counts}，GsCore 写入失败（{type(exc).__name__}）。请从备份 {dest.name if dest else '未知'} 恢复后再试。")
        else:
            await bot.send(f"互通应用失败于 {stage}（{type(exc).__name__}）；备份 {dest.name if dest else '尚未创建'}。")
