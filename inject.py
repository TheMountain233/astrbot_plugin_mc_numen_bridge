"""MC 桥（Numen）——消息注入、定时唤醒、回复说回游戏与现场提示

本模块由 main.py 拆分而来（0.6.0）：InjectMixin
"""
from __future__ import annotations

import asyncio
import base64
import copy
import json
import re
import time
from collections import deque
from pathlib import Path

import aiohttp
from aiohttp import web

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Plain
from astrbot.api.platform import AstrBotMessage, Group, MessageMember, MessageType
from astrbot.core.agent.tool import FunctionTool
from astrbot.api.web import json_response, request
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

from .constants import (
    PLUGIN_NAME, PLUGIN_VERSION, _NUMEN_TOOL_SKIP, DEFAULTS,
    _MC_SCENE_HINT, _MC_HINT_MARKER,
    _QUERY_TAG_RE, _FROM_ATTR_RE, _SPEAKER_PAREN_RE, _CHAT_LINE_RE, _SAY_LINE_RE,
    _INT_FIELDS, _STR_FIELDS, _BOOL_FIELDS, _BARE_NAME_RE, _ARROW_ECHO_RE,
)


class InjectMixin:

    async def _on_llm_request_impl(self, event, req):
        """MC 群窗口的请求：往 system prompt 里加一段现场提示。"""
        try:
            if not self._bool("mc_group_enabled"):
                return
            umo = str(getattr(event, "unified_msg_origin", "") or "")
            if not umo.endswith(":GroupMessage:" + self._mc_group_id()):
                return
            current = str(getattr(req, "system_prompt", "") or "")
            hint = self._str("mc_scene_prompt") or _MC_SCENE_HINT
            if hint in current:
                return
            req.system_prompt = (current + "\n\n" + hint) if current else hint
        except Exception:
            pass

    def _inject(self, text: str, *, sender_id: str = "", sender_name: str = "",
                group: bool | None = None, wakeup: bool = False, dedup_text: str = ""):
        """把一句话塞进对话管线。

        默认按 ``mc_group_enabled`` 走：开着一个 MC 专属群会话（群号见
        ``mc_group_id``），每条带发言人身份；关着时退回旧的假私聊（主人或
        指定 QQ 的私聊窗口）。

        sender_id / sender_name：发言人在 MC 里的身份（别人的话也照这个名字走）。
        dedup_text：用于去重的原始发言文本（未拼接【公屏】等前缀）。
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
        use_group = self._bool("mc_group_enabled") if group is None else bool(group)
        msg = AstrBotMessage()
        msg.self_id = bot_id
        msg.message_id = f"mc-{int(time.time() * 1000)}"
        msg.sender = MessageMember(user_id=uid, nickname=str(sender_name or ""))
        msg.message = [Plain(text)]
        msg.message_str = text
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
            event.set_extra("mc_bridge_wake_text", " ".join(text.split()))
        if use_group:
            # 群聊有概率/冷却门槛；游戏里来的话当成被点名（@），每次必醒。
            # 只点亮 is_wake 会被群聊身份校验挡掉、没人接话（0.5.3 实测），先保持必醒。
            event.is_wake = True
            event.is_at_or_wake_command = True
            self._note("group", text[:80])
        else:
            self._note("inject", text[:80])
        platform.commit_event(event)
        logger.info("[mc_numen_bridge] %s message_id=%s who=%s len=%d way=%s",
                    "定时唤醒进来了" if wakeup else "游戏里的话进来了",
                    msg.message_id, uid, len(text), "group" if use_group else "private")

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
                             wakeup=True)
                self._note("wake", "定时唤醒")
            except Exception as exc:
                logger.warning("[mc_numen_bridge] 定时唤醒失败 error_type=%s error=%s",
                               type(exc).__name__, str(exc)[:160])

    async def _send_qq_private(self, qq: str, text: str) -> bool:
        platform_id = self._str("platform_id")
        platform = self.context.get_platform_inst(platform_id)
        if platform is None:
            logger.warning("[mc_numen_bridge] 找不到平台 %s，好友的话没送到 QQ", platform_id)
            return False
        try:
            from astrbot.core.message.components import Plain
            from astrbot.core.message.message_event_result import MessageChain
            from astrbot.core.platform.message_session import MessageSession
            from astrbot.core.platform.message_type import MessageType
        except Exception as exc:  # pragma: no cover
            logger.warning("[mc_numen_bridge] 导入消息组件失败 %s", type(exc).__name__)
            return False
        session = MessageSession(platform_id, MessageType.FRIEND_MESSAGE, str(qq))
        try:
            await platform.send_by_session(session, MessageChain([Plain(text)]))
        except Exception as exc:
            logger.warning("[mc_numen_bridge] 发 QQ 私聊失败 qq=%s error=%s: %s",
                           qq, type(exc).__name__, str(exc)[:120])
            self._note("friend", f"发 QQ {qq} 失败")
            return False
        self._mark_echo("mc2qq", str(qq), text)
        self._note("friend", f"公屏 -> QQ {qq}: {text[:60]}")
        logger.info("[mc_numen_bridge] 公屏已转发给 QQ %s len=%d", qq, len(text))
        return True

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
        s = str(text or "")
        if not s.strip():
            return ""
        # 代码块保留内容，去围栏和语言标识
        s = re.sub(r"```[a-zA-Z0-9_+-]*\s*\n?(.*?)```", r"\1", s, flags=re.S)
        # 图片与链接：保留可读文案
        s = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", s)
        s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
        # 行内代码
        s = re.sub(r"`([^`]+)`", r"\1", s)
        # 标题、引用、无序列表前缀
        s = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", s)
        s = re.sub(r"(?m)^\s*>\s?", "", s)
        s = re.sub(r"(?m)^\s*[-*+]\s+", "", s)
        # 粗体 / 删除线 / 斜体（避免误伤下划线标识符如 iron_sword）
        s = re.sub(r"\*\*(.+?)\*\*", r"\1", s, flags=re.S)
        s = re.sub(r"__(.+?)__", r"\1", s, flags=re.S)
        s = re.sub(r"~~(.+?)~~", r"\1", s, flags=re.S)
        s = re.sub(r"(?<!\*)\*([^\s*](?:.*?[^\s*])?)\*(?!\*)", r"\1", s)
        s = re.sub(r"(?<![A-Za-z0-9_])_([^\s_](?:.*?[^\s_])?)_(?![A-Za-z0-9_])", r"\1", s)
        return " ".join(s.split()).strip()

    @classmethod
    def _split_mc_chunks(cls, text: str, max_len: int = 200) -> list[str]:
        """按安全长度分段，优先在句末标点、逗号/顿号、空白处切分。"""
        cleaned = cls._clean_for_mc(text)
        if not cleaned:
            return []
        limit = max(1, int(max_len))
        if len(cleaned) <= limit:
            return [cleaned]
        sentence_seps = ("。", "！", "？", "；", ".", "!", "?", ";")
        clause_seps = ("，", "、", "：", ",", ":")
        min_pos = max(1, limit // 4)
        chunks: list[str] = []
        rest = cleaned
        while len(rest) > limit:
            window = rest[:limit]
            cut = 0
            # 第一轮：优先在窗口后 3/4 区域按 句号 -> 逗号 -> 空白 切分
            for seps, keep_sep in ((sentence_seps, True), (clause_seps, True), ((" ",), False)):
                pos = max((window.rfind(ch) for ch in seps), default=-1)
                if pos >= min_pos:
                    cut = pos + 1 if keep_sep else pos
                    break
            # 第二轮：回退到窗口内任意可见标点/空白
            if cut <= 0:
                for seps, keep_sep in ((sentence_seps, True), (clause_seps, True), ((" ",), False)):
                    pos = max((window.rfind(ch) for ch in seps), default=-1)
                    if pos > 0:
                        cut = pos + 1 if keep_sep else pos
                        break
            if cut <= 0:
                cut = limit
            piece = rest[:cut].strip()
            if piece:
                chunks.append(piece)
            rest = rest[cut:].lstrip()
        if rest:
            chunks.append(rest)
        return chunks

    async def _forward_to_game_impl(self, event: AstrMessageEvent):
        if not event.get_extra("mc_bridge"):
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
        chunks = self._split_mc_chunks(text, max_len=self._MC_SAY_MAX_LEN)
        if not chunks:
            return
        use_command = self._str("say_mode").lower() != "tool"
        companion = self._str("companion_name")
        try:
            for idx, chunk in enumerate(chunks):
                if idx > 0:
                    await asyncio.sleep(self._MC_SAY_INTERVAL)
                said = False
                if use_command:
                    said = await self._say_chunk_via_command(chunk)
                if not said:
                    await self._tool("say", {"companion": companion,
                                             "text": chunk}, timeout=20)
            self._note("say", chunks[0][:80] + (f" (+{len(chunks) - 1}段)" if len(chunks) > 1 else ""))
            logger.info("[mc_numen_bridge] 回复已说进游戏 len=%d chunks=%d",
                        len(text), len(chunks))
        except Exception as exc:
            logger.warning("[mc_numen_bridge] 说进游戏失败 error_type=%s error=%s",
                           type(exc).__name__, str(exc)[:160])

    async def _say_chunk_via_command(self, chunk: str) -> bool:
        """单段文本用 /say 发到真公屏；依据 MCP isError 与 OK:/ERR: 前缀判断成败。"""
        one_line = " ".join(str(chunk).splitlines()).strip()
        if not one_line:
            return False
        escaped = (one_line.replace("\\", "\\\\").replace('"', '\\"')
                   .replace("\n", "\\n").replace("\r", "\\r").replace("\0", ""))
        code = (
            'local ok, res = pcall(minecraft.run_command, "say ' + escaped + '")\n'
            'if not ok then return "ERR:" .. tostring(res) end\n'
            'if type(res) == "table" and res.success == false then\n'
            '  local msg = res.error or (res.output and table.concat(res.output, " ")) or "command failed"\n'
            '  return "ERR:" .. tostring(msg)\n'
            'end\n'
            'local out = (type(res) == "table" and res.output and table.concat(res.output, " ")) or "ok"\n'
            'return "OK:" .. tostring(out)'
        )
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
        lines = [ln.strip() for ln in str(receipt or "").splitlines() if ln.strip()]
        last = lines[-1] if lines else ""
        if last.startswith("OK:"):
            return True
        if last.startswith("ERR:"):
            logger.warning("[mc_numen_bridge] /say 返回错误，回退 say：%s", last[4:164])
            return False
        logger.warning("[mc_numen_bridge] /say 回执异常，回退 say：%s", last[:160])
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

    def _mark_echo(self, kind: str, target: str, text: str) -> None:
        self._echo.append({"at": time.time(), "kind": kind, "target": target,
                           "text": text.strip()[:500]})

    def _take_echo(self, kind: str, target: str, text: str, window: float = 20.0) -> bool:
        """window 秒内同一个文本刚由我发出过，就当回声丢掉。"""
        now = time.time()
        needle = text.strip()[:500]
        for item in reversed(list(self._echo)):
            if now - item["at"] > window:
                continue
            if item["kind"] == kind and item["target"] == target and item["text"] == needle:
                self._echo.remove(item)
                return True
        return False

    def _note(self, kind: str, text: str) -> None:
        self._notes.append({
            "at": time.strftime("%H:%M:%S"),
            "kind": kind,
            "text": str(text)[:200],
        })

    _MC_SAY_MAX_LEN = 200
    _MC_SAY_INTERVAL = 0.3
    _WAKE_TEXT = "定时唤醒：去做点什么，不要干杵着。若之前已有命令或目标，则继续遵循。"
