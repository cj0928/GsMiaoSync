from __future__ import annotations

import hashlib, json, os, shutil, sqlite3, tempfile, time, uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

PLUGIN_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = PLUGIN_DIR / "data"
CONFIG_PATH = DATA_DIR / "config.json"

# 部署者只填两个主目录；其余路径由项目固定布局推导。
DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "gsuid_core_dir": "",
    "miao_yunzai_dir": "",
    "gscore_bot_id": "onebot",
    "backup_keep": 8,
    "lock_timeout_sec": 20,
    "event_poll_sec": 3,
    "event_max_attempts": 3,
}


def _root(value: Any) -> Path | None:
    text = str(value or "").strip()
    return Path(os.path.expandvars(os.path.expanduser(text))).resolve() if text else None


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.is_file():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update({k: raw[k] for k in DEFAULTS if k in raw})
        except (OSError, ValueError):
            pass
    gs_root = _root(cfg.get("gsuid_core_dir")); miao_root = _root(cfg.get("miao_yunzai_dir"))
    cfg["gscore_db"] = str(gs_root / "data" / "GsData.db") if gs_root else ""
    cfg["miao_db"] = str(miao_root / "data" / "db" / "data.db") if miao_root else ""
    cfg["xiaoyao_dir"] = str(miao_root / "plugins" / "xiaoyao-cvs-plugin") if miao_root else ""
    cfg["miao_sk_dir"] = str(miao_root / "plugins" / "xiaoyao-cvs-plugin" / "data" / "yaml") if miao_root else ""
    return cfg


def path_diagnostics(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for key, label in (("gsuid_core_dir", "GsCore 主目录"), ("miao_yunzai_dir", "Miao-Yunzai 主目录")):
        p = _root(cfg.get(key))
        rows.append({"key": key, "label": label, "path": str(p) if p else "<未填写>", "exists": bool(p and p.is_dir()), "source": "config.json"})
    for key, label in (("gscore_db", "GsCore 数据库（固定推导）"), ("miao_db", "Miao 数据库（固定推导）"), ("xiaoyao_dir", "xiaoyao 插件目录"), ("miao_sk_dir", "xiaoyao SK YAML 目录")):
        p = Path(cfg[key]) if cfg.get(key) else None
        rows.append({"key": key, "label": label, "path": str(p) if p else "<主目录未填写>", "exists": bool(p and p.exists()), "source": "derived"})
    return rows


def readiness(cfg: dict[str, Any]) -> dict[str, Any]:
    reasons: list[str] = []
    gs_root = _root(cfg.get("gsuid_core_dir")); miao_root = _root(cfg.get("miao_yunzai_dir"))
    if gs_root is None: reasons.append("gsuid_core_dir 未填写")
    elif not gs_root.is_dir(): reasons.append("gsuid_core_dir 不存在")
    if miao_root is None: reasons.append("miao_yunzai_dir 未填写")
    elif not miao_root.is_dir(): reasons.append("miao_yunzai_dir 不存在")
    if gs_root and gs_root.is_dir() and not Path(cfg["gscore_db"]).is_file(): reasons.append("缺少 GsCore 固定路径 data/GsData.db")
    if miao_root and miao_root.is_dir() and not Path(cfg["miao_db"]).is_file(): reasons.append("缺少 Miao 固定路径 data/db/data.db")
    xy = Path(cfg["xiaoyao_dir"]) if cfg.get("xiaoyao_dir") else None
    if miao_root and miao_root.is_dir():
        if xy is None or not xy.is_dir(): reasons.append("未检测到 xiaoyao-cvs-plugin")
        elif not (xy / "index.js").is_file() or not (xy / "apps").is_dir(): reasons.append("xiaoyao-cvs-plugin 安装不完整")
    if not bool(cfg.get("enabled", True)): reasons.append("配置 enabled=false")
    return {"ready": not reasons, "reasons": reasons}


@contextmanager
def sync_lock(cfg: dict[str, Any]) -> Iterator[None]:
    DATA_DIR.mkdir(parents=True, exist_ok=True); lock = DATA_DIR / "sync.lock"
    deadline = time.monotonic() + float(cfg.get("lock_timeout_sec", 20))
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY); os.write(fd, str(os.getpid()).encode()); os.close(fd); break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > max(300, float(cfg.get("lock_timeout_sec", 20)) * 15):
                    lock.unlink(missing_ok=True); continue
            except OSError: pass
            if time.monotonic() >= deadline: raise TimeoutError("另一个互通任务正在执行")
            time.sleep(0.1)
    try: yield
    finally:
        try: lock.unlink()
        except OSError: pass


def _sqlite_copy(src: Path, dst: Path) -> None:
    with closing(sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True, timeout=10)) as source, closing(sqlite3.connect(str(dst))) as target:
        source.backup(target)


def backup(cfg: dict[str, Any]) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + f"-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    dest = DATA_DIR / "backups" / stamp; dest.mkdir(parents=True, exist_ok=False)
    for name, key in (("gscore.db", "gscore_db"), ("miao.db", "miao_db")):
        src = Path(cfg[key])
        if not src.is_file(): raise FileNotFoundError(src)
        _sqlite_copy(src, dest / name)
        try: os.chmod(dest / name, 0o600)
        except OSError: pass
    sk = Path(cfg["miao_sk_dir"])
    if sk.is_dir(): shutil.copytree(sk, dest / "miao-sk", dirs_exist_ok=True)
    (dest / "manifest.json").write_text(json.dumps({"created_at": datetime.now(timezone.utc).isoformat(), "files": [p.name for p in dest.iterdir()]}, ensure_ascii=False, indent=2), encoding="utf-8")
    backups = sorted(p for p in (DATA_DIR / "backups").iterdir() if p.is_dir())
    keep = max(1, min(int(cfg.get("backup_keep", 8)), 50))
    for old in backups[:-keep]: shutil.rmtree(old)
    return dest


def plan_id(safe_plan: dict[str, Any]) -> str:
    # Plan IDs bind to executable intent only. Wall-clock metadata/health snapshots change every run.
    material = {"actions": safe_plan.get("actions", [])}
    return hashlib.sha256(json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:12]


def save_json(name: str, value: Any) -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True); path = DATA_DIR / name
    fd, tmp = tempfile.mkstemp(prefix=".gsmiao-", suffix=".json", dir=DATA_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(value, fh, ensure_ascii=False, indent=2); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
    return path


def load_json(name: str) -> Any:
    try: return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))
    except (OSError, ValueError): return None
