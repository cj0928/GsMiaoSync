"""Explicit support matrix. Add a capability only with a lossless adapter and round-trip test."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Capability:
    name: str
    mode: str  # sync | refresh | excluded
    reason: str


CAPABILITIES = (
    Capability("QQ 身份映射", "sync", "纯数字 QQ；忽略群聊、缓存别名"),
    Capability("游戏 UID 绑定", "sync", "按游戏合并；主 UID 冲突不静默覆盖"),
    Capability("米游社账号与 SK", "sync", "ltuid 为凭据主体；两边必须保存同一份 SK"),
    Capability("CK 派生凭据", "refresh", "由同一 SK 换取；CK 文本不同不算根凭据冲突"),
    Capability("角色面板/武器/天赋/圣遗物", "excluded", "当前版本范围外；不在同步计划中产生刷新或写入动作"),
    Capability("Miao 手动配装快照", "excluded", "GsCore 没有同语义原生消费端，保留在 Miao"),
    Capability("完整背包/材料/消耗品", "excluded", "当前两个 bot 没有共同且完整的上游数据源"),
    Capability("签到、推送、群排行、面板样式", "excluded", "属于各 bot 的本地行为或用户偏好，不属于账号事实"),
)


def render_capabilities() -> str:
    label = {"sync": "同步", "refresh": "各自刷新", "excluded": "不同步"}
    return "\n".join(f"{c.name}：{label[c.mode]}（{c.reason}）" for c in CAPABILITIES)
