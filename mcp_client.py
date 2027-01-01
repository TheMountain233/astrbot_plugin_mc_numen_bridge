"""MC 桥（Numen）——Numen MCP 连接、长轮询与工具注册

本模块由 main.py 拆分而来（0.6.0）：McpMixin
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from pathlib import Path

import aiohttp

from astrbot.api import logger
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

from .constants import (
    PLUGIN_NAME, PLUGIN_VERSION, _NUMEN_TOOL_SKIP,
    _QUERY_TAG_RE, _FROM_ATTR_RE, _SPEAKER_PAREN_RE,
)


class McpToolError(RuntimeError):
    """MCP tools/call 返回 isError=True 时抛出的工具级错误。"""


class McpMixin:

    @staticmethod
    def _read_mcp_server_entry(mcp_config: Path, server_name: str) -> tuple[str, dict]:
        cfg = json.loads(mcp_config.read_text(encoding="utf-8"))
        srv = (cfg.get("mcpServers") or {}).get(server_name) or {}
        url = str(srv.get("url") or "").strip()
        headers = dict(srv.get("headers") or {})
        return url, headers

    def _load_server_config(self):
        """优先用插件配置里的 mcp_url / mcp_auth_token，否则同步读 data/mcp_server.json。"""
        url = self._str("mcp_url")
        token = self._str("mcp_auth_token")
        headers: dict = {}
        if not url:
            mcp_config = Path(get_astrbot_data_path()) / "mcp_server.json"
            try:
                url, headers = self._read_mcp_server_entry(mcp_config, self._str("mcp_server_name"))
            except Exception as exc:
                logger.warning("[mc_numen_bridge] 读 mcp_server.json 失败 error=%s", exc)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._url = url
        self._headers = headers

    async def _load_server_config_async(self):
        """异步加载 MCP 配置，避免同步读取 mcp_server.json 阻塞事件循环。"""
        url = self._str("mcp_url")
        token = self._str("mcp_auth_token")
        headers: dict = {}
        if not url:
            mcp_config = Path(get_astrbot_data_path()) / "mcp_server.json"
            server_name = self._str("mcp_server_name")
            try:
                url, headers = await asyncio.to_thread(
                    self._read_mcp_server_entry, mcp_config, server_name
                )
            except Exception as exc:
                logger.warning("[mc_numen_bridge] 读 mcp_server.json 失败 error=%s", exc)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._url = url
        self._headers = headers

    def _base_headers(self) -> dict:
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        headers.update(self._headers)
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    @staticmethod
    def _select_rpc_candidate(candidates: list[dict], expected_id: int | None = None) -> dict | None:
        if not candidates:
            return None
        if expected_id is not None:
            for obj in reversed(candidates):
                if obj.get("id") == expected_id:
                    return obj
            for obj in reversed(candidates):
                if "result" in obj or "error" in obj:
                    return obj
            return None
        for obj in reversed(candidates):
            if "result" in obj or "error" in obj:
                return obj
        return candidates[-1]

    @classmethod
    def _parse_body(cls, text: str, expected_id: int | None = None) -> dict | None:
        raw = (text or "").strip()
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
            if isinstance(parsed, list):
                dicts = [item for item in parsed if isinstance(item, dict)]
                return cls._select_rpc_candidate(dicts, expected_id=expected_id)
        except Exception:
            pass

        # SSE 解析：按空行切分事件块、合并块内多行 data:
        normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
        candidates: list[dict] = []
        data_lines: list[str] = []

        def _flush_block():
            if not data_lines:
                return
            chunk = "\n".join(data_lines).strip()
            data_lines.clear()
            if not chunk:
                return
            try:
                obj = json.loads(chunk)
            except Exception:
                return
            if isinstance(obj, dict):
                candidates.append(obj)
            elif isinstance(obj, list):
                candidates.extend(item for item in obj if isinstance(item, dict))

        for line in normalized.split("\n"):
            if line == "":
                _flush_block()
                continue
            if line.startswith("data:"):
                val = line[5:]
                if val.startswith(" "):
                    val = val[1:]
                data_lines.append(val)
        _flush_block()

        return cls._select_rpc_candidate(candidates, expected_id=expected_id)

    async def _rpc(self, method: str, params: dict | None = None, *,
                   notify: bool = False, timeout: float = 30):
        if not self._url:
            return None
        if self._http is None or self._http.closed:
            self._http = aiohttp.ClientSession()
        body: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        req_id: int | None = None
        if not notify:
            self._rid += 1
            req_id = self._rid
            body["id"] = req_id
        async with self._http.post(
            self._url, json=body, headers=self._base_headers(),
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            sid = resp.headers.get("Mcp-Session-Id")
            if sid:
                self._session_id = sid
            status = resp.status
            text = await resp.text()
        if status >= 400:
            summary = " ".join((text or "").split())[:200]
            raise RuntimeError(f"HTTP {status}: {summary}" if summary else f"HTTP {status}")
        if notify:
            return None
        payload = self._parse_body(text, expected_id=req_id)
        if payload is None:
            return None
        if payload.get("error"):
            raise RuntimeError(str(payload["error"])[:200])
        return payload.get("result")

    def _get_mcp_lock(self) -> asyncio.Lock:
        lock = getattr(self, "_mcp_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._mcp_lock = lock
        return lock

    async def _ensure_connected(self, *, force: bool = False):
        async with self._get_mcp_lock():
            if self._connected and not force:
                return
            self._connected = False
            self._session_id = ""
            await self._load_server_config_async()
            if not self._url:
                raise RuntimeError("未配置 MCP 地址")
            init_res = await self._rpc("initialize", {
                "protocolVersion": "2025-03-26", "capabilities": {},
                "clientInfo": {"name": "astrbot-mc-bridge", "version": PLUGIN_VERSION},
            })
            if init_res is None:
                raise RuntimeError("MCP initialize 返回为空或无法解析")
            await self._rpc("notifications/initialized", None, notify=True)
            self._connected = True
            self._note("mcp", f"已连上 {self._url}")
            logger.info("[mc_numen_bridge] 已连上 Numen MCP url=%s", self._url)

    async def _connect(self):
        await self._ensure_connected(force=True)

    async def _call_numen_tool(self, name: str, arguments: dict, *, timeout: float = 90) -> str:
        """调用 Numen 的一个工具，把 text 拼起来；图片落到临时目录回路径。"""
        try:
            if not self._connected:
                await self._ensure_connected()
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
                    path = await asyncio.to_thread(
                        self._save_image_sync, self._image_dir(), name, ext, data
                    )
                    parts.append(f"[图像已存至 {path}]")
                except Exception as exc:
                    parts.append(f"[图像解码失败 {type(exc).__name__}]")
            elif kind == "resource":
                res = item.get("resource") or {}
                parts.append(str(res.get("text") or res.get("uri") or ""))
        body = "\n".join(p for p in parts if p) or "（无返回内容）"
        if result.get("isError"):
            logger.warning("[mc_numen_bridge] Numen 工具 %s 返回错误：%s", name, body[:160])
            return f"[numen] 工具 {name} 返回错误：{body}"
        return body

    def _unregister_numen_tools(self) -> None:
        """卸载已注册的 numen_* 工具并重置注册标记。"""
        if self._numen_tools:
            try:
                mgr = getattr(getattr(self.context, "provider_manager", None), "llm_tools", None)
                if mgr is not None and hasattr(mgr, "remove_func"):
                    for name in list(self._numen_tools):
                        try:
                            mgr.remove_func(name)
                        except Exception:
                            pass
            except Exception:
                pass
        self._numen_tools = []
        self._tools_registered = False

    async def _register_numen_tools(self, *, force: bool = False):
        """把 Numen 的 MCP 工具注册成 AstrBot 的 LLM 工具（跳过长轮询和 say）。"""
        async with self._get_mcp_lock():
            if self._tools_registered and not force:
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
            self._unregister_numen_tools()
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

    async def _tool(self, name: str, arguments: dict, *, timeout: float = 30) -> str:
        if not self._connected:
            await self._ensure_connected()
        result = await self._rpc("tools/call", {"name": name, "arguments": arguments},
                                 timeout=timeout)
        if not isinstance(result, dict):
            return ""
        parts = []
        for item in result.get("content") or []:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
        body = "\n".join(parts)
        if result.get("isError"):
            raise McpToolError(f"MCP 工具 {name} 返回错误：{body[:200] or 'unknown error'}")
        return body

    @staticmethod
    def _image_dir() -> Path:
        """解码出的图片放插件自己的数据目录，不堆在 data/temp。"""
        return Path(get_astrbot_data_path()) / "plugin_data" / PLUGIN_NAME / "images"

    @classmethod
    def _save_image_sync(cls, out_dir: Path, name: str, ext: str, data: str) -> Path:
        raw = base64.b64decode(data)
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"numen_{name}_{int(time.time() * 1000)}.{ext}"
        path.write_bytes(raw)
        cls._prune_images(out_dir)
        return path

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
            if speaker == owner:
                mine.append(body)
            else:
                others.append(body)
        return mine, others

    async def _poll_loop(self):
        while not getattr(self, "_terminated", False):
            try:
                if not self._connected:
                    await self._ensure_connected()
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
