"""MC 桥（Numen）——把 Minecraft 里的对话接进 AstrBot 回复管线。

模块划分：
- ``constants.py``     默认配置、提示词、正则、面板字段表
- ``core/``            无状态公共内核（日志解析、去重、/say 清洗分段、世界标签、鉴权与工具函数）
- ``adapter/``         可选原生平台适配器 ``minecraft_numen``（MinecraftNumenAdapter / MinecraftNumenEvent）
- ``mcp_client.py``    McpMixin：Numen MCP 连接、长轮询、numen_* 工具注册
- ``chat_listener.py`` ChatListenerMixin：公屏监听 HTTP 入口与旁观缓冲投递
- ``inject.py``        InjectMixin：消息注入、定时唤醒、回复说回游戏、现场提示词
- ``panel_api.py``     PanelApiMixin：WebUI 桥接面板的状态 / 配置 / 诊断 / 脚本生成 API
- ``main.py``          本文件：插件类本体、生命周期、双模式协同与配置双向同步

说明：本插件由 AI 协作生成并经作者 TheMountain233 测试与调整——早期核心代码与文档由 DeepSeek 生成，
WebUI 面板与 logo 由 Gemini 设计，可靠性/安全加固、独立平台适配器、配置双向同步、世界标签与测试
由 Antigravity（Google DeepMind）完成；使用前请阅读 README.md、LICENSE 与 DISCLAIMER.md。
"""
from __future__ import annotations

import asyncio
from collections import deque

import aiohttp

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

from .constants import PLUGIN_NAME, PLUGIN_VERSION, PLATFORM_ADAPTER_NAME, DEFAULTS
from .core.utils import parse_bindings, sanitize_native_user_id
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
        _pm, _astrbot_cfg, platforms = self._locate_platform_manager_and_list()
        if isinstance(platforms, list):
            for item in platforms:
                if (
                    isinstance(item, dict)
                    and item.get("type") == PLATFORM_ADAPTER_NAME
                    and bool(item.get("enable", False))
                ):
                    return True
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
        await self._sync_native_adapter_to_bridge_config(adapter)
        mode = self._str("run_mode").lower() or "auto"
        if mode in ("auto", "adapter") and self._bridge_active:
            adapter_id = adapter.meta().id if callable(getattr(adapter, "meta", None)) else PLATFORM_ADAPTER_NAME
            logger.info(
                "[mc_numen_bridge] 检测到原生平台适配器 %s 已激活，借壳桥接模式自动让出 MCP 与公屏监听端口",
                adapter_id,
            )
            await self._stop_bridge_loops()
            self._note("config", f"已自动切换至独立平台模式（{adapter_id}）")

    _SHARED_STR_SYNC_KEYS = (
        "mcp_server_name",
        "mcp_url",
        "mcp_auth_token",
        "companion_name",
        "owner_mc_name",
        "self_mc_name",
        "say_mode",
        "chat_listen_host",
        "chat_listen_token",
        "wake_prompt",
        "mc_scene_prompt",
        "world_pack_name",
        "world_name",
    )
    _SHARED_INT_SYNC_KEYS = (
        "poll_wait_seconds",
        "backoff_seconds",
        "chat_listen_port",
        "max_buffer",
        "public_flush_seconds",
        "wake_interval_seconds",
    )
    _SHARED_BOOL_SYNC_KEYS = (
        "chat_listen_enabled",
        "ignore_voice_subtitle_echo",
        "wake_swallow_reply",
        "world_tag_enabled",
    )
    _ALL_SYNC_BRIDGE_KEYS = frozenset(
        _SHARED_STR_SYNC_KEYS
        + _SHARED_INT_SYNC_KEYS
        + _SHARED_BOOL_SYNC_KEYS
        + ("mc_group_enabled", "mc_group_id")
    )

    def _build_shared_adapter_fields_from_bridge(self) -> dict:
        raw_gid = self._str("mc_group_id")
        gid = sanitize_native_user_id(raw_gid if raw_gid else "mc_world", fallback="mc_world")[:32]
        out: dict = {
            "session_mode": "group" if self._bool("mc_group_enabled") else "private",
            "mc_group_id": gid,
        }
        for key in self._SHARED_STR_SYNC_KEYS:
            out[key] = self._str(key)
        if not out["mcp_server_name"]:
            out["mcp_server_name"] = "numen"
        if not out["say_mode"]:
            out["say_mode"] = "command"
        if not out["chat_listen_host"]:
            out["chat_listen_host"] = "127.0.0.1"
        for key in self._SHARED_INT_SYNC_KEYS:
            out[key] = self._int(key)
        for key in self._SHARED_BOOL_SYNC_KEYS:
            out[key] = self._bool(key)
        return out

    def _build_adapter_config_from_bridge(self, adapter_id: str = PLATFORM_ADAPTER_NAME) -> dict:
        """按当前借壳桥接配置生成完整的 minecraft_numen 独立平台适配器配置字典。"""
        cfg = {
            "id": adapter_id,
            "type": PLATFORM_ADAPTER_NAME,
            "enable": True,
        }
        cfg.update(self._build_shared_adapter_fields_from_bridge())
        return cfg

    def _locate_platform_manager_and_list(self):
        pm = getattr(self.context, "platform_manager", None)
        astrbot_cfg = getattr(pm, "astrbot_config", None) if pm is not None else None
        if astrbot_cfg is None:
            get_cfg = getattr(self.context, "get_config", None)
            if callable(get_cfg):
                try:
                    astrbot_cfg = get_cfg()
                except Exception:
                    astrbot_cfg = None
        platforms = getattr(pm, "platforms_config", None) if pm is not None else None
        if not isinstance(platforms, list) and isinstance(astrbot_cfg, dict):
            cand = astrbot_cfg.get("platform")
            if isinstance(cand, list):
                platforms = cand
        return pm, astrbot_cfg, platforms

    @staticmethod
    async def _reload_platform_entry(pm, entry: dict) -> None:
        reload_fn = getattr(pm, "reload", None)
        if callable(reload_fn):
            await reload_fn(entry)
            return
        load_fn = getattr(pm, "load_platform", None)
        if callable(load_fn):
            await load_fn(entry)

    async def _sync_native_adapter_to_bridge_config(self, adapter) -> bool:
        """独立平台在「消息平台」侧被修改并启动时，反向同步共享配置回插件配置（防循环）。"""
        if not isinstance(self.config, dict) or adapter is None:
            return False
        updates: dict = {}
        for key in self._SHARED_STR_SYNC_KEYS:
            val = adapter._str(key)
            if self._str(key) != val:
                updates[key] = val
        for key in self._SHARED_INT_SYNC_KEYS:
            val = adapter._int(key)
            if self._int(key) != val:
                updates[key] = val
        for key in self._SHARED_BOOL_SYNC_KEYS:
            val = adapter._bool(key)
            if self._bool(key) != val:
                updates[key] = val
        want_group = adapter._str("session_mode").lower() == "group"
        if self._bool("mc_group_enabled") != want_group:
            updates["mc_group_enabled"] = want_group
        gid = adapter._mc_group_id()
        if gid and self._str("mc_group_id") != gid:
            updates["mc_group_id"] = gid
        if not updates:
            return False
        self.config.update(updates)
        if "max_buffer" in updates:
            self._resize_public_buffer()
        saver = getattr(self.config, "save_config", None)
        if callable(saver):
            try:
                await asyncio.to_thread(saver)
            except Exception as exc:
                logger.warning(
                    "[mc_numen_bridge] 反向同步独立平台配置保存失败 error_type=%s",
                    type(exc).__name__,
                )
        logger.info(
            "[mc_numen_bridge] 已从独立平台反向同步 %d 项共享配置：%s",
            len(updates),
            ", ".join(sorted(updates)),
        )
        return True

    async def _sync_bridge_config_to_native_adapter(self, *, reload_enabled: bool = True) -> tuple[str, str]:
        """将当前借壳桥接的共享配置同步到已有的 minecraft_numen 消息平台实例。

        - 若已有启用中的实例：同步写入并重载，立刻热生效；
        - 若仅有已停用的实例：静默同步配置并保存，不改变其停用状态；
        - 若尚无 minecraft_numen 实例：返回 ``("none", "")``（不擅自新建）。
        """
        pm, astrbot_cfg, platforms = self._locate_platform_manager_and_list()
        if pm is None or not isinstance(platforms, list):
            return ("unavailable", "")
        existing = [
            item for item in platforms
            if isinstance(item, dict) and item.get("type") == PLATFORM_ADAPTER_NAME
        ]
        if not existing:
            return ("none", "")

        shared = self._build_shared_adapter_fields_from_bridge()
        changed_targets: list[dict] = []
        for entry in existing:
            dirty = False
            for k, v in shared.items():
                if entry.get(k) != v:
                    entry[k] = v
                    dirty = True
            if dirty:
                changed_targets.append(entry)

        if not changed_targets:
            return ("unchanged", "")

        saver = getattr(astrbot_cfg, "save_config", None)
        if callable(saver):
            await asyncio.to_thread(saver)

        reloaded_ids: list[str] = []
        if reload_enabled:
            for entry in changed_targets:
                if bool(entry.get("enable", False)):
                    await self._reload_platform_entry(pm, entry)
                    reloaded_ids.append(str(entry.get("id") or PLATFORM_ADAPTER_NAME))

        if reloaded_ids:
            ids_str = ", ".join(reloaded_ids)
            self._note("config", f"已同步配置并重载独立平台：{ids_str}")
            return ("reloaded", f"已自动同步到独立平台 {ids_str} 并重载生效")
        ids_str = ", ".join(str(e.get("id") or PLATFORM_ADAPTER_NAME) for e in changed_targets)
        return ("saved", f"已同步保存到未启用的独立平台配置：{ids_str}")

    @staticmethod
    def _is_platform_manager_initialized(pm) -> bool:
        """判断 PlatformManager 是否已完成冷启动初始化。

        AstrBot 启动顺序为先 PluginManager.reload()、后 PlatformManager.initialize()。
        冷启动期间 PlatformManager 尚未初始化（platform_insts 与 _inst_map 均为空），
        此时仅写入并保存平台配置，交由随后的 PlatformManager.initialize() 统一加载，
        避免同一适配器被实例化两次并触发公屏监听端口冲突。
        """
        insts = getattr(pm, "platform_insts", None)
        if isinstance(insts, (list, tuple)) and len(insts) > 0:
            return True
        inst_map = getattr(pm, "_inst_map", None)
        if isinstance(inst_map, dict) and len(inst_map) > 0:
            return True
        return False

    async def _ensure_native_adapter_from_bridge(
        self,
        *,
        overwrite: bool = False,
        reload_now: bool = True,
    ) -> tuple[str, str]:
        """根据当前借壳桥接配置，自动新增、启用或覆盖同步 minecraft_numen 消息平台实例。

        返回 ``(action, detail)``：
        - ``created``：此前无 minecraft_numen 平台，已按借壳配置自动新建并启用
        - ``enabled``：此前有已停用的 minecraft_numen 平台，已自动启用（保留或同步配置）
        - ``synced``：``overwrite=True`` 时已将借壳配置同步覆盖到已有平台并重载
        - ``exists``：已有启用中的 minecraft_numen 平台且未要求覆盖，直接复用
        - ``unavailable`` / ``error``：当前环境不支持自动操作或执行异常
        """
        pm, astrbot_cfg, platforms = self._locate_platform_manager_and_list()
        if pm is None or not isinstance(platforms, list):
            return (
                "unavailable",
                "当前 AstrBot 环境暂不支持自动新增消息平台，请手动前往「消息平台 → 新增适配器」添加 minecraft_numen",
            )

        existing = [
            item for item in platforms
            if isinstance(item, dict) and item.get("type") == PLATFORM_ADAPTER_NAME
        ]

        async def _save_astrbot_config():
            saver = getattr(astrbot_cfg, "save_config", None)
            if callable(saver):
                await asyncio.to_thread(saver)

        try:
            if existing and not overwrite:
                enabled_item = next((x for x in existing if bool(x.get("enable", False))), None)
                if enabled_item is not None:
                    aid = str(enabled_item.get("id") or PLATFORM_ADAPTER_NAME)
                    if reload_now and self._resolve_active_adapter() is None:
                        await self._stop_bridge_loops()
                        await self._reload_platform_entry(pm, enabled_item)
                        self._note("config", f"已重新加载独立平台 {aid}")
                        return ("enabled", f"已重新加载已启用的独立平台 {aid}")
                    return ("exists", f"已检测到启用中的独立平台 {aid}，保留其现有配置")

                target = existing[0]
                aid = str(target.get("id") or PLATFORM_ADAPTER_NAME)
                await self._stop_bridge_loops()
                target["enable"] = True
                target.update(self._build_shared_adapter_fields_from_bridge())
                await _save_astrbot_config()
                if reload_now:
                    await self._reload_platform_entry(pm, target)
                self._note("config", f"已同步借壳配置并启用独立平台 {aid}")
                logger.info("[mc_numen_bridge] 已同步借壳配置并自动启用独立平台 %s", aid)
                return ("enabled", f"已同步借壳配置并自动启用独立平台 {aid}（session_mode={target['session_mode']}）")

            if existing and overwrite:
                target = next((x for x in existing if bool(x.get("enable", False))), existing[0])
                aid = str(target.get("id") or PLATFORM_ADAPTER_NAME)
                await self._stop_bridge_loops()
                new_cfg = self._build_adapter_config_from_bridge(aid)
                target.update(new_cfg)
                await _save_astrbot_config()
                if reload_now:
                    await self._reload_platform_entry(pm, target)
                self._note("config", f"已将借壳配置同步覆盖到独立平台 {aid}")
                logger.info(
                    "[mc_numen_bridge] 已将借壳配置同步覆盖到独立平台 %s（session_mode=%s）",
                    aid, new_cfg["session_mode"],
                )
                return (
                    "synced",
                    f"已将当前借壳配置同步覆盖到独立平台 {aid} 并重新加载（session_mode={new_cfg['session_mode']}）",
                )

            used_ids = {
                str(item.get("id") or "").strip()
                for item in platforms
                if isinstance(item, dict)
            }
            adapter_id = PLATFORM_ADAPTER_NAME
            suffix = 1
            while adapter_id in used_ids:
                adapter_id = f"{PLATFORM_ADAPTER_NAME}_{suffix}"
                suffix += 1

            await self._stop_bridge_loops()
            entry = self._build_adapter_config_from_bridge(adapter_id)
            platforms.append(entry)
            await _save_astrbot_config()
            if reload_now:
                await self._reload_platform_entry(pm, entry)
            self._note("config", f"已自动新增并启用独立平台 {adapter_id}")
            logger.info(
                "[mc_numen_bridge] 已根据借壳桥接配置自动新增并启用独立平台 %s（session_mode=%s）",
                adapter_id, entry["session_mode"],
            )
            return (
                "created",
                f"已根据当前借壳配置自动新增并启用消息平台 {adapter_id}（session_mode={entry['session_mode']}）",
            )
        except Exception as exc:
            logger.warning(
                "[mc_numen_bridge] 自动新增/同步独立平台失败 error_type=%s error=%s",
                type(exc).__name__, str(exc)[:160],
            )
            return ("error", f"自动新增/同步独立平台失败：{type(exc).__name__}: {str(exc)[:120]}")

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

    async def _stop_native_adapters(self) -> None:
        """插件停用/重载时同步停止所有运行中的 minecraft_numen 独立平台实例。

        AstrBot 的 ``PluginManager.turn_off_plugin()`` 只会调用插件 ``terminate()``
        并注销适配器注册表，不会自动终止 ``PlatformManager`` 中已在运行的适配器实例；
        这里显式调用 ``platform_manager.terminate_platform()``（不改配置文件中的
        ``enable`` 开关），确保停用插件后立刻停止 MCP 轮询、定时唤醒与 8766 监听。
        """
        pm = getattr(self.context, "platform_manager", None)
        targets: dict[str, object] = {}
        for aid, inst in list(get_active_adapters().items()):
            targets[str(aid)] = inst

        insts = []
        get_insts = getattr(pm, "get_insts", None)
        if callable(get_insts):
            try:
                insts = list(get_insts() or [])
            except Exception:
                insts = []
        elif pm is not None:
            raw_insts = getattr(pm, "platform_insts", None)
            if isinstance(raw_insts, (list, tuple)):
                insts = list(raw_insts)

        for inst in insts:
            try:
                meta_fn = getattr(inst, "meta", None)
                meta = meta_fn() if callable(meta_fn) else None
                if getattr(meta, "name", "") != PLATFORM_ADAPTER_NAME:
                    continue
                aid = str(
                    getattr(meta, "id", "")
                    or (getattr(inst, "config", {}) or {}).get("id")
                    or PLATFORM_ADAPTER_NAME
                )
                targets.setdefault(aid, inst)
            except Exception:
                continue

        if not targets:
            return

        terminate_platform = getattr(pm, "terminate_platform", None) if pm is not None else None
        stopped_ids: list[str] = []
        for aid, inst in targets.items():
            if callable(terminate_platform):
                try:
                    await terminate_platform(aid)
                except Exception as exc:
                    logger.warning(
                        "[mc_numen_bridge] 通过 PlatformManager 停止独立平台 %s 失败 error_type=%s",
                        aid,
                        type(exc).__name__,
                    )
            if not getattr(inst, "_terminated", False) or aid in get_active_adapters():
                term_fn = getattr(inst, "terminate", None)
                if callable(term_fn):
                    try:
                        await term_fn()
                    except Exception as exc:
                        logger.warning(
                            "[mc_numen_bridge] 停止独立平台实例 %s 失败 error_type=%s",
                            aid,
                            type(exc).__name__,
                        )
            stopped_ids.append(aid)

        logger.info(
            "[mc_numen_bridge] 插件已停用，已同步停止运行中的独立平台实例：%s",
            ", ".join(stopped_ids),
        )

    async def _restore_enabled_native_adapters(self) -> None:
        """插件重新启用或热重载时，恢复配置中已启用但尚未运行的 minecraft_numen 实例。"""
        pm, _astrbot_cfg, platforms = self._locate_platform_manager_and_list()
        if pm is None or not isinstance(platforms, list) or not self._is_platform_manager_initialized(pm):
            return

        live_ids = set(get_active_adapters().keys())
        get_insts = getattr(pm, "get_insts", None)
        if callable(get_insts):
            try:
                for inst in get_insts() or []:
                    meta_fn = getattr(inst, "meta", None)
                    meta = meta_fn() if callable(meta_fn) else None
                    if getattr(meta, "name", "") == PLATFORM_ADAPTER_NAME:
                        aid = str(getattr(meta, "id", "") or PLATFORM_ADAPTER_NAME)
                        live_ids.add(aid)
            except Exception:
                pass

        for entry in platforms:
            if (
                not isinstance(entry, dict)
                or entry.get("type") != PLATFORM_ADAPTER_NAME
                or not bool(entry.get("enable", False))
            ):
                continue
            aid = str(entry.get("id") or PLATFORM_ADAPTER_NAME)
            if aid in live_ids:
                continue
            try:
                await self._reload_platform_entry(pm, entry)
                live_ids.add(aid)
                logger.info("[mc_numen_bridge] 已恢复启用中的独立平台实例：%s", aid)
            except Exception as exc:
                logger.warning(
                    "[mc_numen_bridge] 恢复独立平台实例 %s 失败 error_type=%s",
                    aid,
                    type(exc).__name__,
                )

    async def initialize(self):
        set_shared_context(self.context)
        register_activation_listener(self._on_adapter_activated)
        existing_adapter = self._resolve_active_adapter()
        if existing_adapter is not None:
            await self._sync_native_adapter_to_bridge_config(existing_adapter)
        await self._apply_run_mode()
        mode = self._str("run_mode").lower() or "auto"
        pm = getattr(self.context, "platform_manager", None)
        pm_ready = self._is_platform_manager_initialized(pm) if pm is not None else False
        if mode == "adapter":
            action, detail = await self._ensure_native_adapter_from_bridge(
                overwrite=False,
                reload_now=pm_ready,
            )
            if action in ("created", "enabled"):
                logger.info("[mc_numen_bridge] %s", detail)
        elif mode == "auto" and pm_ready:
            await self._restore_enabled_native_adapters()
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
                register_api(f"/{PLUGIN_NAME}/page/provision_adapter", self.api_provision_adapter, ["POST"],
                             "MC 桥根据借壳配置自动新增或同步独立消息平台（WebUI 面板）")
        except Exception as exc:
            logger.warning("[mc_numen_bridge] 面板 API 注册失败 error=%s", type(exc).__name__)

    async def terminate(self):
        self._terminated = True
        unregister_activation_listener(self._on_adapter_activated)
        await self._stop_native_adapters()
        await self._stop_bridge_loops()
        if self._http and not self._http.closed:
            await self._http.close()
        if not get_active_adapters():
            set_shared_context(None)
