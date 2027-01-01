"""MC 星灵桥原生平台适配器事件类：MinecraftNumenEvent。"""
from __future__ import annotations

from typing import Any

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.platform import AstrBotMessage, PlatformMetadata

from ..core.say_service import extract_chain_text


class MinecraftNumenEvent(AstrMessageEvent):
    """独立 minecraft_numen 平台的原生消息事件。

    回复直接通过 ``send()`` 走 Numen `/say` 或 `say` 发回游戏，无需借壳 QQ 平台，
    也无需经过 `on_decorating_result` 截链。
    """

    def __init__(
        self,
        message_str: str,
        message_obj: AstrBotMessage,
        platform_meta: PlatformMetadata,
        session_id: str,
        *,
        adapter: Any,
        client: Any = None,
    ):
        super().__init__(message_str, message_obj, platform_meta, session_id)
        self.adapter = adapter
        self.client = client

    async def send(self, message: MessageChain):
        if self.get_extra("mc_bridge_wakeup"):
            if self.adapter._bool("wake_swallow_reply") and self.adapter._is_pure_wakeup(self):
                self.set_extra("_mc_bridge_replied", True)
                logger.info("[mc_numen_bridge:adapter] 定时唤醒已拦下回复（不发出）")
                return
        text = extract_chain_text(message)
        if text:
            try:
                chunks, _ = await self.adapter._send_text_to_game(text)
                if chunks:
                    logger.info(
                        "[mc_numen_bridge:adapter] 回复已说进游戏 len=%d chunks=%d",
                        len(text),
                        len(chunks),
                    )
            except Exception as exc:
                logger.warning(
                    "[mc_numen_bridge:adapter] 说进游戏失败 error_type=%s error=%s",
                    type(exc).__name__,
                    str(exc)[:160],
                )
        self.set_extra("_mc_bridge_replied", True)
        await super().send(message)
