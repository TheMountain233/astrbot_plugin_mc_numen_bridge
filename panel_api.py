"""MC 桥（Numen）——WebUI 桥接面板的状态/配置 API

本模块由 main.py 拆分而来（0.6.0）：PanelApiMixin
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from astrbot.api import logger
from astrbot.api.web import json_response, request

from .constants import (
    PLUGIN_VERSION, _INT_FIELDS, _STR_FIELDS, _BOOL_FIELDS,
)


def _ps_escape_dquote(val: str) -> str:
    """转义 PowerShell 双引号字符串内的特殊字符。"""
    return (str(val or "")
            .replace("`", "``")
            .replace('"', '`"')
            .replace("$", "`$")
            .replace("\r", "")
            .replace("\n", ""))


class PanelApiMixin:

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
            "chat_listen_token_set": bool(self._str("chat_listen_token")),
            "chat_listen_insecure": self._is_chat_listen_insecure(),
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
        cfg["chat_listen_token"] = ""
        cfg["chat_listen_token_set"] = bool(self._str("chat_listen_token"))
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
        for secret_key in ("mcp_auth_token", "chat_listen_token"):
            token = payload.get(secret_key)
            if isinstance(token, str) and token.strip():
                token = token.strip()
                if token == "__CLEAR__":
                    changes[secret_key] = ""
                else:
                    changes[secret_key] = token[:500]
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
            notes.append("owner_mc_name 为空，MCP <query> 与假私聊主人识别将不生效")

        before = {k: self._raw(k) for k in ("chat_listen_enabled", "chat_listen_host",
                                            "chat_listen_port", "chat_listen_token",
                                            "max_buffer",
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

        if "max_buffer" in changes and before.get("max_buffer") != self._raw("max_buffer"):
            self._resize_public_buffer()
            notes.append(f"公屏缓冲上限已调整为 {self._public_buffer.maxlen} 行")

        listen_changed = any(before.get(k) != self._raw(k) for k in
                             ("chat_listen_enabled", "chat_listen_host", "chat_listen_port"))
        token_changed = before.get("chat_listen_token") != self._raw("chat_listen_token")
        mcp_changed = any(before.get(k) != self._raw(k) for k in
                          ("mcp_url", "mcp_auth_token", "mcp_server_name"))
        if listen_changed:
            await self._restart_web_listener()
            notes.append("公屏监听已按新设置重启")
        elif token_changed:
            notes.append("公屏监听鉴权令牌已更新")
        if self._is_chat_listen_insecure():
            host = self._str("chat_listen_host")
            port = self._int("chat_listen_port")
            if not listen_changed:
                logger.warning(
                    "[mc_numen_bridge] 安全警告：公屏监听绑定在 %s:%d 且未设置 chat_listen_token，"
                    "非本机来源均可伪造公屏消息！建议设置 chat_listen_token 或改回 127.0.0.1",
                    host, port,
                )
            notes.append(f"安全警告：公屏监听绑定在 {host}:{port} 且未设鉴权令牌，请尽快设置 chat_listen_token 或改回 127.0.0.1")
        if mcp_changed:
            await self._restart_poll_loop()
            notes.append("MCP 设置已更新，已重启轮询并重新拉取工具")

        if "wake_interval_seconds" in changes:
            await self._restart_wake_loop()
            notes.append("定时唤醒已按新设置重启" if self._int("wake_interval_seconds") > 0
                         else "定时唤醒已关闭")
        if saved:
            self._note("config", "面板保存：" + ", ".join(sorted(changes)))
        return json_response({"ok": True, "saved": saved, "changed": sorted(changes),
                              "notes": notes, "config": self._config_payload(),
                              "status": self._status_payload()})

    async def api_test_mcp(self):
        """面板自助测试：主动执行 MCP initialize 握手并拉取 tools/list。"""
        try:
            await self._ensure_connected(force=True)
            res = await self._rpc("tools/list", {}, timeout=15)
            tools = [str(t.get("name") or "") for t in ((res or {}).get("tools") or [])
                     if isinstance(t, dict) and t.get("name")]
            return json_response({
                "ok": True,
                "url": self._url,
                "connected": bool(self._connected),
                "tool_count": len(tools),
                "tools": tools[:25],
                "status": self._status_payload(),
            })
        except Exception as exc:
            self._connected = False
            return json_response({
                "ok": False,
                "url": self._url,
                "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                "status": self._status_payload(),
            })

    async def api_test_say(self):
        """面板自助测试：按当前 say_mode 向游戏发送一条测试消息。"""
        try:
            payload = await request.json(default={})
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        companion = self._str("companion_name")
        if not companion:
            return json_response({"ok": False, "error": "请先配置并保存 companion_name（同伴名）"})
        raw_text = str(payload.get("text") or "").strip() or "MC星灵桥测试消息"
        chunks = self._split_mc_chunks(raw_text, max_len=self._MC_SAY_MAX_LEN)
        if not chunks:
            return json_response({"ok": False, "error": "测试消息清洗后为空"})
        use_command = self._str("say_mode").lower() != "tool"
        used_modes: list[str] = []
        try:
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
            self._note("say", f"[测试] {chunks[0][:70]}")
            return json_response({
                "ok": True,
                "mode": ", ".join(dict.fromkeys(used_modes)),
                "chunks": len(chunks),
                "text": " ".join(chunks),
                "status": self._status_payload(),
            })
        except Exception as exc:
            return json_response({
                "ok": False,
                "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                "status": self._status_payload(),
            })

    @staticmethod
    def _read_script_template(path: Path) -> str:
        return path.read_text(encoding="utf-8-sig")

    async def api_script_download(self):
        """生成已预填当前监听地址、端口与令牌的 pc/mc-chat.ps1 脚本内容。"""
        try:
            payload = await request.json(default={})
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        host = str(payload.get("host") or "").strip()
        if not host:
            cfg_host = self._str("chat_listen_host") or "127.0.0.1"
            host = "127.0.0.1" if cfg_host in ("0.0.0.0", "::", "") else cfg_host
        # 去掉可能自带的协议头和路径，保留纯主机/IP
        host = re.sub(r"^https?://", "", host, flags=re.I).split("/", 1)[0].strip()
        if not host or any(c in host for c in ('"', "'", "`", "$", "\r", "\n", " ")):
            return json_response({"ok": False, "error": "主机地址格式不正确"}, status_code=400)
        port = self._int("chat_listen_port")
        # 若 host 已经含端口（非 IPv6），不重复拼端口
        if ":" in host and not host.startswith("["):
            url = f"http://{host}/mc/chat"
        else:
            url = f"http://{host}:{port}/mc/chat"
        token = self._str("chat_listen_token")
        tpl_path = Path(__file__).resolve().parent / "pc" / "mc-chat.ps1"
        try:
            script = await asyncio.to_thread(self._read_script_template, tpl_path)
        except Exception as exc:
            return json_response({"ok": False, "error": f"读取脚本模板失败：{type(exc).__name__}"},
                                 status_code=500)
        safe_url = _ps_escape_dquote(url)
        safe_token = _ps_escape_dquote(token)
        script = re.sub(
            r'(?m)^\$Url\s*=\s*"[^"]*"',
            lambda _: f'$Url = "{safe_url}"',
            script,
            count=1,
        )
        script = re.sub(
            r'(?m)^\$Token\s*=\s*"[^"]*"',
            lambda _: f'$Token = "{safe_token}"',
            script,
            count=1,
        )
        return json_response({
            "ok": True,
            "filename": "mc-chat.ps1",
            "url": url,
            "has_token": bool(token),
            "content": script,
        })
