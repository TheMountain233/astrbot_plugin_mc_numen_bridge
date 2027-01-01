"""MC 桥（Numen）——把 Minecraft 里的对话接进 AstrBot 回复管线。

模块划分（0.6.0 起从单个 main.py 拆出）：
- ``constants.py``     默认配置、提示词、正则、面板字段表
- ``mcp_client.py``    McpMixin：Numen MCP 连接、长轮询、numen_* 工具注册
- ``chat_listener.py`` ChatListenerMixin：公屏监听 HTTP 入口与旁观缓冲投递
- ``inject.py``        InjectMixin：消息注入、定时唤醒、回复说回游戏、现场提示词
- ``panel_api.py``     PanelApiMixin：WebUI 桥接面板的状态 / 配置 API
- ``main.py``          本文件：插件类本体、生命周期、配置读取小工具

说明：本插件由 AI（DeepSeek 生成代码与文档，Gemini 设计 WebUI 与 logo）
生成，并由使用者测试/调整；使用前请阅读
README.md 与 DISCLAIMER.md。
"""
from __future__ import annotations

import asyncio
from collections import deque

import aiohttp

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

from .constants import PLUGIN_NAME, PLUGIN_VERSION, DEFAULTS
from .mcp_client import McpMixin
from .chat_listener import ChatListenerMixin
from .inject import InjectMixin
from .panel_api import PanelApiMixin


@register(
    PLUGIN_NAME,
    "TheMountain233（AI 生成）",
    "MC 桥（Numen）：把 Minecraft 里的对话接进 AstrBot 回复管线",
    PLUGIN_VERSION,
)
class McBridge(McpMixin, ChatListenerMixin, InjectMixin, PanelApiMixin, Star):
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
        self._mcp_lock = asyncio.Lock()
        self._session_id = ""
        self._rid = 0
        self._msg_seq = 0
        self._url = ""
        self._headers: dict = {}
        self._connected = False
        self._public_buffer: deque[str] = deque(maxlen=max(1, self._int("max_buffer")))
        self._buffer_since = 0.0
        self._numen_tools: list[str] = []
        self._tools_registered = False
        # 同一句话短时间被两条路（公屏监听 / Numen 轮询）都送来时，只算一次
        self._recent_injects: deque[dict] = deque(maxlen=20)
        logger.info("[mc_numen_bridge] 已就位（版本 %s，AI 生成）", PLUGIN_VERSION)

    def _resize_public_buffer(self):
        """按当前 max_buffer 配置重建公屏缓冲区。"""
        new_max = max(1, self._int("max_buffer"))
        if self._public_buffer.maxlen != new_max:
            self._public_buffer = deque(self._public_buffer, maxlen=new_max)

    async def _restart_poll_loop(self):
        """主动取消并重启 MCP 轮询；重置连接与工具状态，重连后重新拉取工具。"""
        task = self._task
        self._task = None
        if task:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        async with self._get_mcp_lock():
            self._connected = False
            self._session_id = ""
            self._unregister_numen_tools()
            await self._load_server_config_async()
        if not self._terminated:
            self._task = asyncio.create_task(self._poll_loop())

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
        """按当前配置同步启停公屏监听与旁观投递循环（不牵连 MCP 轮询）。"""
        for attr in ("_web_task", "_flush_task"):
            task = getattr(self, attr, None)
            setattr(self, attr, None)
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
        if self._bool("chat_listen_enabled") and not self._terminated:
            self._web_task = asyncio.create_task(self._start_web())
            self._flush_task = asyncio.create_task(self._flush_loop())
        else:
            logger.info("[mc_numen_bridge] 公屏监听已关闭")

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

    # ---- 事件钩子（必须留在入口模块：AstrBot 按 handler_module_path 找插件注册表） ----
    @filter.on_llm_request()
    async def on_mc_llm_request(self, event, req):
        """MC 群窗口的请求：往 system prompt 里加一段现场提示。"""
        return await self._on_llm_request_impl(event, req)

    @filter.on_decorating_result(priority=-1000)
    async def _forward_to_game(self, event: AstrMessageEvent):
        """回复说回游戏 / 定时唤醒吞回复。"""
        return await self._forward_to_game_impl(event)

    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE, priority=-100)
    async def _friend_qq_to_mc(self, event: AstrMessageEvent):
        """对照表里的 QQ 好友发私聊：只记一笔，交给正常对话管线在 QQ 里回。"""
        return await self._friend_qq_to_mc_impl(event)

    @staticmethod
    def _parse_bindings(raw) -> list[dict]:
        if raw is None:
            return []
        if isinstance(raw, str):
            rows = [r.strip() for r in raw.replace("，", "\n").replace(",", "\n").splitlines()
                    if r.strip() and not r.strip().startswith("#")]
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
                if not text or text.startswith("#"):
                    continue
                sep = "=" if "=" in text else ("：" if "：" in text else ":")
                if sep not in text:
                    raise ValueError(f"看不懂这一行：{text[:40]}（写成 QQ号 = MC 名）")
                left, right = text.split(sep, 1)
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

    async def initialize(self):
        await self._load_server_config_async()
        self._task = asyncio.create_task(self._poll_loop())
        if self._bool("chat_listen_enabled"):
            self._web_task = asyncio.create_task(self._start_web())
            self._flush_task = asyncio.create_task(self._flush_loop())
        if self._int("wake_interval_seconds") > 0:
            self._wake_task = asyncio.create_task(self._wake_loop())
        try:
            register_api = getattr(self.context, "register_web_api", None)
            if callable(register_api):
                register_api(f"/{PLUGIN_NAME}/page/status", self.api_status, ["GET"],
                             "MC 桥运行状态（WebUI 面板）")
                register_api(f"/{PLUGIN_NAME}/page/buffer", self.api_buffer_dump, ["GET"],
                             "MC 桥公屏缓冲内容（WebUI 面板）")
                register_api(f"/{PLUGIN_NAME}/page/config", self.api_config_get, ["GET"],
                             "MC 桥读取配置（WebUI 面板）")
                register_api(f"/{PLUGIN_NAME}/page/config", self.api_config_save, ["POST"],
                             "MC 桥保存配置（WebUI 面板）")
                register_api(f"/{PLUGIN_NAME}/page/test_mcp", self.api_test_mcp, ["POST"],
                             "MC 桥测试 MCP 连接（WebUI 面板）")
                register_api(f"/{PLUGIN_NAME}/page/test_say", self.api_test_say, ["POST"],
                             "MC 桥测试回复发进游戏（WebUI 面板）")
                register_api(f"/{PLUGIN_NAME}/page/script", self.api_script_download, ["POST"],
                             "MC 桥生成预填的 PC 公屏监听脚本（WebUI 面板）")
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
        self._unregister_numen_tools()
