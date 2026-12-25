"""GsMiaoSync: account bridge between GsCore and Miao-Yunzai."""

from gsuid_core.sv import Plugins

Plugins(name="GsMiao互通", force_prefix=[], allow_empty_prefix=True, alias=["gsmiao_sync", "gsmiao", "互通"])

from . import commands as commands  # noqa: E402,F401
from .consumer import start_background_consumer  # noqa: E402
from .gscore_hooks import start_gscore_hooks  # noqa: E402

start_background_consumer()
start_gscore_hooks()
