"""Minecraft 整合包与存档/服务器上下文跟踪及消息前缀装饰（双模式共用）。"""
from __future__ import annotations

import re
import time
from typing import Mapping


_CTRL_OR_BRACKET_RE = re.compile(r"[\x00-\x1f\x7f\[\]【】]+")
_MULTI_SPACE_RE = re.compile(r"\s+")
_VALID_SERVER_MODES = frozenset({"singleplayer", "multiplayer"})


def clean_world_field(val: object, *, max_len: int = 48) -> str:
    """清洗整合包名或存档/服务器名：去控制字符与方括号，折叠空白并限长。"""
    if val is None:
        return ""
    text = _CTRL_OR_BRACKET_RE.sub(" ", str(val))
    text = _MULTI_SPACE_RE.sub(" ", text).strip()
    return text[:max_len].strip()


def format_world_label(pack: str, world: str) -> str:
    """把整合包名与存档/服务器名拼成简洁且无歧义的标签，如 ``机械动力 / 新的世界``。"""
    p = clean_world_field(pack)
    w = clean_world_field(world)
    if p and w:
        if p.casefold() == w.casefold():
            return p
        return f"{p} / {w}"
    return p or w


def build_world_scene_addon(
    pack: str,
    world: str,
    *,
    server_mode: str = "",
    prefix_enabled: bool = True,
) -> str:
    """构造追加到 system prompt 的【当前 Minecraft 世界】说明段。"""
    p = clean_world_field(pack)
    w = clean_world_field(world)
    label = format_world_label(p, w)
    if not label:
        return ""
    lines = ["【当前 Minecraft 世界】"]
    if p:
        lines.append(f"- 整合包/版本：{p}")
    if w:
        mode_note = ""
        if server_mode == "singleplayer":
            mode_note = "（单人存档）"
        elif server_mode == "multiplayer":
            mode_note = "（多人服务器）"
        lines.append(f"- 存档/服务器：{w}{mode_note}")
    rule = (
        "- 规则：不同整合包或不同存档是互相独立的世界，哪怕存档名相同也以整合包为准区分。"
        "如果回忆起其他整合包或存档里的坐标、箱子、模组物品，你可以记得那是“别的存档发生的事”，"
        "但不要当成当前世界的现状；当前世界专属的坐标、箱子和建筑规划请优先用 numen_memory 记在本地。"
        "若本轮通过 numen_* 工具在世界里做了具体行动（如建造、采集、整理箱子、探索），"
        "最终回复中请用一两句话简短交代具体做了什么与结果，方便后续回忆。"
    )
    if prefix_enabled:
        rule += "消息开头的 [MC·...] 与【世界切换：...】是系统附带的整合包与存档标识，回复时不要复读。"
    lines.append(rule)
    return "\n".join(lines)


class WorldContextTracker:
    """跟踪当前检测到的整合包/存档状态，并在世界切换时注入分界锚点。"""

    def __init__(self) -> None:
        self.detected_pack: str = ""
        self.detected_world: str = ""
        self.server_mode: str = ""
        self.updated_at: float = 0.0
        self.last_injected_label: str = ""

    def update_from_payload(self, data: Mapping) -> tuple[bool, str, str]:
        """从 /mc/chat 或 world_update 请求体提取整合包/存档信息。

        返回 ``(是否变化, 变化前检测标签, 变化后检测标签)``。
        """
        prev_label = format_world_label(self.detected_pack, self.detected_world)
        prev_mode = self.server_mode

        raw_pack = data.get("pack") if "pack" in data else data.get("pack_name")
        raw_world = data.get("world") if "world" in data else data.get("world_name")
        raw_mode = data.get("server_mode") if "server_mode" in data else data.get("mode")

        pack = clean_world_field(raw_pack)
        world = clean_world_field(raw_world)
        mode = str(raw_mode or "").strip().lower()

        if pack:
            self.detected_pack = pack
        if world:
            self.detected_world = world
        if mode in _VALID_SERVER_MODES:
            self.server_mode = mode

        new_label = format_world_label(self.detected_pack, self.detected_world)
        changed = (new_label != prev_label) or (self.server_mode != prev_mode)
        if pack or world or mode in _VALID_SERVER_MODES:
            self.updated_at = time.time()
        return changed, prev_label, new_label

    def resolve(self, manual_pack: str = "", manual_world: str = "") -> dict:
        """结合手动覆盖与自动探测结果，返回当前生效的世界信息字典。"""
        pack = clean_world_field(manual_pack) or self.detected_pack
        world = clean_world_field(manual_world) or self.detected_world
        label = format_world_label(pack, world)
        return {
            "pack": pack,
            "world": world,
            "detected_pack": self.detected_pack,
            "detected_world": self.detected_world,
            "server_mode": self.server_mode,
            "label": label,
            "updated_at": self.updated_at,
        }

    def decorate_message(
        self,
        text: str,
        *,
        manual_pack: str = "",
        manual_world: str = "",
        enabled: bool = True,
    ) -> str:
        """为即将注入对话管线的消息加上 ``[MC·整合包 / 存档]`` 前缀与切档分界提示。"""
        if not enabled or not text:
            return text
        label = self.resolve(manual_pack, manual_world)["label"]
        if not label:
            return text
        prev = self.last_injected_label
        self.last_injected_label = label
        if prev and prev != label:
            return f"【世界切换：{prev} → {label}】\n[MC·{label}] {text}"
        return f"[MC·{label}] {text}"
