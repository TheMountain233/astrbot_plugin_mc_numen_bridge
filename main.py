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

from .constants import PLUGIN_NAME, PLUGIN_VERSION, PLATFORM_ADAPTER_NAME, DEFAULTS
from .core.utils import parse_bindings
from .adapter import (
    get_active_adapters,
    get_primary_adapter,
    register_activation_listener,
    set_shared_context,
    unregister_activation_listener,
)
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
        self._bridge_active = False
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

    def _resolve_active_adapter(self):
        return get_primary_adapter()

    def _has_enabled_native_adapter(self) -> bool:
        if get_primary_adapter() is not None:
            return True
        pm = getattr(self.context, "platform_manager", None)
        get_insts = getattr(pm, "get_insts", None)
        if callable(get_insts):
            try:
                for inst in get_insts() or []:
                    meta_fn = getattr(inst, "meta", None)
                    meta = meta_fn() if callable(meta_fn) else None
                    if getattr(meta, "name", "") == PLATFORM_ADAPTER_NAME:
                        return True
            except Exception:
                pass
        get_cfg = getattr(self.context, "get_config", None)
        if callable(get_cfg):
            try:
                cfg = get_cfg()
                platforms = cfg.get("platform") if isinstance(cfg, dict) else None
                if isinstance(platforms, list):
                    for item in platforms:
                        if (
                            isinstance(item, dict)
                            and item.get("type") == PLATFORM_ADAPTER_NAME
                            and bool(item.get("enable", False))
                        ):
                            return True
            except Exception:
                pass
        return False

    def _should_run_bridge(self) -> bool:
        mode = self._str("run_mode").lower() or "auto"
        if mode == "bridge":
            return True
        if mode == "adapter":
            return False
        return not self._has_enabled_native_adapter()

    def _active_mode(self) -> str:
        if self._bridge_active:
            return "bridge"
        if self._resolve_active_adapter() is not None:
            return "adapter"
        return "standby"

    def _active_runtime(self):
        if not self._bridge_active:
            adapter = self._resolve_active_adapter()
            if adapter is not None:
                return adapter
        return self

    def _active_adapter_ids(self) -> list[str]:
        return list(get_active_adapters().keys())

    async def _start_bridge_loops(self):
        if self._terminated or self._bridge_active:
            return
        self._bridge_active = True
        await self._load_server_config_async()
        self._task = asyncio.create_task(self._poll_loop())
        if self._bool("chat_listen_enabled"):
            self._web_task = asyncio.create_task(self._start_web())
            self._flush_task = asyncio.create_task(self._flush_loop())
        if self._int("wake_interval_seconds") > 0:
            self._wake_task = asyncio.create_task(self._wake_loop())

    async def _stop_bridge_loops(self):
        self._bridge_active = False
        tasks = (self._task, self._web_task, self._flush_task, self._wake_task)
        self._task = self._web_task = self._flush_task = self._wake_task = None
        for task in tasks:
            if task and not task.done():
                task.cancel()
        for task in tasks:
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
            self._web_runner = None
        self._connected = False
        self._session_id = ""
        adapter = self._resolve_active_adapter()
        if adapter is None or not getattr(adapter, "_tools_registered", False):
            self._unregister_numen_tools()
        else:
            self._numen_tools = []
            self._tools_registered = False

    async def _apply_run_mode(self):
        if self._terminated:
            return
        should_bridge = self._should_run_bridge()
        if should_bridge and not self._bridge_active:
            await self._start_bridge_loops()
        elif not should_bridge and self._bridge_active:
            await self._stop_bridge_loops()

    async def _on_adapter_activated(self, adapter):
        if self._terminated:
            return
        mode = self._str("run_mode").lower() or "auto"
        if mode in ("auto", "adapter") and self._bridge_active:
            adapter_id = adapter.meta().id if callable(getattr(adapter, "meta", None)) else PLATFORM_ADAPTER_NAME
            logger.info(
                "[mc_numen_bridge] 检测到原生平台适配器 %s 已激活，借壳桥接模式自动让出 MCP 与公屏监听端口",
                adapter_id,
            )
            await self._stop_bridge_loops()
            self._note("config", f"已自动切换至独立平台模式（{adapter_id}）")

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
            if self._should_run_bridge():
                self._unregister_numen_tools()
            await self._load_server_config_async()
        if self._should_run_bridge() and not self._terminated:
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
        if self._should_run_bridge() and self._int("wake_interval_seconds") > 0 and not self._terminated:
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
        if self._should_run_bridge() and self._bool("chat_listen_enabled") and not self._terminated:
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
        """MC 群窗口 / 原生平台窗口的请求：往 system prompt 里加一段现场提示。"""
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
        return parse_bindings(raw)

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
        set_shared_context(self.context)
        register_activation_listener(self._on_adapter_activated)
        await self._apply_run_mode()
        if not self._bridge_active:
            await self._load_server_config_async()
            logger.info(
                "[mc_numen_bridge] 当前处于 %s 模式（run_mode=%s），借壳桥接轮询与公屏监听已暂停，避免与原生平台适配器冲突",
                self._active_mode(),
                self._str("run_mode") or "auto",
            )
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
        unregister_activation_listener(self._on_adapter_activated)
        await self._stop_bridge_loops()
        if self._http and not self._http.closed:
            await self._http.close()
        if not get_active_adapters():
            set_shared_context(None)
