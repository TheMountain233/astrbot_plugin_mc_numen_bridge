"""MC 桥（Numen）——把 Minecraft 里的对话接进 AstrBot 回复管线。

两条路：
1. MCP 长轮询：向 Numen 的 MCP 服务器反复调用 get_events，把游戏里主人
   对同伴说的话（<query>）转成一条带 ``mc-`` 前缀的消息，走正常回复
   管线；回复由 on_decorating_result 截下，再用 Numen 的 say 说回游戏。
   消息进哪：``mc_group_enabled`` 开着（【实验性功能】，默认关）进 MC 专属
   群窗口 ``<平台>:GroupMessage:<mc_group_id>``；关着当主人的假私聊。
2. 公屏监听：PC 端脚本把游戏日志里的 [CHAT] 行 POST 到本插件开的 HTTP
   端口，用来收游戏公共频道的发言和非玩家消息。

另外：``wake_interval_seconds > 0`` 时定时注入一条唤醒消息（回复会被吞掉）；
MC 群窗口的请求会追加「【Minecraft 现场】」system prompt 提示（可用
``mc_scene_prompt`` 替换）。

说明：本文件由 AI（DeepSeek）生成，并由使用者测试/调整；使用前请阅读
README.md 与 DISCLAIMER.md。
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
from astrbot.api.star import Context, Star, register
from astrbot.core.agent.tool import FunctionTool
from astrbot.api.web import json_response, request
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

PLUGIN_NAME = "astrbot_plugin_mc_numen_bridge"
PLUGIN_VERSION = "0.5.10"

# Numen 的这些工具由插件自己用，不再注册成 LLM 工具
_NUMEN_TOOL_SKIP = ("get_events", "say")

DEFAULTS = {
    "mcp_server_name": "numen",
    "mcp_url": "",
    "mcp_auth_token": "",
    "companion_name": "",
    "owner_qq": "",
    "bot_self_id": "",
    "platform_id": "",
    "poll_wait_seconds": 20,
    "backoff_seconds": 5,
    "chat_listen_enabled": True,
    "chat_listen_host": "127.0.0.1",
    "chat_listen_port": 8766,
    "owner_mc_name": "",
    "self_mc_name": "",
    "max_buffer": 40,
    "public_flush_seconds": 30,
    "say_mode": "command",
    "friend_bridge_enabled": False,
    "friend_bindings": [],
    # MC 单独一个群会话：公屏 / Numen 的话都进这个群，不再混进 QQ 私聊
    "mc_group_enabled": False,
    "mc_group_id": "mc",
    # 定时唤醒：>0 时每隔这么多秒往会话里塞一条唤醒（不触发回复），0 = 关
    "wake_interval_seconds": 0,
    "wake_prompt": "",
    "wake_swallow_reply": True,
    "mc_scene_prompt": "",
}

_MC_SCENE_HINT = (
    "【Minecraft 现场】你现在就在 Minecraft 的这个世界里，眼前这个会话窗口就是游戏内的现场，"
    "不是普通的 QQ 群。你收到的每条消息都来自 MC 桥接：带玩家名的（如 The_Mountain233）就是"
    "游戏里这个玩家在公屏/私聊对你说话；带 mc:server 或写着系统行的，是游戏/桥接插件转进来的"
    "系统提示（比如定时唤醒）。这里的上下文就是游戏里的对话，不用再去怀疑自己是不是在群里。"
    "要做事就用 numen_* 工具真的去做：numen_look 看周围，numen_lua 移动、挖、放、动手；"
    "工具的结果会回到这个窗口里，跟说话一样能看见。该调就调，别只用聊天描述自己做不到的事。"
)
_MC_HINT_MARKER = "【Minecraft 现场】"

_QUERY_TAG_RE = re.compile(r"<query([^>]*)>(.*?)</query>", re.S)
_FROM_ATTR_RE = re.compile(r'from\s*=\s*"([^"]*)"')
_SPEAKER_PAREN_RE = re.compile(r"\(([^()]*)\)\s*$")
_CHAT_LINE_RE = re.compile(r"^<([^>]{1,32})>\s*(.*)$")
_SAY_LINE_RE = re.compile(r"^\[([^\]]{1,32})\]\s*(.+)$")

# 面板可改的字段：键 → 允许范围（数字）或最大长度（字符串）
_INT_FIELDS = {
    "poll_wait_seconds": (1, 50),
    "backoff_seconds": (1, 60),
    "chat_listen_port": (1024, 65535),
    "max_buffer": (1, 200),
    "public_flush_seconds": (0, 3600),
    "wake_interval_seconds": (0, 86400),
}
_STR_FIELDS = {
    "mcp_server_name": 64,
    "mcp_url": 300,
    "companion_name": 64,
    "owner_qq": 32,
    "bot_self_id": 32,
    "platform_id": 64,
    "chat_listen_host": 64,
    "owner_mc_name": 40,
    "self_mc_name": 40,
    "say_mode": 16,
    "mc_group_id": 32,
    "wake_prompt": 2000,
    "mc_scene_prompt": 2000,
}
_BOOL_FIELDS = ("chat_listen_enabled", "friend_bridge_enabled", "mc_group_enabled",
                "wake_swallow_reply")
_BARE_NAME_RE = re.compile(r"^([^:：\s]{1,32})[:：]\s*(.+)$")
_ARROW_ECHO_RE = re.compile(r"^\s*(?:你|\S{1,24})\s*→\s*([^:：\s]{1,32})\s*[:：]\s*(.*)$", re.S)


@register(
    "mc_bridge",
    "Hikari & TheMountain233（AI 生成）",
    "MC 桥（Numen）：把 Minecraft 里的对话接进 AstrBot 回复管线",
    PLUGIN_VERSION,
)
class McBridge(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self._terminated = False
        self._notes: deque[dict] = deque(maxlen=30)
        self.config = config if isinstance(config, dict) else {}
        self._task: asyncio.Task | None = None
        self._flush_task: asyncio.Task | None = None
        self._web_task: asyncio.Task | None = None
        self._wake_task: asyncio.Task | None = None
        self._web_runner = None
        self._http: aiohttp.ClientSession | None = None
        self._session_id = ""
        self._rid = 0
        self._url = ""
        self._headers: dict = {}
        self._connected = False
        self._public_buffer: deque[str] = deque(maxlen=max(1, self._int("max_buffer")))
        self._buffer_since = 0.0
        self._numen_tools: list[str] = []
        self._tools_registered = False
        # 好友私聊接入：最近发出去 / 收到的文本，用来挡回声
        self._echo: deque[dict] = deque(maxlen=40)
        # 同一句话短时间被两条路（公屏监听 / Numen 轮询）都送来时，只算一次
        self._recent_injects: deque[dict] = deque(maxlen=20)
        logger.info("[mc_numen_bridge] 已就位（版本 %s，AI 生成）", PLUGIN_VERSION)

    @filter.on_llm_request()
    async def on_mc_llm_request(self, event, req):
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

    def _note(self, kind: str, text: str) -> None:
        self._notes.append({
            "at": time.strftime("%H:%M:%S"),
            "kind": kind,
            "text": str(text)[:200],
        })

    # ---- 面板 API（WebUI 插件页面用）--------------------------------------
    def _status_payload(self) -> dict:
        return {
            "ok": True,
            "version": PLUGIN_VERSION,
            "connected": bool(self._connected),
            "mcp_url": self._url,
            "companion": self._str("companion_name"),
            "owner_mc_name": self._str("owner_mc_name"),
            "self_mc_name": self._str("self_mc_name"),
            "chat_listen_enabled": self._bool("chat_listen_enabled"),
            "chat_listen_host": self._str("chat_listen_host"),
            "chat_listen_port": self._int("chat_listen_port"),
            "buffer_count": len(self._public_buffer),
            "max_buffer": self._int("max_buffer"),
            "public_flush_seconds": self._int("public_flush_seconds"),
            "poll_wait_seconds": self._int("poll_wait_seconds"),
            "friend_bridge_enabled": self._bool("friend_bridge_enabled"),
            "friend_binding_count": len(self._bindings()),
            "mc_group_enabled": self._bool("mc_group_enabled"),
            "mc_group_id": self._mc_group_id(),
            "wake_interval_seconds": self._int("wake_interval_seconds"),
            "notes": list(self._notes)[-30:],
        }

    async def api_status(self):
        return json_response(self._status_payload())

    async def api_buffer_dump(self):
        return json_response({"ok": True, "buffer": list(self._public_buffer)})

    def _config_payload(self) -> dict:
        """面板用的当前配置（令牌只回是否已设，不回原文）。"""
        cfg = {key: self._str(key) for key in _STR_FIELDS}
        cfg["mcp_auth_token"] = ""
        cfg["mcp_auth_token_set"] = bool(self._str("mcp_auth_token"))
        cfg["mcp_auth_token_from_file"] = (not self._str("mcp_auth_token")) and bool(
            (self._headers.get("Authorization") or self._headers.get("authorization"))
        )
        for key in _INT_FIELDS:
            cfg[key] = self._int(key)
        for key in _BOOL_FIELDS:
            cfg[key] = self._bool(key)
        cfg["friend_bindings"] = "\n".join(f"{b['qq']} = {b['mc_name']}"
                                           for b in self._bindings())
        return cfg

    async def api_config_get(self):
        return json_response({"ok": True, "config": self._config_payload(),
                              "limits": {k: list(v) for k, v in _INT_FIELDS.items()}})

    async def api_config_save(self):
        """接收面板提交的配置：校验 → 写入插件配置并保存 → 热应用。"""
        try:
            payload = await request.json(default={})
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            return json_response({"ok": False, "error": "请求格式不对"}, status_code=400)

        target = self.config if isinstance(self.config, dict) else None
        if target is None:
            return json_response({"ok": False, "error": "读不到插件配置对象"}, status_code=500)

        changes: dict = {}
        notes: list[str] = []
        for key, limit in _STR_FIELDS.items():
            if key not in payload:
                continue
            value = payload.get(key)
            value = "" if value is None else str(value).strip()
            if len(value) > limit:
                return json_response({"ok": False, "error": f"{key} 太长了（最多 {limit} 字）"},
                                     status_code=400)
            changes[key] = value
        if "say_mode" in changes and changes["say_mode"] not in ("command", "tool"):
            return json_response({"ok": False, "error": "say_mode 只能是 command 或 tool"},
                                 status_code=400)
        token = payload.get("mcp_auth_token")
        if isinstance(token, str) and token.strip():
            token = token.strip()
            if token == "__CLEAR__":
                changes["mcp_auth_token"] = ""
            else:
                changes["mcp_auth_token"] = token[:500]
        for key, (low, high) in _INT_FIELDS.items():
            if key not in payload:
                continue
            raw = payload.get(key)
            try:
                value = int(float(raw))
            except (TypeError, ValueError):
                return json_response({"ok": False, "error": f"{key} 要是整数"}, status_code=400)
            if value < low or value > high:
                return json_response({"ok": False, "error": f"{key} 要在 {low}～{high} 之间"},
                                     status_code=400)
            changes[key] = value
        for key in _BOOL_FIELDS:
            if key not in payload:
                continue
            raw = payload.get(key)
            if isinstance(raw, str):
                changes[key] = raw.strip().lower() in ("1", "true", "yes", "on")
            else:
                changes[key] = bool(raw)

        if "friend_bindings" in payload:
            try:
                parsed = self._parse_bindings(payload.get("friend_bindings"))
            except ValueError as exc:
                return json_response({"ok": False, "error": str(exc)}, status_code=400)
            changes["friend_bindings"] = "\n".join(
                f"{item['qq']} = {item['mc_name']}" for item in parsed)

        if not changes:
            return json_response({"ok": False, "error": "没有要改的项"}, status_code=400)

        if "owner_mc_name" in changes and not changes["owner_mc_name"]:
            notes.append("owner_mc_name 为空，游戏里的 <query> 将全部不认")

        before = {k: self._raw(k) for k in ("chat_listen_enabled", "chat_listen_host",
                                            "chat_listen_port",
                                            "mcp_url", "mcp_auth_token", "mcp_server_name")}
        target.update(changes)
        saved = True
        saver = getattr(target, "save_config", None)
        if callable(saver):
            try:
                await asyncio.to_thread(saver)
            except Exception as exc:
                saved = False
                logger.warning("[mc_numen_bridge] 面板保存配置失败 error_type=%s error=%s",
                               type(exc).__name__, str(exc)[:160])
                return json_response({"ok": False, "error": "保存失败：" + str(exc)[:120]},
                                     status_code=500)

        listen_changed = any(before.get(k) != self._raw(k) for k in
                             ("chat_listen_enabled", "chat_listen_host", "chat_listen_port"))
        mcp_changed = any(before.get(k) != self._raw(k) for k in
                          ("mcp_url", "mcp_auth_token", "mcp_server_name"))
        if listen_changed:
            await self._restart_web_listener()
            notes.append("公屏监听已按新设置重启")
        if mcp_changed:
            self._connected = False
            self._session_id = ""
            self._load_server_config()
            notes.append("MCP 设置已更新，正在重连")

        if "wake_interval_seconds" in changes:
            await self._restart_wake_loop()
            notes.append("定时唤醒已按新设置重启" if self._int("wake_interval_seconds") > 0
                         else "定时唤醒已关闭")
        if saved:
            self._note("config", "面板保存：" + ", ".join(sorted(changes)))
        return json_response({"ok": True, "saved": saved, "changed": sorted(changes),
                              "notes": notes, "config": self._config_payload(),
                              "status": self._status_payload()})

    async def _restart_wake_loop(self):
        """按当前配置启停定时唤醒。"""
        task = self._wake_task
        self._wake_task = None
        if task:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if self._int("wake_interval_seconds") > 0 and not self._terminated:
            self._wake_task = asyncio.create_task(self._wake_loop())

    async def _restart_web_listener(self):
        """按当前配置启停公屏监听（不牵连 MCP 轮询）。"""
        task = self._web_task
        self._web_task = None
        if task:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if self._web_runner is not None:
            try:
                await self._web_runner.cleanup()
            except Exception:
                pass
            self._web_runner = None
        if self._bool("chat_listen_enabled"):
            self._web_task = asyncio.create_task(self._start_web())
        else:
            logger.info("[mc_numen_bridge] 公屏监听已关闭")

    # ---- 配置读取 ---------------------------------------------------------
    def _raw(self, key: str):
        value = self.config.get(key) if isinstance(self.config, dict) else None
        if value in (None, ""):
            return DEFAULTS[key]
        return value

    def _str(self, key: str) -> str:
        value = self._raw(key)
        if isinstance(value, bool):
            return "true" if value else ""
        return str(value).strip()

    def _int(self, key: str) -> int:
        try:
            return int(float(self._raw(key)))
        except (TypeError, ValueError):
            return int(DEFAULTS[key])

    def _bool(self, key: str) -> bool:
        value = self._raw(key)
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on", "开", "启用")
        return bool(value)

    # ---- 好友私聊对照表 ---------------------------------------------------
    # 一项一条 {"qq": "QQ 号", "mc_name": "MC 名"}；配置里也可写成 "QQ号 = MC 名" 的文本
    @staticmethod
    def _parse_bindings(raw) -> list[dict]:
        if raw is None:
            return []
        if isinstance(raw, str):
            rows = [r.strip() for r in raw.replace("，", "\n").replace(",", "\n").splitlines()
                    if r.strip()]
        elif isinstance(raw, (list, tuple)):
            rows = list(raw)
        else:
            raise ValueError("friend_bindings 要是列表或一行一条的文本")
        out: list[dict] = []
        seen_qq: set[str] = set()
        seen_mc: set[str] = set()
        for row in rows:
            if isinstance(row, dict):
                qq = str(row.get("qq") or "").strip()
                mc = str(row.get("mc_name") or "").strip()
            else:
                text = str(row).strip()
                if not text:
                    continue
                sep = "=" if "=" in text else ("：" if "：" in text else ":")
                if sep not in text:
                    raise ValueError(f"看不懂这一行：{text[:40]}（写成 QQ号 = MC 名）")
                left, right = text.split(sep, 1) if sep != "：" else text.split("：", 1)
                qq, mc = left.strip(), right.strip()
            if not qq.isdigit() or not (5 <= len(qq) <= 14):
                raise ValueError(f"QQ 号不对：{qq[:20]}")
            if not (1 <= len(mc) <= 24):
                raise ValueError(f"MC 名不对：{mc[:24]}")
            key_mc = mc.casefold()
            if qq in seen_qq or key_mc in seen_mc:
                raise ValueError(f"重复的对照：{qq} / {mc}")
            seen_qq.add(qq)
            seen_mc.add(key_mc)
            out.append({"qq": qq, "mc_name": mc})
            if len(out) > 20:
                raise ValueError("对照表最多 20 条")
        return out

    def _bindings(self) -> list[dict]:
        try:
            return self._parse_bindings(self._raw("friend_bindings"))
        except ValueError as exc:
            logger.warning("[mc_numen_bridge] friend_bindings 配置有问题：%s", exc)
            return []

    def _binding_by_mc(self, mc_name: str) -> dict | None:
        if not mc_name:
            return None
        key = mc_name.casefold()
        for item in self._bindings():
            if item["mc_name"].casefold() == key:
                return item
        return None

    def _binding_by_qq(self, qq: str) -> dict | None:
        qq = str(qq or "").strip()
        for item in self._bindings():
            if item["qq"] == qq:
                return item
        return None

    def _mc_group_id(self) -> str:
        """MC 群会话用的群号（不存在于 QQ，只是本地这个窗口的标识）。"""
        return (self._str("mc_group_id") or "mc").strip()[:32] or "mc"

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

    # ---- 生命周期 ---------------------------------------------------------
    async def initialize(self):
        self._load_server_config()
        self._task = asyncio.create_task(self._poll_loop())
        if self._bool("chat_listen_enabled"):
            self._web_task = asyncio.create_task(self._start_web())
            self._flush_task = asyncio.create_task(self._flush_loop())
        if self._int("wake_interval_seconds") > 0:
            self._wake_task = asyncio.create_task(self._wake_loop())
        try:
            register = getattr(self.context, "register_web_api", None)
            if callable(register):
                register(f"/{PLUGIN_NAME}/page/status", self.api_status, ["GET"],
                         "MC 桥运行状态（WebUI 面板）")
                register(f"/{PLUGIN_NAME}/page/buffer", self.api_buffer_dump, ["GET"],
                         "MC 桥公屏缓冲内容（WebUI 面板）")
                register(f"/{PLUGIN_NAME}/page/config", self.api_config_get, ["GET"],
                         "MC 桥读取配置（WebUI 面板）")
                register(f"/{PLUGIN_NAME}/page/config", self.api_config_save, ["POST"],
                         "MC 桥保存配置（WebUI 面板）")
        except Exception as exc:
            logger.warning("[mc_numen_bridge] 面板 API 注册失败 error=%s", type(exc).__name__)

    async def terminate(self):
        self._terminated = True
        for task in (self._task, self._web_task, self._flush_task, self._wake_task):
            if task:
                task.cancel()
        for task in (self._task, self._web_task, self._flush_task, self._wake_task):
            if task:
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        if self._web_runner is not None:
            try:
                await self._web_runner.cleanup()
            except Exception:
                pass
        if self._http and not self._http.closed:
            await self._http.close()
        self._task = self._web_task = self._flush_task = self._wake_task = None
        if self._numen_tools:
            try:
                mgr = getattr(getattr(self.context, "provider_manager", None), "llm_tools", None)
                for name in self._numen_tools:
                    mgr.remove_func(name)
                self._numen_tools = []
                self._tools_registered = False
            except Exception:
                pass

    def _load_server_config(self):
        """优先用插件配置里的 mcp_url / mcp_auth_token，否则读 data/mcp_server.json。"""
        url = self._str("mcp_url")
        token = self._str("mcp_auth_token")
        headers: dict = {}
        if not url:
            mcp_config = Path(get_astrbot_data_path()) / "mcp_server.json"
            try:
                cfg = json.loads(mcp_config.read_text(encoding="utf-8"))
                srv = (cfg.get("mcpServers") or {}).get(self._str("mcp_server_name")) or {}
                url = str(srv.get("url") or "").strip()
                headers = dict(srv.get("headers") or {})
            except Exception as exc:
                logger.warning("[mc_numen_bridge] 读 mcp_server.json 失败 error=%s", exc)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._url = url
        self._headers = headers

    # ---- 公屏监听（PC 端脚本 POST 过来）----------------------------------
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
        try:
            data = await request.json()
        except Exception:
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
        self._inject(prefix + text)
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

    # ---- MCP over HTTP ----------------------------------------------------
    def _base_headers(self) -> dict:
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        headers.update(self._headers)
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    @staticmethod
    def _parse_body(text: str) -> dict | None:
        text = (text or "").strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except Exception:
            pass
        for line in text.splitlines():
            if line.startswith("data:"):
                chunk = line[5:].strip()
                if chunk:
                    try:
                        return json.loads(chunk)
                    except Exception:
                        continue
        return None

    async def _rpc(self, method: str, params: dict | None = None, *,
                   notify: bool = False, timeout: float = 30):
        if not self._url:
            return None
        if self._http is None or self._http.closed:
            self._http = aiohttp.ClientSession()
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            self._rid += 1
            body["id"] = self._rid
        async with self._http.post(
            self._url, json=body, headers=self._base_headers(),
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            sid = resp.headers.get("Mcp-Session-Id")
            if sid:
                self._session_id = sid
            text = await resp.text()
        payload = self._parse_body(text)
        if payload is None:
            return None
        if payload.get("error"):
            raise RuntimeError(str(payload["error"])[:200])
        return payload.get("result")

    @staticmethod
    def _image_dir() -> Path:
        """解码出的图片放插件自己的数据目录，不堆在 data/temp。"""
        return Path(get_astrbot_data_path()) / "plugin_data" / PLUGIN_NAME / "images"

    @staticmethod
    def _prune_images(out_dir: Path, keep_seconds: float = 86400.0, keep_max: int = 200) -> None:
        """清掉过期的图片，并只留最近 keep_max 张。"""
        try:
            files = sorted((p for p in out_dir.glob("numen_*") if p.is_file()),
                           key=lambda p: p.stat().st_mtime, reverse=True)
            now = time.time()
            for idx, p in enumerate(files):
                if idx >= keep_max or now - p.stat().st_mtime > keep_seconds:
                    try:
                        p.unlink()
                    except OSError:
                        pass
        except Exception:
            pass

    async def _call_numen_tool(self, name: str, arguments: dict, *, timeout: float = 90) -> str:
        """调用 Numen 的一个工具，把 text 拼起来；图片落到临时目录回路径。"""
        try:
            result = await self._rpc("tools/call", {"name": name, "arguments": arguments},
                                     timeout=timeout)
        except Exception as exc:
            self._connected = False
            return f"[numen] 调用 {name} 失败：{type(exc).__name__}: {str(exc)[:160]}"
        if not isinstance(result, dict):
            return "（无返回内容）"
        parts: list[str] = []
        for item in result.get("content") or []:
            if not isinstance(item, dict):
                continue
            kind = item.get("type")
            if kind == "text":
                parts.append(str(item.get("text") or ""))
            elif kind == "image":
                data = item.get("data") or ""
                mime = str(item.get("mimeType") or "image/png")
                ext = "jpg" if "jpeg" in mime else "png"
                try:
                    raw = base64.b64decode(data)
                    out_dir = self._image_dir()
                    out_dir.mkdir(parents=True, exist_ok=True)
                    path = out_dir / f"numen_{name}_{int(time.time() * 1000)}.{ext}"
                    path.write_bytes(raw)
                    self._prune_images(out_dir)
                    parts.append(f"[图像已存至 {path}]")
                except Exception as exc:
                    parts.append(f"[图像解码失败 {type(exc).__name__}]")
            elif kind == "resource":
                res = item.get("resource") or {}
                parts.append(str(res.get("text") or res.get("uri") or ""))
        return "\n".join(p for p in parts if p) or "（无返回内容）"

    async def _register_numen_tools(self):
        """把 Numen 的 MCP 工具注册成 AstrBot 的 LLM 工具（跳过长轮询和 say）。"""
        if self._tools_registered:
            return
        try:
            result = await self._rpc("tools/list", {}, timeout=15)
        except Exception as exc:
            logger.warning("[mc_numen_bridge] 拉 MCP 工具列表失败 error=%s", type(exc).__name__)
            return
        tools = (result or {}).get("tools") or []
        if not tools:
            return
        added: list[FunctionTool] = []
        for item in tools:
            raw = str(item.get("name") or "").strip()
            if not raw or raw in _NUMEN_TOOL_SKIP:
                continue
            alias = "numen_" + re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")
            src = item.get("inputSchema") or {}
            props = dict(src.get("properties") or {})
            props.pop("companion", None)
            schema: dict = {"type": "object", "properties": props}
            required = [x for x in (src.get("required") or []) if x != "companion"]
            if required:
                schema["required"] = required
            desc = str(item.get("description") or "").strip()
            desc = f"[Minecraft/Numen] {desc}（companion 已自动指定为同伴，不用传）"

            async def handler(event, _raw=raw, **kwargs):
                arguments = dict(kwargs)
                companion = self._str("companion_name")
                if companion:
                    arguments["companion"] = companion
                return await self._call_numen_tool(_raw, arguments)

            added.append(FunctionTool(
                name=alias, description=desc, parameters=schema,
                handler=handler, execution_timeout=90,
            ))
        if not added:
            return
        try:
            self.context.add_llm_tools(*added)
        except Exception as exc:
            logger.warning("[mc_numen_bridge] 注册 Numen 工具失败 error=%s", type(exc).__name__)
            return
        self._tools_registered = True
        self._numen_tools = [t.name for t in added]
        self._note("tools", f"已注册 {len(added)} 个 Numen 工具")
        logger.info("[mc_numen_bridge] 已注册 %d 个 Numen 工具：%s",
                    len(added), ", ".join(self._numen_tools))

    async def _connect(self):
        self._session_id = ""
        self._load_server_config()
        await self._rpc("initialize", {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "astrbot-mc-bridge", "version": PLUGIN_VERSION},
        })
        await self._rpc("notifications/initialized", None, notify=True)
        self._connected = True
        self._note("mcp", f"已连上 {self._url}")
        logger.info("[mc_numen_bridge] 已连上 Numen MCP url=%s", self._url)

    async def _tool(self, name: str, arguments: dict, *, timeout: float = 30) -> str:
        result = await self._rpc("tools/call", {"name": name, "arguments": arguments},
                                 timeout=timeout)
        if not isinstance(result, dict):
            return ""
        parts = []
        for item in result.get("content") or []:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
        return "\n".join(parts)

    @staticmethod
    def _query_speaker(attrs: str) -> str:
        """从 <query ... from="player@xxx (名字)"> 里取出说话人的 MC 名。"""
        raw = _FROM_ATTR_RE.search(attrs or "")
        if not raw:
            return ""
        value = raw.group(1).strip()
        paren = _SPEAKER_PAREN_RE.search(value)
        if paren:
            return paren.group(1).strip()
        return value

    def _owner_queries(self, text: str) -> tuple[list[str], list[str]]:
        """按发言人筛 <query>：返回 (主人的话, 被丢下的别的话)。"""
        owner = self._str("owner_mc_name").casefold()
        self_name = (self._str("self_mc_name") or "").casefold()
        mine, others = [], []
        if not owner:
            # 没填 owner_mc_name 就谁都不认：宁可漏听，也不把别人的话当成主人
            if not getattr(self, "_no_owner_warned", False):
                self._no_owner_warned = True
                logger.warning("[mc_numen_bridge] 未配置 owner_mc_name，游戏里的 <query> 一律忽略")
            return mine, others
        for match in _QUERY_TAG_RE.finditer(text or ""):
            body = (match.group(2) or "").strip()
            if not body:
                continue
            speaker = self._query_speaker(match.group(1)).casefold()
            if speaker and speaker == self_name:
                continue
            if owner:
                if speaker == owner:
                    mine.append(body)
                else:
                    others.append(body)
            else:
                mine.append(body)
        return mine, others

    # ---- 长轮询 -----------------------------------------------------------
    async def _poll_loop(self):
        while True:
            try:
                if not self._connected:
                    await self._connect()
                    await self._register_numen_tools()
                companion = self._str("companion_name")
                if not companion:
                    if not getattr(self, "_no_companion_warned", False):
                        self._no_companion_warned = True
                        logger.warning("[mc_numen_bridge] 未配置 companion_name，暂不轮询游戏里的<query>")
                    await asyncio.sleep(max(1, self._int("backoff_seconds")))
                    continue
                wait = max(0, self._int("poll_wait_seconds"))
                text = await self._tool("get_events",
                                        {"companion": companion, "wait_seconds": wait},
                                        timeout=wait + 15)
                said, others = self._owner_queries(text)
                if others:
                    logger.info("[mc_numen_bridge] 收到不是主人说的 query %d 条，已忽略", len(others))
                if said:
                    # 同一批里连着说的几句并成一条，免得互相打断
                    self._inject("\n".join(said),
                                 sender_name=self._str("owner_mc_name"))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._connected = False
                self._session_id = ""
                self._note("mcp", f"断线 {type(exc).__name__}")
                backoff = max(1, self._int("backoff_seconds"))
                logger.warning("[mc_numen_bridge] 轮询断了，%ss 后重连 error_type=%s error=%s",
                               backoff, type(exc).__name__, str(exc)[:160])
                await asyncio.sleep(backoff)

    # ---- 注入对话管线 -----------------------------------------------------
    def _inject(self, text: str, *, sender_id: str = "", sender_name: str = "",
                group: bool | None = None, wakeup: bool = False):
        """把一句话塞进对话管线。

        默认按 ``mc_group_enabled`` 走：开着一个 MC 专属群会话（群号见
        ``mc_group_id``），每条带发言人身份；关着时退回旧的假私聊（主人或
        指定 QQ 的私聊窗口）。

        sender_id / sender_name：发言人在 MC 里的身份（别人的话也照这个名字走）。
        """
        if not text:
            return
        key = re.sub(r"\s+", "", text)
        now = time.time()
        if not wakeup:
            for item in self._recent_injects:
                if item["key"] == key and now - item["at"] < 8:
                    self._note("dup", f"重复注入已拦下：{text[:60]}")
                    logger.info("[mc_numen_bridge] 重复注入已拦下 len=%d", len(text))
                    return
            self._recent_injects.append({"key": key, "at": now})
        platform_id = self._str("platform_id")
        platform = self.context.get_platform_inst(platform_id)
        if platform is None:
            logger.warning("[mc_numen_bridge] 找不到平台 %s，游戏里的话没接进来", platform_id)
            return
        owner_qq = self._str("owner_qq")
        bot_id = self._str("bot_self_id")
        if not owner_qq or not bot_id:
            logger.warning("[mc_numen_bridge] 未配置 owner_qq / bot_self_id，游戏里的话没接进来")
            return
        use_group = self._bool("mc_group_enabled") if group is None else bool(group)
        uid = str(sender_id or owner_qq)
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

    # ---- 定时唤醒（不触发回复） -------------------------------------------
    _WAKE_TEXT = "定时唤醒：去做点什么。若之前已有命令或目标，则继续遵循。"

    async def _wake_loop(self):
        while not self._terminated:
            interval = self._int("wake_interval_seconds")
            if interval <= 0:
                return
            await asyncio.sleep(interval)
            if self._terminated or self._int("wake_interval_seconds") <= 0:
                continue
            try:
                owner = self._str("owner_qq")
                self._inject(self._str("wake_prompt") or self._WAKE_TEXT, sender_id=owner,
                             sender_name=self._str("owner_mc_name") or "系统",
                             wakeup=True)
                self._note("wake", "定时唤醒")
            except Exception as exc:
                logger.warning("[mc_numen_bridge] 定时唤醒失败 error_type=%s error=%s",
                               type(exc).__name__, str(exc)[:160])

    # ---- 好友私聊接入（单向：只在 QQ 里当对话） -----------------------------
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

    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE, priority=-100)
    async def _friend_qq_to_mc(self, event: AstrMessageEvent):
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

    # ---- 回复说回游戏 -----------------------------------------------------
    def _is_pure_wakeup(self, event: AstrMessageEvent) -> bool:
        """这一轮是不是只有定时唤醒、没混进玩家的话。

        合并过的消息会把多段文本合到 message_str / Plain 里，文本对不上唤醒词
        就说明玩家的真话并进来了，这时候不能再吞。
        """
        wake = " ".join((self._str("wake_prompt") or self._WAKE_TEXT).split())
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

    @filter.on_decorating_result(priority=-1000)
    async def _forward_to_game(self, event: AstrMessageEvent):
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
        try:
            said = False
            if self._str("say_mode").lower() != "tool":
                said = await self._say_via_command(text)
            if not said:
                await self._tool("say", {"companion": self._str("companion_name"),
                                         "text": text}, timeout=20)
            self._note("say", text[:80])
            logger.info("[mc_numen_bridge] 回复已说进游戏 len=%d", len(text))
        except Exception as exc:
            logger.warning("[mc_numen_bridge] 说进游戏失败 error_type=%s error=%s",
                           type(exc).__name__, str(exc)[:160])

    async def _say_via_command(self, text: str) -> bool:
        """/say 发到真公屏；失败返回 False 让调用方回退到 Numen say。"""
        one_line = " ".join(str(text).splitlines()).strip()
        if not one_line:
            return False
        escaped = (one_line.replace("\\", "\\\\").replace('"', '\\"')
                   .replace("\n", "\\n").replace("\r", "\\r"))
        code = ('local ok, res = pcall(minecraft.run_command, "say ' + escaped + '")\n'
                'if not ok then error(tostring(res)) end\n'
                'return tostring(res and res.output and table.concat(res.output, " ") or "ok")')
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
        if not receipt or receipt.lstrip().startswith(("error", "ERR", "x ", "the script")):
            logger.warning("[mc_numen_bridge] /say 回执异常：%s", receipt[:160])
            return False
        return True
