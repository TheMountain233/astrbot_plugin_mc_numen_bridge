"""MC 桥（Numen）——消息注入、定时唤醒、回复说回游戏与现场提示

本模块由 main.py 拆分而来（0.6.0）：InjectMixin
"""
from __future__ import annotations

import asyncio
import re
import time

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.message_components import Plain
from astrbot.api.platform import AstrBotMessage, Group, MessageMember, MessageType

from .constants import PLATFORM_ADAPTER_NAME, _MC_SCENE_HINT
from .core.say_service import (
    MC_SAY_INTERVAL,
    MC_SAY_MAX_LEN,
    build_say_lua_code,
    clean_for_mc,
    parse_say_receipt,
    split_mc_chunks,
)
from .core.world_context import WorldContextTracker, build_world_scene_addon


class InjectMixin:

    def _get_world_tracker(self) -> WorldContextTracker:
        tracker = getattr(self, "_world_tracker", None)
        if tracker is None:
            tracker = WorldContextTracker()
            self._world_tracker = tracker
        return tracker

    def _current_world_info(self) -> dict:
        return self._get_world_tracker().resolve(
            manual_pack=self._str("world_pack_name"),
            manual_world=self._str("world_name"),
        )

    def _update_world_from_payload(self, data: dict) -> dict:
        changed, prev_label, new_label = self._get_world_tracker().update_from_payload(data)
        if changed and new_label:
            msg = f"世界切换：{prev_label} → {new_label}" if prev_label else f"当前世界：{new_label}"
            self._note("world", msg)
            logger.info("[mc_numen_bridge] %s", msg)
        return self._current_world_info()

    def _decorate_world_text(self, text: str, *, wakeup: bool = False) -> str:
        return self._get_world_tracker().decorate_message(
            text,
            manual_pack=self._str("world_pack_name"),
            manual_world=self._str("world_name"),
            enabled=self._bool("world_tag_enabled"),
        )

    def _build_world_scene_addon(self) -> str:
        if not self._bool("world_tag_enabled"):
            return ""
        info = self._current_world_info()
        return build_world_scene_addon(
            info["pack"],
            info["world"],
            server_mode=info["server_mode"],
            prefix_enabled=True,
        )

    async def _on_llm_request_impl(self, event, req):
        """MC 群窗口、原生 minecraft_numen 平台或借壳 MC 私聊轮次：追加现场与当前世界提示。"""
        try:
            plat_getter = getattr(event, "get_platform_name", None)
            plat_name = str(plat_getter() or "") if callable(plat_getter) else ""
            is_native_mc = plat_name == PLATFORM_ADAPTER_NAME
            is_mc_group = False
            if not is_native_mc and self._bool("mc_group_enabled"):
                umo = str(getattr(event, "unified_msg_origin", "") or "")
                is_mc_group = umo.endswith(":GroupMessage:" + self._mc_group_id())
            get_extra = getattr(event, "get_extra", None)
            is_mc_bridge_turn = bool(get_extra("mc_bridge")) if callable(get_extra) else False

            if not (is_native_mc or is_mc_group or is_mc_bridge_turn):
                return

            runtime = self
            if is_native_mc:
                active = getattr(self, "_resolve_active_adapter", lambda: None)()
                if active is not None:
                    runtime = active

            current = str(getattr(req, "system_prompt", "") or "")
            blocks: list[str] = []
            if is_native_mc or is_mc_group:
                hint = runtime._str("mc_scene_prompt") or self._str("mc_scene_prompt") or _MC_SCENE_HINT
                if hint and hint not in current:
                    blocks.append(hint)
            world_addon = runtime._build_world_scene_addon()
            if world_addon and world_addon not in current:
                blocks.append(world_addon)
            if not blocks:
                return
            joined = "\n\n".join(blocks)
            req.system_prompt = (current + "\n\n" + joined) if current else joined
        except Exception:
            pass

    def _inject(self, text: str, *, sender_id: str = "", sender_name: str = "",
                group: bool | None = None, wakeup: bool = False, dedup_text: str = "",
                note_kind: str = "", note_text: str = ""):
        """把一句话塞进对话管线。

        默认按 ``mc_group_enabled`` 走：开着一个 MC 专属群会话（群号见
        ``mc_group_id``），每条带发言人身份；关着时退回旧的假私聊（主人或
        指定 QQ 的私聊窗口）。

        sender_id / sender_name：发言人在 MC 里的身份（别人的话也照这个名字走）。
        dedup_text：用于去重的原始发言文本（未拼接【公屏】等前缀）。
        note_kind / note_text：可选的动态日志类别与摘要（每次注入只记一笔，避免重复）。
        """
        if not text:
            return
        owner_qq = self._str("owner_qq")
        uid = str(sender_id or owner_qq)
        raw_for_dedup = dedup_text if dedup_text else text
        sender_key = (uid or str(sender_name or "")).strip().casefold()
        key = (sender_key, re.sub(r"\s+", "", raw_for_dedup))
        now = time.time()
        if not wakeup:
            for item in self._recent_injects:
                if item["key"] == key and now - item["at"] < 8:
                    self._note("dup", f"重复注入已拦下：{raw_for_dedup[:60]}")
                    logger.info("[mc_numen_bridge] 重复注入已拦下 who=%s len=%d",
                                sender_key, len(raw_for_dedup))
                    return
            self._recent_injects.append({"key": key, "at": now})
        platform_id = self._str("platform_id")
        platform = self.context.get_platform_inst(platform_id)
        if platform is None:
            logger.warning("[mc_numen_bridge] 找不到平台 %s，游戏里的话没接进来", platform_id)
            return
        bot_id = self._str("bot_self_id")
        if not owner_qq or not bot_id:
            logger.warning("[mc_numen_bridge] 未配置 owner_qq / bot_self_id，游戏里的话没接进来")
            return
        send_text = self._decorate_world_text(text, wakeup=wakeup)
        use_group = self._bool("mc_group_enabled") if group is None else bool(group)
        self._msg_seq = getattr(self, "_msg_seq", 0) + 1
        msg = AstrBotMessage()
        msg.self_id = bot_id
        msg.message_id = f"mc-{int(time.time() * 1000)}-{self._msg_seq}"
        msg.sender = MessageMember(user_id=uid, nickname=str(sender_name or ""))
        msg.message = [Plain(send_text)]
        msg.message_str = send_text
        msg.timestamp = int(time.time())
        if use_group:
            gid = self._mc_group_id()
            msg.type = MessageType.GROUP_MESSAGE
            msg.session_id = gid
            msg.group = Group(group_id=gid, group_name="Minecraft")
            msg.raw_message = {"message_type": "group", "group_id": gid}
        else:
            msg.type = MessageType.FRIEND_MESSAGE
            msg.session_id = uid
            msg.raw_message = {"message_type": "private"}
        event = platform.create_event(msg)
        event.set_extra("mc_bridge", True)
        if wakeup:
            event.set_extra("mc_bridge_wakeup", True)
            event.set_extra("mc_bridge_wake_text", " ".join(send_text.split()))
        if use_group:
            # 群聊有概率/冷却门槛；游戏里来的话当成被点名（@），每次必醒。
            # 只点亮 is_wake 会被群聊身份校验挡掉、没人接话（0.5.3 实测），先保持必醒。
            event.is_wake = True
            event.is_at_or_wake_command = True
        platform.commit_event(event)
        kind = note_kind or ("wake" if wakeup else ("group" if use_group else "inject"))
        summary = note_text if note_text else ("定时唤醒" if wakeup else text[:80])
        self._note(kind, summary)
        logger.info("[mc_numen_bridge] %s message_id=%s who=%s len=%d way=%s",
                    "定时唤醒进来了" if wakeup else "游戏里的话进来了",
                    msg.message_id, uid, len(send_text), "group" if use_group else "private")

    async def _wake_loop(self):
        while not self._terminated:
            interval = self._int("wake_interval_seconds")
            if interval <= 0:
                return
            await asyncio.sleep(interval)
            if self._terminated or self._int("wake_interval_seconds") <= 0:
                continue
            try:
                use_group = self._bool("mc_group_enabled")
                if use_group:
                    wake_sender_id = "mc:server"
                    wake_sender_name = "系统"
                else:
                    wake_sender_id = self._str("owner_qq")
                    wake_sender_name = self._str("owner_mc_name") or "系统"
                self._inject(self._str("wake_prompt") or self._WAKE_TEXT,
                             sender_id=wake_sender_id,
                             sender_name=wake_sender_name,
                             group=use_group,
                             wakeup=True,
                             note_kind="wake",
                             note_text="定时唤醒")
            except Exception as exc:
                logger.warning("[mc_numen_bridge] 定时唤醒失败 error_type=%s error=%s",
                               type(exc).__name__, str(exc)[:160])

    async def _friend_qq_to_mc_impl(self, event: AstrMessageEvent):
        """对照表里的 QQ 好友发私聊：只记一笔，交给正常对话管线在 QQ 里回。

        不念到 MC 公屏，也不再额外注入一遍（否则同一句话会被处理两次）。
        """
        if not self._bool("friend_bridge_enabled"):
            return
        if event.get_extra("mc_bridge"):
            return
        try:
            if event.get_platform_id() != self._str("platform_id"):
                return
            qq = str(event.get_sender_id() or "")
        except Exception:
            return
        target = self._binding_by_qq(qq)
        if not target:
            return
        text = " ".join((event.message_str or "").split()).strip()[:240]
        if text:
            self._note("friend", f"QQ {qq} -> 对话: {text[:60]}")

    def _is_pure_wakeup(self, event: AstrMessageEvent) -> bool:
        """这一轮是不是只有定时唤醒、没混进玩家的话。

        合并过的消息会把多段文本合到 message_str / Plain 里，文本对不上注入时
        冻结在 mc_bridge_wake_text 里的唤醒词，就说明玩家的真话并进来了，不能再吞。
        """
        wake = str(event.get_extra("mc_bridge_wake_text") or "").strip()
        if not wake:
            return False
        try:
            msg = getattr(event, "message_obj", None)
            parts = []
            for comp in (getattr(msg, "message", None) or []):
                t = getattr(comp, "text", None)
                if isinstance(t, str) and t.strip():
                    parts.append(t)
            if not parts:
                raw = str(getattr(msg, "message_str", "") or "").strip()
                if raw:
                    parts = [raw]
            if not parts:
                return False
            return " ".join(" ".join(parts).split()) == wake
        except Exception:
            return False

    @staticmethod
    def _clean_for_mc(text: str) -> str:
        """发送进游戏前做轻量清洗：去 Markdown 标记并折叠多余空白。"""
        return clean_for_mc(text)

    @classmethod
    def _split_mc_chunks(cls, text: str, max_len: int = MC_SAY_MAX_LEN) -> list[str]:
        """按安全长度分段，优先在句末标点、逗号/顿号、空白处切分。"""
        return split_mc_chunks(text, max_len=max_len)

    async def _send_text_to_game(self, text: str, *, note_prefix: str = "") -> tuple[list[str], str]:
        """按当前 say_mode 清洗分段并发送到游戏，返回 (已发送分段列表, 实际发送模式)。"""
        chunks = self._split_mc_chunks(text, max_len=self._MC_SAY_MAX_LEN)
        if not chunks:
            return [], ""
        use_command = self._str("say_mode").lower() != "tool"
        companion = self._str("companion_name")
        used_modes: list[str] = []
        for idx, chunk in enumerate(chunks):
            if idx > 0:
                await asyncio.sleep(self._MC_SAY_INTERVAL)
            said = False
            if use_command:
                said = await self._say_chunk_via_command(chunk)
                if said:
                    used_modes.append("command")
            if not said:
                await self._tool("say", {"companion": companion, "text": chunk}, timeout=20)
                used_modes.append("tool(fallback)" if use_command else "tool")
        suffix = f" (+{len(chunks) - 1}段)" if len(chunks) > 1 else ""
        self._note("say", f"{note_prefix}{chunks[0][:76]}{suffix}")
        return chunks, ", ".join(dict.fromkeys(used_modes))

    async def _forward_to_game_impl(self, event: AstrMessageEvent):
        if not event.get_extra("mc_bridge"):
            return
        # 原生 minecraft_numen 平台适配器由 MinecraftNumenEvent.send() 自行发回游戏，不在这里截链
        if event.get_extra("mc_bridge_native_adapter"):
            return
        # 只回从游戏里来的话：QQ 里发的话不该被念进公屏。
        mid = str(getattr(getattr(event, "message_obj", None), "message_id", "") or "")
        if not mid.startswith("mc-"):
            logger.info("[mc_numen_bridge] 跳过说进游戏（不是游戏里来的话） message_id=%s", mid[:24])
            return
        result = event.get_result()
        if event.get_extra("mc_bridge_wakeup"):
            if not self._bool("wake_swallow_reply"):
                logger.info("[mc_numen_bridge] 定时唤醒：开关关着，不吞回复")
            elif self._is_pure_wakeup(event):
                # 定时唤醒：只让它醒着看看世界，结果一律丢掉，既不回游戏也不回 QQ。
                if result is not None:
                    result.chain = []
                event.set_extra("_mc_bridge_replied", True)
                logger.info("[mc_numen_bridge] 定时唤醒已拦下回复（不发出）")
                return
            else:
                # 这一轮混进了玩家的话（被防抖并到一起了）：不吞，照常回。
                logger.info("[mc_numen_bridge] 定时唤醒混进了玩家的话，本轮不吞回复")
        text = result.get_plain_text().strip() if result is not None else ""
        # 游戏里来的话：回复只回游戏，不往 QQ 发。
        # 光 stop_event 挡不住 respond 阶段，得把结果链清空。
        if result is not None:
            result.chain = []
        event.set_extra("_mc_bridge_replied", True)
        if not text:
            return
        try:
            chunks, _ = await self._send_text_to_game(text)
            if chunks:
                logger.info("[mc_numen_bridge] 回复已说进游戏 len=%d chunks=%d",
                            len(text), len(chunks))
        except Exception as exc:
            logger.warning("[mc_numen_bridge] 说进游戏失败 error_type=%s error=%s",
                           type(exc).__name__, str(exc)[:160])

    @staticmethod
    def _parse_say_receipt(receipt: str) -> tuple[bool, str]:
        """解析 Numen Lua 回执：兼容 `returned: OK:` / `OK:` 与尾部附带的 `<runtime_state>`。"""
        return parse_say_receipt(receipt)

    async def _say_chunk_via_command(self, chunk: str) -> bool:
        """单段文本用 /say 发到真公屏；依据 MCP isError 与 OK:/ERR: 前缀判断成败。"""
        one_line = " ".join(str(chunk).splitlines()).strip()
        if not one_line:
            return False
        code = build_say_lua_code(one_line)
        try:
            receipt = await self._tool("Lua", {
                "companion": self._str("companion_name"),
                "code": code,
                "description": "用 /say 把回复说到公屏",
            }, timeout=100)
        except Exception as exc:
            logger.warning("[mc_numen_bridge] /say 失败，回退 say error_type=%s error=%s",
                           type(exc).__name__, str(exc)[:160])
            return False
        # Numen 会在 Lua 回执后捎带执行期间到达的 <query>（且之后 get_events 不再重复给），顺手捞出避免漏听
        try:
            said, _ = self._owner_queries(receipt)
            if said:
                self._inject("\n".join(said), sender_name=self._str("owner_mc_name"))
        except Exception:
            pass
        ok, detail = self._parse_say_receipt(receipt)
        if ok:
            return True
        logger.warning("[mc_numen_bridge] /say 回执失败或异常，回退 say：%s", detail[:160])
        return False

    async def _say_via_command(self, text: str) -> bool:
        """清洗并分段后用 /say 发到真公屏；失败返回 False 让调用方回退到 Numen say。"""
        chunks = self._split_mc_chunks(text, max_len=self._MC_SAY_MAX_LEN)
        if not chunks:
            return False
        for idx, chunk in enumerate(chunks):
            if idx > 0:
                await asyncio.sleep(self._MC_SAY_INTERVAL)
            if not await self._say_chunk_via_command(chunk):
                return False
        return True

    def _note(self, kind: str, text: str) -> None:
        self._notes.append({
            "at": time.strftime("%H:%M:%S"),
            "kind": kind,
            "text": str(text)[:200],
        })

    _MC_SAY_MAX_LEN = MC_SAY_MAX_LEN
    _MC_SAY_INTERVAL = MC_SAY_INTERVAL
    _WAKE_TEXT = (
        "定时唤醒：在mc里去找点事做，不要干杵着。若之前已有命令或目标，则继续遵循；"
        "若本轮调用工具做了具体行动，回复里用一两句话简短交代做了什么与结果。"
    )
