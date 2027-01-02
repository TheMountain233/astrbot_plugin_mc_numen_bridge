"""MC 星灵桥原生平台适配器：MinecraftNumenAdapter（Platform Adapter）。

在 AstrBot WebUI「消息平台 → 新增适配器」中注册为独立平台 ``minecraft_numen``，
不依赖 QQ/OneBot，适合无 QQ 用户或希望通过跨平台账号关联（account_link）
独立接入 Minecraft 的用户。
"""
from __future__ import annotations

import asyncio
import inspect
import time
from collections import deque
from typing import Any, Callable

import aiohttp
from aiohttp import web

from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.api.message_components import Plain
from astrbot.api.platform import (
    AstrBotMessage,
    Group,
    MessageMember,
    MessageType,
    Platform,
    PlatformMetadata,
)

try:
    from astrbot.api.platform import register_platform_adapter
except ImportError:  # pragma: no cover - 兼容旧版或精简环境
    def register_platform_adapter(*args, **kwargs):
        return lambda cls: cls

from ..chat_listener import ChatListenerMixin
from ..constants import ADAPTER_DEFAULTS, PLATFORM_ADAPTER_NAME, PLUGIN_VERSION
from ..core.chat_parser import parse_chat_payload
from ..core.dedup import InjectDeduplicator
from ..core.say_service import extract_chain_text
from ..core.utils import sanitize_native_user_id
from ..inject import InjectMixin
from ..mcp_client import McpMixin
from .mc_event import MinecraftNumenEvent


# ---- 活跃适配器实例与插件协同注册表 ----
_ACTIVE_ADAPTERS: dict[str, "MinecraftNumenAdapter"] = {}
_SHARED_CONTEXT: Any = None
_ACTIVATION_LISTENERS: list[Callable[["MinecraftNumenAdapter"], Any]] = []


def get_active_adapters() -> dict[str, "MinecraftNumenAdapter"]:
    return dict(_ACTIVE_ADAPTERS)


def get_primary_adapter() -> "MinecraftNumenAdapter | None":
    for inst in _ACTIVE_ADAPTERS.values():
        if not getattr(inst, "_terminated", False):
            return inst
    return None


def set_shared_context(context: Any) -> None:
    global _SHARED_CONTEXT
    _SHARED_CONTEXT = context


def register_activation_listener(callback: Callable[["MinecraftNumenAdapter"], Any]) -> None:
    if callback not in _ACTIVATION_LISTENERS:
        _ACTIVATION_LISTENERS.append(callback)


def unregister_activation_listener(callback: Callable[["MinecraftNumenAdapter"], Any]) -> None:
    if callback in _ACTIVATION_LISTENERS:
        _ACTIVATION_LISTENERS.remove(callback)


_ADAPTER_CONFIG_METADATA = {
    "mcp_server_name": {
        "description": "MCP 服务器名",
        "hint": "data/mcp_server.json 中 Numen 条目名称（mcp_url 留空时生效）。",
        "type": "string",
    },
    "mcp_url": {
        "description": "MCP 地址（可选覆盖）",
        "hint": "留空则读 data/mcp_server.json；单独填写如 http://<电脑IP>:8765/mcp。",
        "type": "string",
    },
    "mcp_auth_token": {
        "description": "MCP 鉴权令牌（可选覆盖）",
        "hint": "留空则沿用 mcp_server.json 里的 headers；填写后以 Authorization: Bearer 发送。",
        "type": "string",
    },
    "companion_name": {
        "description": "同伴名",
        "hint": "Numen 中要驱动的同伴名字或 id（必填）。",
        "type": "string",
    },
    "owner_mc_name": {
        "description": "主人在 MC 里的名字",
        "hint": "主人的 Minecraft 玩家名；<query> 与私聊模式用来识别主人。",
        "type": "string",
    },
    "self_mc_name": {
        "description": "机器人在 MC 里的名字",
        "hint": "用于过滤自己的公屏发言与 /say 回声。",
        "type": "string",
    },
    "session_mode": {
        "description": "会话模式",
        "hint": "private：私聊模式（推荐与陪伴插件做跨平台账号关联共享人格和记忆）；group：公屏群聊模式（全员实时进群）。",
        "type": "string",
        "options": ["private", "group"],
    },
    "mc_group_id": {
        "description": "群聊会话 ID",
        "hint": "session_mode=group 时使用的本地群标识（不含冒号与空格），默认 mc_world。",
        "type": "string",
    },
    "say_mode": {
        "description": "回复发回游戏方式",
        "hint": "command：用 /say 发真公屏（失败自动回退 say）；tool：走 Numen say。",
        "type": "string",
        "options": ["command", "tool"],
    },
    "chat_listen_enabled": {
        "description": "启用公屏监听",
        "hint": "开 HTTP 端口收 PC 脚本推来的公屏日志。",
        "type": "bool",
    },
    "chat_listen_host": {
        "description": "公屏监听地址",
        "hint": "默认 127.0.0.1；跨机改 0.0.0.0 时强烈建议配置 chat_listen_token。",
        "type": "string",
    },
    "chat_listen_port": {
        "description": "公屏监听端口",
        "hint": "默认 8766。",
        "type": "int",
    },
    "chat_listen_token": {
        "description": "公屏监听鉴权令牌（可选）",
        "hint": "留空不校验；填写后校验 X-Bridge-Token 或 Authorization: Bearer。",
        "type": "string",
    },
    "ignore_voice_subtitle_echo": {
        "description": "忽略公屏语音字幕回声",
        "hint": "开启（默认）：跳过日志脚本抓到的 [语音] <玩家> ... 字幕回声，防止与 SVC Voice Bridge Webhook 重复推送或绕过同伴收音半径；关闭：把公屏 [语音] 字幕还原为玩家发言。",
        "type": "bool",
    },
    "max_buffer": {
        "description": "公屏旁观缓冲行数",
        "hint": "session_mode=private 时最多攒多少行别人的公屏消息。",
        "type": "int",
    },
    "public_flush_seconds": {
        "description": "旁观公屏投递间隔（秒）",
        "hint": "session_mode=private 且大于 0 时定时投递旁观缓冲，0 关闭。",
        "type": "int",
    },
    "poll_wait_seconds": {
        "description": "长轮询等待秒数",
        "hint": "建议 10～50。",
        "type": "int",
    },
    "backoff_seconds": {
        "description": "断线重连间隔（秒）",
        "hint": "轮询出错后等待秒数。",
        "type": "int",
    },
    "wake_interval_seconds": {
        "description": "定时唤醒间隔（秒，0=关）",
        "hint": "大于 0 时每隔这么多秒注入一条定时唤醒消息。",
        "type": "int",
    },
    "wake_prompt": {
        "description": "定时唤醒提示词（留空用内置默认）",
        "type": "text",
    },
    "wake_swallow_reply": {
        "description": "定时唤醒吞掉回复",
        "type": "bool",
    },
    "mc_scene_prompt": {
        "description": "Minecraft 现场提示词（留空用内置默认）",
        "type": "text",
    },
    "world_tag_enabled": {
        "description": "启用整合包/存档世界标签",
        "hint": "开启后在注入消息前附带 [MC·整合包 / 存档] 并在 system prompt 注明当前世界，帮助记忆区分不同整合包与同名存档。",
        "type": "bool",
    },
    "world_pack_name": {
        "description": "整合包名/别名（可选覆盖）",
        "hint": "留空则自动使用 PC 脚本上报的版本/整合包目录名。",
        "type": "string",
    },
    "world_name": {
        "description": "当前存档/服务器名（可选覆盖）",
        "hint": "留空则自动使用 PC 脚本从 latest.log 识别的存档或服务器名。",
        "type": "string",
    },
}


class _AdapterClientHandle:
    """稳定的客户端句柄，供陪伴插件的 platform_client_matches / event_native_client 校验。"""

    def __init__(self, adapter_id: str):
        self.adapter_id = adapter_id


@register_platform_adapter(
    PLATFORM_ADAPTER_NAME,
    "Minecraft (Numen) 原生平台适配器：将 Minecraft 对话直接作为独立消息平台接入 AstrBot",
    default_config_tmpl=dict(ADAPTER_DEFAULTS),
    adapter_display_name="Minecraft (Numen)",
    logo_path="logo.png",
    support_streaming_message=False,
    config_metadata=_ADAPTER_CONFIG_METADATA,
)
class MinecraftNumenAdapter(McpMixin, ChatListenerMixin, InjectMixin, Platform):
    """AstrBot 原生平台适配器模式的 Minecraft (Numen) 接入实现。"""

    def __init__(
        self,
        platform_config: dict,
        platform_settings: dict,
        event_queue: asyncio.Queue,
    ) -> None:
        super().__init__(platform_config, event_queue)
        self.config = platform_config if isinstance(platform_config, dict) else {}
        self.settings = platform_settings if isinstance(platform_settings, dict) else {}
        self._terminated = False
        self._notes: deque[dict] = deque(maxlen=30)
        self._task: asyncio.Task | None = None
        self._flush_task: asyncio.Task | None = None
        self._web_task: asyncio.Task | None = None
        self._wake_task: asyncio.Task | None = None
        self._web_runner = None
        self._http: aiohttp.ClientSession | None = None
        self._mcp_lock = asyncio.Lock()
        self._session_id = ""
        self._rid = 0
        self._url = ""
        self._headers: dict = {}
        self._connected = False
        self._public_buffer: deque[str] = deque(maxlen=max(1, self._int("max_buffer")))
        self._buffer_since = 0.0
        self._numen_tools: list[str] = []
        self._tools_registered = False
        self._dedup = InjectDeduplicator(maxlen=20, window_seconds=8.0)
        self._client_handle = _AdapterClientHandle(self._adapter_id())
        self._meta = self._build_metadata()
        logger.info(
            "[mc_numen_bridge:adapter] 原生平台适配器已初始化 id=%s version=%s",
            self._adapter_id(),
            PLUGIN_VERSION,
        )

    @property
    def context(self):
        return _SHARED_CONTEXT

    def _adapter_id(self) -> str:
        return str(self.config.get("id") or PLATFORM_ADAPTER_NAME).strip() or PLATFORM_ADAPTER_NAME

    def _build_metadata(self) -> PlatformMetadata:
        kwargs: dict[str, Any] = {
            "name": PLATFORM_ADAPTER_NAME,
            "description": "Minecraft (Numen) 原生平台适配器",
            "id": self._adapter_id(),
        }
        try:
            sig = inspect.signature(PlatformMetadata)
            if "adapter_display_name" in sig.parameters:
                kwargs["adapter_display_name"] = "Minecraft (Numen)"
            if "support_streaming_message" in sig.parameters:
                kwargs["support_streaming_message"] = False
            if "support_proactive_message" in sig.parameters:
                kwargs["support_proactive_message"] = True
        except Exception:
            pass
        return PlatformMetadata(**kwargs)

    def meta(self) -> PlatformMetadata:
        return self._meta

    def get_client(self) -> object:
        return self._client_handle

    # ---- 配置读取（统一回退 ADAPTER_DEFAULTS） ----
    def _raw(self, key: str):
        if key == "mc_group_enabled":
            return self._str("session_mode").lower() == "group"
        value = self.config.get(key) if isinstance(self.config, dict) else None
        if value in (None, ""):
            return ADAPTER_DEFAULTS.get(key, "")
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
            return int(ADAPTER_DEFAULTS.get(key, 0) or 0)

    def _bool(self, key: str) -> bool:
        value = self._raw(key)
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on", "开", "启用")
        return bool(value)

    def _mc_group_id(self) -> str:
        return sanitize_native_user_id(self._str("mc_group_id") or "mc_world", fallback="mc_world")[:32]

    def _owner_native_id(self) -> str:
        return sanitize_native_user_id(self._str("owner_mc_name"), fallback="mc_owner")

    def _bot_native_id(self) -> str:
        raw = self._str("self_mc_name") or self._str("companion_name") or self._adapter_id()
        return sanitize_native_user_id(raw, fallback="mc_bot")

    # ---- 事件构造与提交（原生 minecraft_numen 事件，不含冒号 ID） ----
    def _inject(
        self,
        text: str,
        *,
        sender_id: str = "",
        sender_name: str = "",
        group: bool | None = None,
        wakeup: bool = False,
        dedup_text: str = "",
        note_kind: str = "",
        note_text: str = "",
    ):
        if not text:
            return
        use_group = (self._str("session_mode").lower() == "group") if group is None else bool(group)
        uid = sanitize_native_user_id(sender_id or self._owner_native_id(), fallback="mc_player")
        raw_for_dedup = dedup_text if dedup_text else text
        if not wakeup and self._dedup.is_duplicate(uid, raw_for_dedup):
            self._note("dup", f"重复注入已拦下：{raw_for_dedup[:60]}")
            logger.info("[mc_numen_bridge:adapter] 重复注入已拦下 who=%s len=%d", uid, len(raw_for_dedup))
            return

        send_text = self._decorate_world_text(text, wakeup=wakeup)
        msg = AstrBotMessage()
        msg.self_id = self._bot_native_id()
        msg.message_id = self._dedup.next_message_id()
        msg.sender = MessageMember(user_id=uid, nickname=str(sender_name or uid))
        msg.message = [Plain(send_text)]
        msg.message_str = send_text
        msg.timestamp = int(time.time())
        if use_group:
            gid = self._mc_group_id()
            msg.type = MessageType.GROUP_MESSAGE
            msg.group_id = gid
            msg.session_id = gid
            msg.group = Group(group_id=gid, group_name="Minecraft")
            msg.raw_message = {
                "platform": PLATFORM_ADAPTER_NAME,
                "message_type": "group",
                "group_id": gid,
                "sender": uid,
            }
        else:
            msg.type = MessageType.FRIEND_MESSAGE
            msg.session_id = uid
            msg.raw_message = {
                "platform": PLATFORM_ADAPTER_NAME,
                "message_type": "private",
                "sender": uid,
            }

        event = MinecraftNumenEvent(
            message_str=send_text,
            message_obj=msg,
            platform_meta=self.meta(),
            session_id=msg.session_id,
            adapter=self,
            client=self.get_client(),
        )
        event.set_extra("mc_bridge", True)
        event.set_extra("mc_bridge_native_adapter", True)
        if wakeup:
            event.set_extra("mc_bridge_wakeup", True)
            event.set_extra("mc_bridge_wake_text", " ".join(send_text.split()))
        if use_group:
            event.is_wake = True
            event.is_at_or_wake_command = True
        self.commit_event(event)
        kind = note_kind or ("wake" if wakeup else ("group" if use_group else "inject"))
        summary = note_text if note_text else ("定时唤醒" if wakeup else text[:80])
        self._note(kind, summary)
        logger.info(
            "[mc_numen_bridge:adapter] %s message_id=%s who=%s len=%d way=%s",
            "定时唤醒进来了" if wakeup else "游戏里的话进来了",
            msg.message_id,
            uid,
            len(send_text),
            "group" if use_group else "private",
        )

    # ---- 公屏监听入口（复用解析与鉴权，输出无冒号原生 ID） ----
    async def _handle_chat(self, request):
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
        if self._str("session_mode").lower() == "group":
            if is_owner:
                uid = self._owner_native_id()
                nick = self._str("owner_mc_name") or name
            elif name:
                uid = sanitize_native_user_id(name, fallback="mc_player")
                nick = name
            else:
                uid = "mc_server"
                nick = "系统"
            self._inject(text, sender_id=uid, sender_name=nick, group=True,
                         note_kind="group", note_text=shown)
            return web.json_response({"ok": True, "injected": True})

        if not is_owner:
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
        self._inject(
            prefix + text,
            sender_id=self._owner_native_id(),
            sender_name=self._str("owner_mc_name") or name,
            group=False,
            dedup_text=text,
            note_kind="query",
            note_text=text,
        )
        return web.json_response({"ok": True, "injected": True})

    async def _flush_loop(self):
        while not self._terminated:
            try:
                await asyncio.sleep(5)
                if self._str("session_mode").lower() == "group":
                    continue
                wait = max(0, self._int("public_flush_seconds"))
                if wait <= 0 or not self._public_buffer:
                    continue
                if time.time() - self._buffer_since < wait:
                    continue
                lines = "\n".join(self._public_buffer)
                count = len(self._public_buffer)
                self._public_buffer.clear()
                self._buffer_since = 0.0
                self._inject(
                    "【公屏·旁观】\n" + lines + "\n（以上是公屏看到的，不是直接对你说的。）",
                    sender_id=self._owner_native_id(),
                    sender_name="公屏",
                    group=False,
                    note_kind="flush",
                    note_text=f"公屏旁观 {count} 行已递",
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("[mc_numen_bridge:adapter] 公屏旁观投递失败 error_type=%s",
                               type(exc).__name__)

    async def _wake_loop(self):
        while not self._terminated:
            interval = self._int("wake_interval_seconds")
            if interval <= 0:
                return
            await asyncio.sleep(interval)
            if self._terminated or self._int("wake_interval_seconds") <= 0:
                continue
            try:
                use_group = self._str("session_mode").lower() == "group"
                if use_group:
                    wake_uid = "mc_server"
                    wake_name = "系统"
                else:
                    wake_uid = self._owner_native_id()
                    wake_name = self._str("owner_mc_name") or "系统"
                self._inject(
                    self._str("wake_prompt") or self._WAKE_TEXT,
                    sender_id=wake_uid,
                    sender_name=wake_name,
                    group=use_group,
                    wakeup=True,
                    note_kind="wake",
                    note_text="定时唤醒",
                )
            except Exception as exc:
                logger.warning("[mc_numen_bridge:adapter] 定时唤醒失败 error_type=%s error=%s",
                               type(exc).__name__, str(exc)[:160])

    async def send_by_session(self, session, message_chain: MessageChain):
        """支持主动消息（例如陪伴插件定时问候或日程提醒）直接发回游戏。"""
        text = extract_chain_text(message_chain)
        if text:
            try:
                await self._send_text_to_game(text, note_prefix="[主动] ")
            except Exception as exc:
                logger.warning(
                    "[mc_numen_bridge:adapter] send_by_session 发回游戏失败 error_type=%s error=%s",
                    type(exc).__name__,
                    str(exc)[:160],
                )
        await super().send_by_session(session, message_chain)

    async def _notify_activation(self):
        for cb in list(_ACTIVATION_LISTENERS):
            try:
                res = cb(self)
                if inspect.isawaitable(res):
                    await res
            except Exception as exc:
                logger.warning("[mc_numen_bridge:adapter] 通知桥接协同回调失败 error=%s",
                               type(exc).__name__)

    async def run(self):
        """AstrBot 平台主循环：启动 MCP 轮询、可选公屏监听与定时唤醒并保活运行。"""
        self._terminated = False
        aid = self._adapter_id()
        prev = _ACTIVE_ADAPTERS.get(aid)
        if prev is not None and prev is not self:
            logger.warning(
                "[mc_numen_bridge:adapter] 检测到同 ID 旧实例 %s 仍在运行，先清理旧实例再启动",
                aid,
            )
            try:
                await prev.terminate()
            except Exception:
                pass
        _ACTIVE_ADAPTERS[aid] = self
        await self._notify_activation()
        await self._load_server_config_async()

        tasks: list[asyncio.Task] = []
        self._task = asyncio.create_task(self._poll_loop())
        tasks.append(self._task)
        if self._bool("chat_listen_enabled"):
            self._web_task = asyncio.create_task(self._start_web())
            self._flush_task = asyncio.create_task(self._flush_loop())
            tasks.extend([self._web_task, self._flush_task])
        if self._int("wake_interval_seconds") > 0:
            self._wake_task = asyncio.create_task(self._wake_loop())
            tasks.append(self._wake_task)

        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            raise
        finally:
            await self.terminate()

    async def terminate(self):
        if self._terminated and self._adapter_id() not in _ACTIVE_ADAPTERS:
            return
        self._terminated = True
        if _ACTIVE_ADAPTERS.get(self._adapter_id()) is self:
            _ACTIVE_ADAPTERS.pop(self._adapter_id(), None)
        for task in (self._task, self._web_task, self._flush_task, self._wake_task):
            if task and not task.done():
                task.cancel()
        for task in (self._task, self._web_task, self._flush_task, self._wake_task):
            if task and not task.done():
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
        if self._http and not self._http.closed:
            try:
                await self._http.close()
            except Exception:
                pass
        self._task = self._web_task = self._flush_task = self._wake_task = None
        self._unregister_numen_tools()
