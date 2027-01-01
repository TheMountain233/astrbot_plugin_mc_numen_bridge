"""MC 桥（Numen）——公屏监听 HTTP 入口与旁观缓冲投递

本模块由 main.py 拆分而来（0.6.0）：ChatListenerMixin
"""
from __future__ import annotations

import asyncio
import base64
import copy
import hmac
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


class ChatListenerMixin:

    def _is_chat_listen_insecure(self) -> bool:
        """公屏监听开启、绑定非本机地址且未配置 chat_listen_token 时返回 True。"""
        if not self._bool("chat_listen_enabled"):
            return False
        if self._str("chat_listen_token"):
            return False
        host = (self._str("chat_listen_host") or "127.0.0.1").strip().lower()
        return host not in ("127.0.0.1", "localhost", "::1")

    def _verify_chat_token(self, req) -> bool:
        """校验可选的公屏监听令牌；未配置令牌时直接放行。"""
        expected = self._str("chat_listen_token")
        if not expected:
            return True
        got = (req.headers.get("X-Bridge-Token") or "").strip()
        if not got:
            auth = (req.headers.get("Authorization") or "").strip()
            if auth[:7].lower() == "bearer ":
                got = auth[7:].strip()
        if not got:
            return False
        return hmac.compare_digest(got, expected)

    async def _start_web(self):
        try:
            app = web.Application(client_max_size=64 * 1024)
            app.router.add_post("/mc/chat", self._handle_chat)
            runner = web.AppRunner(app)
            await runner.setup()
            host = self._str("chat_listen_host") or "127.0.0.1"
            port = self._int("chat_listen_port")
            site = web.TCPSite(runner, host, port)
            await site.start()
            self._web_runner = runner
            logger.info("[mc_numen_bridge] 公屏监听已启动 %s:%d", host, port)
            if self._is_chat_listen_insecure():
                logger.warning(
                    "[mc_numen_bridge] 安全警告：公屏监听绑定在 %s:%d 且未设置 chat_listen_token，"
                    "非本机来源均可伪造公屏消息！建议设置 chat_listen_token 或改回 127.0.0.1",
                    host, port,
                )
                self._note("warn", f"安全警告：公屏监听 {host}:{port} 未设鉴权令牌")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[mc_numen_bridge] 公屏监听启动失败 error_type=%s error=%s",
                           type(exc).__name__, str(exc)[:160])

    async def _handle_chat(self, request):
        """接收 PC 端脚本推来的一行公屏内容。

        兼容两种格式：
        - 新：{"line": "<玩家> 内容"} 或 {"line": "任意系统行"}
        - 旧：{"name": "玩家", "text": "内容"}
        主人说的话直接递进对话管线；别人的话和我自己的话分开处理。
        """
        if not self._verify_chat_token(request):
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"}, status=400)
        if not isinstance(data, dict):
            return web.json_response({"ok": False, "error": "bad json"}, status=400)
        line = str(data.get("line") or "").strip()
        name = str(data.get("name") or "").strip()[:32]
        text = str(data.get("text") or "").strip()
        if line:
            match = _CHAT_LINE_RE.match(line)
            if match:
                name = match.group(1).strip()[:32]
                text = match.group(2).strip()[:500]
            else:
                say = _SAY_LINE_RE.match(line)
                if say:
                    name = say.group(1).strip()[:32]
                    text = say.group(2).strip()[:500]
                else:
                    name = ""
                    text = line[:500]
        self_name = self._str("self_mc_name").casefold()
        owner = self._str("owner_mc_name").casefold()
        if not name:
            bare = _BARE_NAME_RE.match(text)
            if bare:
                candidate = bare.group(1).strip().casefold()
                if candidate == self_name:
                    return web.json_response({"ok": True, "ignored": "self"})
                if owner and candidate == owner:
                    name = bare.group(1).strip()[:32]
                    text = bare.group(2).strip()[:500]
        if not text:
            return web.json_response({"ok": False, "error": "empty line"}, status=400)
        if name and name.casefold() == self_name:
            return web.json_response({"ok": True, "ignored": "self"})
        # Numen 的「你 → Hikari：…」是转述行，和 <query> 轮询重复，直接丢掉
        arrow = _ARROW_ECHO_RE.match(text)
        if arrow:
            target = arrow.group(1).strip().casefold()
            if target in {self_name, self._str("companion_name").casefold()} - {""}:
                return web.json_response({"ok": True, "ignored": "query_echo"})
        shown = f"{name}: {text}" if name else f"〔系统〕{text}"
        is_owner = bool(name and owner and name.casefold() == owner)
        if self._bool("mc_group_enabled"):
            # 群会话模式：谁说的就是谁发的，每条单独进群、带名字，不攒批
            if is_owner:
                uid = self._str("owner_qq")
                nick = self._str("owner_mc_name") or name
            elif name:
                bind = self._binding_by_mc(name)
                uid = bind["qq"] if bind else f"mc:{name}"
                nick = name
            else:
                uid = "mc:server"
                nick = "系统"
            self._note("group", shown)
            self._inject(text, sender_id=uid, sender_name=nick)
            return web.json_response({"ok": True, "injected": True})
        if not is_owner:
            # 别人的公屏话只留作旁观，不再转发到那个人的 QQ
            forwarded = False
            if not self._public_buffer:
                self._buffer_since = time.time()
            self._public_buffer.append(shown)
            self._note("buffer", shown)
            return web.json_response({"ok": True, "buffered": True, "forwarded": forwarded})
        prefix = ""
        if self._public_buffer:
            prefix = "【公屏】\n" + "\n".join(self._public_buffer) + "\n【你对我说】\n"
            self._public_buffer.clear()
            self._buffer_since = 0.0
        self._note("query", text)
        self._inject(prefix + text, sender_name=self._str("owner_mc_name"), dedup_text=text)
        return web.json_response({"ok": True, "injected": True})

    async def _flush_loop(self):
        """隔一段时间把攒着的公屏旁观内容递过来；public_flush_seconds=0 时关闭。"""
        while True:
            try:
                await asyncio.sleep(5)
                wait = max(0, self._int("public_flush_seconds"))
                if wait <= 0 or not self._public_buffer:
                    continue
                if time.time() - self._buffer_since < wait:
                    continue
                lines = "\n".join(self._public_buffer)
                count = len(self._public_buffer)
                self._public_buffer.clear()
                self._buffer_since = 0.0
                self._inject("【公屏·旁观】\n" + lines +
                             "\n（以上是公屏看到的，不是直接对你说的。）",
                             sender_id="mc:public", sender_name="公屏")
                self._note("flush", f"公屏旁观 {count} 行已递")
                logger.info("[mc_numen_bridge] 公屏旁观已递进来 len=%d", len(lines))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("[mc_numen_bridge] 公屏旁观投递失败 error_type=%s", type(exc).__name__)
