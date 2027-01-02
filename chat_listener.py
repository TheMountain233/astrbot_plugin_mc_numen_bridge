"""MC 桥（Numen）——公屏监听 HTTP 入口与旁观缓冲投递

本模块由 main.py 拆分而来（0.6.0）：ChatListenerMixin
"""
from __future__ import annotations

import asyncio
import time

from aiohttp import web

from astrbot.api import logger

from .core.chat_parser import parse_chat_payload
from .core.utils import is_loopback_host, verify_bridge_token


class ChatListenerMixin:

    def _is_chat_listen_insecure(self) -> bool:
        """公屏监听开启、绑定非本机地址且未配置 chat_listen_token 时返回 True。"""
        if not self._bool("chat_listen_enabled"):
            return False
        if self._str("chat_listen_token"):
            return False
        host = self._str("chat_listen_host") or "127.0.0.1"
        return not is_loopback_host(host)

    def _verify_chat_token(self, req) -> bool:
        """校验可选的公屏监听令牌；未配置令牌时直接放行。"""
        return verify_bridge_token(req.headers, self._str("chat_listen_token"))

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

        world_info = self._update_world_from_payload(data)
        if str(data.get("type") or "").strip().lower() == "world_update":
            return web.json_response({"ok": True, "world_updated": True, "world": world_info})

        parsed = parse_chat_payload(
            data,
            self_mc_name=self._str("self_mc_name"),
            owner_mc_name=self._str("owner_mc_name"),
            companion_name=self._str("companion_name"),
            ignore_voice_subtitle_echo=self._bool("ignore_voice_subtitle_echo"),
        )
        if parsed.error:
            return web.json_response({"ok": False, "error": parsed.error}, status=400)
        if parsed.ignored_reason:
            return web.json_response({"ok": True, "ignored": parsed.ignored_reason})

        name, text, shown, is_owner = parsed.name, parsed.text, parsed.shown, parsed.is_owner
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
            self._inject(text, sender_id=uid, sender_name=nick,
                         note_kind="group", note_text=shown)
            return web.json_response({"ok": True, "injected": True})
        if not is_owner:
            # 别人的公屏话只留作旁观，不再转发到那个人的 QQ
            if not self._public_buffer:
                self._buffer_since = time.time()
            self._public_buffer.append(shown)
            self._note("buffer", shown)
            return web.json_response({"ok": True, "buffered": True, "forwarded": False})
        prefix = ""
        if self._public_buffer:
            prefix = "【公屏】\n" + "\n".join(self._public_buffer) + "\n【你对我说】\n"
            self._public_buffer.clear()
            self._buffer_since = 0.0
        self._inject(prefix + text, sender_name=self._str("owner_mc_name"),
                     dedup_text=text, note_kind="query", note_text=text)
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
                             sender_id="mc:public", sender_name="公屏",
                             note_kind="flush", note_text=f"公屏旁观 {count} 行已递")
                logger.info("[mc_numen_bridge] 公屏旁观已递进来 len=%d", len(lines))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("[mc_numen_bridge] 公屏旁观投递失败 error_type=%s", type(exc).__name__)
