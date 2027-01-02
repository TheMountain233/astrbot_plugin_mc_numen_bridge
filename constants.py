"""MC 桥（Numen）插件常量：默认配置、提示词、正则与面板字段表。"""
from __future__ import annotations

import re


PLUGIN_NAME = "astrbot_plugin_mc_numen_bridge"

PLATFORM_ADAPTER_NAME = "minecraft_numen"

PLUGIN_VERSION = "1.0.2"

_NUMEN_TOOL_SKIP = ("get_events", "say")

DEFAULTS = {
    "run_mode": "auto",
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
    "chat_listen_token": "",
    "ignore_voice_subtitle_echo": True,
    "owner_mc_name": "",
    "self_mc_name": "",
    "max_buffer": 40,
    "public_flush_seconds": 30,
    "say_mode": "command",
    "friend_bridge_enabled": False,
    "friend_bindings": "",
    # MC 单独一个群会话：公屏 / Numen 的话都进这个群，不再混进 QQ 私聊
    "mc_group_enabled": False,
    "mc_group_id": "mc",
    # 定时唤醒：>0 时每隔这么多秒往会话里塞一条唤醒（不触发回复），0 = 关
    "wake_interval_seconds": 0,
    "wake_prompt": "",
    "wake_swallow_reply": False,
    "mc_scene_prompt": "",
    # 整合包 / 存档世界标识：自动或手动区分不同整合包与存档，防记忆串台
    "world_tag_enabled": True,
    "world_pack_name": "",
    "world_name": "",
}

ADAPTER_DEFAULTS = {
    "id": PLATFORM_ADAPTER_NAME,
    "type": PLATFORM_ADAPTER_NAME,
    "enable": False,
    "mcp_server_name": "numen",
    "mcp_url": "",
    "mcp_auth_token": "",
    "companion_name": "",
    "owner_mc_name": "",
    "self_mc_name": "",
    "say_mode": "command",
    "session_mode": "private",
    "mc_group_id": "mc_world",
    "poll_wait_seconds": 20,
    "backoff_seconds": 5,
    "chat_listen_enabled": True,
    "chat_listen_host": "127.0.0.1",
    "chat_listen_port": 8766,
    "chat_listen_token": "",
    "ignore_voice_subtitle_echo": True,
    "max_buffer": 40,
    "public_flush_seconds": 30,
    "wake_interval_seconds": 0,
    "wake_prompt": "",
    "wake_swallow_reply": False,
    "mc_scene_prompt": "",
    "world_tag_enabled": True,
    "world_pack_name": "",
    "world_name": "",
}

_MC_SCENE_HINT = (
    "【Minecraft 现场】你现在就在 Minecraft 的这个世界里，眼前这个会话窗口就是游戏内的现场，"
    "不是普通的 QQ 群。你收到的每条消息都来自 MC 桥接：带玩家名的（如 Steve）就是"
    "游戏里这个玩家在公屏/私聊对你说话；带 mc:server 或 mc_server 或写着系统行的，是游戏/桥接插件转进来的"
    "系统提示（比如定时唤醒）。这里的上下文就是游戏里的对话，不用再去怀疑自己是不是在群里。"
    "要做事就用 numen_* 工具真的去做：numen_look 看周围，numen_lua 移动、挖、放、动手；"
    "工具的结果会回到这个窗口里，跟说话一样能看见。该调就调，别只用聊天描述自己做不到的事。"
)

_QUERY_TAG_RE = re.compile(r"<query([^>]*)>(.*?)</query>", re.S)

_FROM_ATTR_RE = re.compile(r'from\s*=\s*"([^"]*)"')

_SPEAKER_PAREN_RE = re.compile(r"\(([^()]*)\)\s*$")

_CHAT_LINE_RE = re.compile(r"^<([^>]{1,32})>\s*(.*)$")

_SAY_LINE_RE = re.compile(r"^\[([^\]]{1,32})\]\s*(.+)$")

_VOICE_SUBTITLE_RE = re.compile(r"^\s*(?:\[语音\]|【语音】|\[voice\])\s*<([^>]{1,32})>\s*(.*)$", re.I)

_INT_FIELDS = {
    "poll_wait_seconds": (1, 50),
    "backoff_seconds": (1, 60),
    "chat_listen_port": (1024, 65535),
    "max_buffer": (1, 200),
    "public_flush_seconds": (0, 3600),
    "wake_interval_seconds": (0, 86400),
}

_STR_FIELDS = {
    "run_mode": 16,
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
    "world_pack_name": 48,
    "world_name": 48,
}

_BOOL_FIELDS = (
    "chat_listen_enabled",
    "ignore_voice_subtitle_echo",
    "friend_bridge_enabled",
    "mc_group_enabled",
    "wake_swallow_reply",
    "world_tag_enabled",
)

_BARE_NAME_RE = re.compile(r"^([^:：\s]{1,32})[:：]\s*(.+)$")

_ARROW_ECHO_RE = re.compile(r"^\s*(?:你|\S{1,24})\s*→\s*([^:：\s]{1,32})\s*[:：]\s*(.*)$", re.S)

