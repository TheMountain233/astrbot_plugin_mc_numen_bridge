"""MC 星灵桥核心修复项单元测试（不依赖 AstrBot / aiohttp 外部包）。"""
from __future__ import annotations

import asyncio
import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch


REPO_ROOT = Path(__file__).resolve().parent.parent
PKG_NAME = "astrbot_plugin_mc_numen_bridge"


def _install_stubs():
    """在测试进程中注入轻量 astrbot / aiohttp 桩模块，便于直接导入插件代码。"""
    # ---- aiohttp stub ----
    if "aiohttp" not in sys.modules:
        aiohttp_mod = types.ModuleType("aiohttp")

        class _ClientTimeout:
            def __init__(self, total=None):
                self.total = total

        class _ClientSession:
            def __init__(self):
                self.closed = False

            async def close(self):
                self.closed = True

        aiohttp_mod.ClientTimeout = _ClientTimeout
        aiohttp_mod.ClientSession = _ClientSession

        web_mod = types.ModuleType("aiohttp.web")

        class _Response:
            def __init__(self, data, status=200):
                self.data = data
                self.status = status

        def _web_json_response(data, status=200):
            return _Response(data, status=status)

        class _Router:
            def __init__(self):
                self.routes = []

            def add_post(self, path, handler):
                self.routes.append(("POST", path, handler))

        class _Application:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                self.router = _Router()

        class _AppRunner:
            def __init__(self, app):
                self.app = app
                self.cleaned = False

            async def setup(self):
                pass

            async def cleanup(self):
                self.cleaned = True

        class _TCPSite:
            def __init__(self, runner, host, port):
                self.runner = runner
                self.host = host
                self.port = port

            async def start(self):
                pass

        web_mod.json_response = _web_json_response
        web_mod.Application = _Application
        web_mod.AppRunner = _AppRunner
        web_mod.TCPSite = _TCPSite
        aiohttp_mod.web = web_mod

        sys.modules["aiohttp"] = aiohttp_mod
        sys.modules["aiohttp.web"] = web_mod

    # ---- astrbot stubs ----
    if "astrbot" not in sys.modules:
        astrbot = types.ModuleType("astrbot")
        api = types.ModuleType("astrbot.api")
        api.logger = MagicMock()

        event_mod = types.ModuleType("astrbot.api.event")

        class _AstrMessageEvent:
            pass

        class _Filter:
            class EventMessageType:
                PRIVATE_MESSAGE = "private"

            @staticmethod
            def on_llm_request():
                return lambda fn: fn

            @staticmethod
            def on_decorating_result(priority=0):
                return lambda fn: fn

            @staticmethod
            def event_message_type(t, priority=0):
                return lambda fn: fn

        event_mod.AstrMessageEvent = _AstrMessageEvent
        event_mod.filter = _Filter

        mc_mod = types.ModuleType("astrbot.api.message_components")

        class _Plain:
            def __init__(self, text=""):
                self.text = text

        mc_mod.Plain = _Plain

        plat_mod = types.ModuleType("astrbot.api.platform")

        class _AstrBotMessage:
            pass

        class _Group:
            def __init__(self, group_id="", group_name=""):
                self.group_id = group_id
                self.group_name = group_name

        class _MessageMember:
            def __init__(self, user_id="", nickname=""):
                self.user_id = user_id
                self.nickname = nickname

        class _MessageType:
            GROUP_MESSAGE = "GroupMessage"
            FRIEND_MESSAGE = "FriendMessage"

        plat_mod.AstrBotMessage = _AstrBotMessage
        plat_mod.Group = _Group
        plat_mod.MessageMember = _MessageMember
        plat_mod.MessageType = _MessageType

        star_mod = types.ModuleType("astrbot.api.star")

        class _Context:
            pass

        class _Star:
            def __init__(self, context=None):
                self.context = context

        def _register(*args, **kwargs):
            return lambda cls: cls

        star_mod.Context = _Context
        star_mod.Star = _Star
        star_mod.register = _register

        web_api_mod = types.ModuleType("astrbot.api.web")

        class _PanelResponse:
            def __init__(self, data, status_code=200):
                self.data = data
                self.status_code = status_code

        web_api_mod.json_response = lambda data, status_code=200: _PanelResponse(data, status_code=status_code)
        web_api_mod.request = MagicMock()

        core_mod = types.ModuleType("astrbot.core")
        agent_mod = types.ModuleType("astrbot.core.agent")
        tool_mod = types.ModuleType("astrbot.core.agent.tool")

        class _FunctionTool:
            def __init__(self, name="", description="", parameters=None, handler=None, execution_timeout=90):
                self.name = name
                self.description = description
                self.parameters = parameters
                self.handler = handler
                self.execution_timeout = execution_timeout

        tool_mod.FunctionTool = _FunctionTool

        utils_mod = types.ModuleType("astrbot.core.utils")
        path_mod = types.ModuleType("astrbot.core.utils.astrbot_path")
        path_mod.get_astrbot_data_path = lambda: "/tmp/astrbot_test_data"

        sys.modules["astrbot"] = astrbot
        sys.modules["astrbot.api"] = api
        sys.modules["astrbot.api.event"] = event_mod
        sys.modules["astrbot.api.message_components"] = mc_mod
        sys.modules["astrbot.api.platform"] = plat_mod
        sys.modules["astrbot.api.star"] = star_mod
        sys.modules["astrbot.api.web"] = web_api_mod
        sys.modules["astrbot.core"] = core_mod
        sys.modules["astrbot.core.agent"] = agent_mod
        sys.modules["astrbot.core.agent.tool"] = tool_mod
        sys.modules["astrbot.core.utils"] = utils_mod
        sys.modules["astrbot.core.utils.astrbot_path"] = path_mod

    # Mount repository root as package `astrbot_plugin_mc_numen_bridge`
    if PKG_NAME not in sys.modules:
        pkg = types.ModuleType(PKG_NAME)
        pkg.__path__ = [str(REPO_ROOT)]
        sys.modules[PKG_NAME] = pkg


_install_stubs()
main_mod = importlib.import_module(f"{PKG_NAME}.main")
mcp_mod = importlib.import_module(f"{PKG_NAME}.mcp_client")
panel_mod = importlib.import_module(f"{PKG_NAME}.panel_api")
McBridge = main_mod.McBridge
McpToolError = mcp_mod.McpToolError


class _FakeEvent:
    def __init__(self, msg):
        self.message_obj = msg
        self._extras = {}
        self._result = None
        self.is_wake = False
        self.is_at_or_wake_command = False

    def set_extra(self, k, v):
        self._extras[k] = v

    def get_extra(self, k, default=None):
        return self._extras.get(k, default)

    def get_result(self):
        return self._result


class _FakeResult:
    def __init__(self, text):
        self._text = text
        self.chain = [text]

    def get_plain_text(self):
        return self._text


class _FakePlatform:
    def __init__(self):
        self.events: list[_FakeEvent] = []

    def create_event(self, msg):
        return _FakeEvent(msg)

    def commit_event(self, event):
        self.events.append(event)


class _FakeContext:
    def __init__(self):
        self.platform = _FakePlatform()
        self.registered_tools: list[str] = []
        self.removed_tools: list[str] = []

        class _Mgr:
            def __init__(self, outer):
                self._outer = outer

            def remove_func(self, name):
                self._outer.removed_tools.append(name)
                if name in self._outer.registered_tools:
                    self._outer.registered_tools.remove(name)

        self.provider_manager = types.SimpleNamespace(llm_tools=_Mgr(self))

    def get_platform_inst(self, pid):
        return self.platform if pid else None

    def add_llm_tools(self, *tools):
        for t in tools:
            self.registered_tools.append(t.name)


class _FakeHttpResp:
    def __init__(self, status=200, text="", headers=None):
        self.status = status
        self._text = text
        self.headers = headers or {}

    async def text(self):
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeRequest:
    def __init__(self, payload, headers=None):
        self._payload = payload
        self.headers = headers or {}

    async def json(self, default=None):
        return self._payload


def _make_bridge(**cfg) -> tuple[McBridge, _FakeContext]:
    base = {
        "mcp_url": "http://127.0.0.1:8765/mcp",
        "companion_name": "Hikari",
        "owner_qq": "10001",
        "bot_self_id": "20002",
        "platform_id": "default",
        "owner_mc_name": "OwnerMC",
        "self_mc_name": "BotMC",
        "chat_listen_enabled": True,
        "chat_listen_host": "127.0.0.1",
        "chat_listen_port": 8766,
        "chat_listen_token": "",
        "max_buffer": 40,
    }
    base.update(cfg)
    ctx = _FakeContext()
    bridge = McBridge(ctx, config=base)
    return bridge, ctx


class TestChatListenerAuthAndWarnings(unittest.IsolatedAsyncioTestCase):
    async def test_optional_token_empty_allows_request(self):
        bridge, ctx = _make_bridge(chat_listen_token="", mc_group_enabled=False)
        req = _FakeRequest({"line": "<OwnerMC> hello"})
        resp = await bridge._handle_chat(req)
        self.assertEqual(resp.status, 200)
        self.assertTrue(resp.data["ok"])
        self.assertEqual(len(ctx.platform.events), 1)

    async def test_token_enforced_x_bridge_and_bearer(self):
        bridge, _ = _make_bridge(chat_listen_token="s3cr3t-token", mc_group_enabled=False)

        # Missing header -> 401
        resp = await bridge._handle_chat(_FakeRequest({"line": "<OwnerMC> hi"}))
        self.assertEqual(resp.status, 401)

        # Wrong header -> 401
        resp = await bridge._handle_chat(_FakeRequest({"line": "<OwnerMC> hi"}, {"X-Bridge-Token": "wrong"}))
        self.assertEqual(resp.status, 401)

        # Valid X-Bridge-Token -> 200
        resp = await bridge._handle_chat(_FakeRequest({"line": "<OwnerMC> hi1"}, {"X-Bridge-Token": "s3cr3t-token"}))
        self.assertEqual(resp.status, 200)

        # Valid Authorization: Bearer (case-insensitive) -> 200
        resp = await bridge._handle_chat(
            _FakeRequest({"line": "<OwnerMC> hi2"}, {"Authorization": "bearer s3cr3t-token"})
        )
        self.assertEqual(resp.status, 200)

    async def test_insecure_detection_and_warnings(self):
        bridge_local, _ = _make_bridge(chat_listen_host="127.0.0.1", chat_listen_token="")
        self.assertFalse(bridge_local._is_chat_listen_insecure())

        bridge_localhost, _ = _make_bridge(chat_listen_host="localhost", chat_listen_token="")
        self.assertFalse(bridge_localhost._is_chat_listen_insecure())

        bridge_any_no_tok, _ = _make_bridge(chat_listen_host="0.0.0.0", chat_listen_token="")
        self.assertTrue(bridge_any_no_tok._is_chat_listen_insecure())
        self.assertTrue(bridge_any_no_tok._status_payload()["chat_listen_insecure"])

        # _start_web logs security warning and records warn note
        with patch.object(main_mod.logger, "warning") as mock_warn:
            await bridge_any_no_tok._start_web()
            warn_calls = [str(c) for c in mock_warn.call_args_list]
            self.assertTrue(any("安全警告" in s for s in warn_calls))
            self.assertTrue(any(n["kind"] == "warn" for n in bridge_any_no_tok._notes))

        # Setting token clears insecure warning
        bridge_any_tok, _ = _make_bridge(chat_listen_host="0.0.0.0", chat_listen_token="abc")
        self.assertFalse(bridge_any_tok._is_chat_listen_insecure())
        self.assertFalse(bridge_any_tok._status_payload()["chat_listen_insecure"])
        self.assertTrue(bridge_any_tok._status_payload()["chat_listen_token_set"])


class TestMcpClientHardening(unittest.IsolatedAsyncioTestCase):
    def test_sse_multiline_and_id_priority(self):
        sse = (
            "event: message\n"
            'data: {"jsonrpc":"2.0","method":"notifications/progress","params":{"p":1}}\n'
            "\n"
            "event: message\n"
            'data: {"jsonrpc":"2.0",\n'
            'data: "id": 99,\n'
            'data: "result": {"wrong": true}}\n'
            "\n"
            "event: message\n"
            'data: {"jsonrpc":"2.0",\n'
            'data: "id": 7,\n'
            'data: "result": {"ok": "matched"}}\n'
            "\n"
        )
        parsed = McBridge._parse_body(sse, expected_id=7)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["id"], 7)
        self.assertEqual(parsed["result"], {"ok": "matched"})

        # Only notification -> returns None when expected_id is provided
        only_notif = 'data: {"jsonrpc":"2.0","method":"notifications/log","params":{}}\n\n'
        self.assertIsNone(McBridge._parse_body(only_notif, expected_id=1))

        # No matching id, falls back to result/error candidate
        no_id_match = 'data: {"jsonrpc":"2.0","method":"notifications/x"}\n\ndata: {"jsonrpc":"2.0","result":{"v":1}}\n\n'
        parsed2 = McBridge._parse_body(no_id_match, expected_id=5)
        self.assertEqual(parsed2["result"], {"v": 1})

    async def test_rpc_raises_on_http_400_plus(self):
        bridge, _ = _make_bridge()
        bridge._url = "http://127.0.0.1:8765/mcp"
        fake_session = MagicMock()
        fake_session.closed = False
        fake_session.post.return_value = _FakeHttpResp(status=401, text="Unauthorized   token\nexpired")
        bridge._http = fake_session

        with self.assertRaises(RuntimeError) as cm:
            await bridge._rpc("initialize", {})
        self.assertIn("HTTP 401", str(cm.exception))
        self.assertIn("Unauthorized token expired", str(cm.exception))

    async def test_is_error_recognized_in_tool_and_call_numen_tool(self):
        bridge, _ = _make_bridge()
        bridge._connected = True
        bridge._rpc = AsyncMock(return_value={
            "content": [{"type": "text", "text": "syntax error near end"}],
            "isError": True,
        })

        with self.assertRaises(McpToolError) as cm:
            await bridge._tool("Lua", {"code": "bad"})
        self.assertIn("syntax error near end", str(cm.exception))

        out = await bridge._call_numen_tool("Lua", {"code": "bad"})
        self.assertIn("返回错误", out)
        self.assertIn("syntax error near end", out)
        # Tool-level isError should NOT mark transport disconnected
        self.assertTrue(bridge._connected)

    async def test_mcp_lock_serializes_concurrent_connect(self):
        bridge, _ = _make_bridge()
        calls = 0

        async def slow_rpc(method, params=None, *, notify=False, timeout=30):
            nonlocal calls
            if method == "initialize":
                calls += 1
                await asyncio.sleep(0.05)
                return {"serverInfo": {"name": "numen"}}
            return None

        bridge._rpc = slow_rpc
        await asyncio.gather(bridge._ensure_connected(), bridge._ensure_connected(), bridge._ensure_connected())
        self.assertEqual(calls, 1)
        self.assertTrue(bridge._connected)


class TestHotReloadAndLifecycle(unittest.IsolatedAsyncioTestCase):
    async def test_restart_web_listener_manages_flush_task(self):
        bridge, _ = _make_bridge(chat_listen_enabled=False)

        async def dummy_loop():
            await asyncio.sleep(60)

        bridge._start_web = AsyncMock()
        bridge._flush_loop = dummy_loop

        # Turn ON
        bridge.config["chat_listen_enabled"] = True
        await bridge._restart_web_listener()
        self.assertIsNotNone(bridge._web_task)
        self.assertIsNotNone(bridge._flush_task)
        old_flush = bridge._flush_task

        # Turn OFF -> both cancelled and cleared
        bridge.config["chat_listen_enabled"] = False
        await bridge._restart_web_listener()
        self.assertIsNone(bridge._web_task)
        self.assertIsNone(bridge._flush_task)
        self.assertTrue(old_flush.cancelled() or old_flush.done())

    async def test_max_buffer_resize_and_mcp_restart_via_panel_save(self):
        bridge, ctx = _make_bridge(max_buffer=5)
        for i in range(5):
            bridge._public_buffer.append(f"line-{i}")

        # Pre-register old tools & running poll task
        ctx.registered_tools.extend(["numen_look", "numen_lua"])
        bridge._numen_tools = ["numen_look", "numen_lua"]
        bridge._tools_registered = True
        bridge._connected = True
        bridge._session_id = "old-sid"

        old_poll_cancelled = False

        async def old_poll():
            nonlocal old_poll_cancelled
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                old_poll_cancelled = True
                raise

        bridge._task = asyncio.create_task(old_poll())
        await asyncio.sleep(0)

        restarted_poll = asyncio.Event()

        async def new_poll():
            restarted_poll.set()
            await asyncio.sleep(60)

        bridge._poll_loop = new_poll

        panel_mod.request.json = AsyncMock(return_value={
            "max_buffer": 3,
            "mcp_url": "http://127.0.0.1:9999/mcp",
            "chat_listen_host": "0.0.0.0",
        })
        bridge._restart_web_listener = AsyncMock()

        resp = await bridge.api_config_save()
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.data["ok"])
        # max_buffer resized & kept newest 3
        self.assertEqual(bridge._public_buffer.maxlen, 3)
        self.assertEqual(list(bridge._public_buffer), ["line-2", "line-3", "line-4"])
        # old poll cancelled, tools unregistered, new poll started
        self.assertTrue(old_poll_cancelled)
        self.assertFalse(bridge._tools_registered)
        self.assertEqual(bridge._numen_tools, [])
        self.assertEqual(ctx.removed_tools, ["numen_look", "numen_lua"])
        self.assertEqual(bridge._url, "http://127.0.0.1:9999/mcp")
        await asyncio.wait_for(restarted_poll.wait(), timeout=1.0)
        # insecure warning included in notes
        self.assertTrue(any("安全警告" in n for n in resp.data["notes"]))

        # Cleanup task
        bridge._task.cancel()
        try:
            await bridge._task
        except asyncio.CancelledError:
            pass


class TestCleaningChunkingAndSayCommand(unittest.IsolatedAsyncioTestCase):
    def test_markdown_cleaning_preserves_identifiers(self):
        raw = "## 标题\n> 引用 **粗体** 和 `iron_sword` 以及 The_Mountain233\n- [点击](https://example.com)\n```lua\nprint(1)\n```\n_斜体_"
        cleaned = McBridge._clean_for_mc(raw)
        self.assertNotIn("**", cleaned)
        self.assertNotIn("```", cleaned)
        self.assertNotIn("##", cleaned)
        self.assertIn("iron_sword", cleaned)
        self.assertIn("The_Mountain233", cleaned)
        self.assertIn("点击", cleaned)
        self.assertIn("斜体", cleaned)
        self.assertNotIn("\n", cleaned)

    def test_chunk_splitting_prefers_sentence_and_comma(self):
        text = ("第一句话比较长" * 20) + "。" + ("第二句话也很长" * 20) + "，" + ("结尾内容" * 10)
        chunks = McBridge._split_mc_chunks(text, max_len=200)
        self.assertGreaterEqual(len(chunks), 2)
        for c in chunks:
            self.assertLessEqual(len(c), 200)
        self.assertTrue(chunks[0].endswith("。"))

    async def test_say_structured_ok_err_and_fallback_with_interval(self):
        bridge, ctx = _make_bridge(say_mode="command")

        # Real Numen ScriptCall + ExternalBrain receipt format (with returned: prefix & trailing <runtime_state>)
        real_numen_ok = (
            "ok · 1 call · 0 s\n"
            "returned: OK:[Bot] error is fixed\n"
            '<query from="player@uuid (OwnerMC)">顺便帮我带组火把</query>\n'
            "<runtime_state>\n"
            "health=20\n"
            "</runtime_state>"
        )
        bridge._tool = AsyncMock(return_value=real_numen_ok)
        ok = await bridge._say_chunk_via_command("error is fixed")
        self.assertTrue(ok)
        # Piggybacked owner <query> during /say was recovered and injected
        self.assertEqual(len(ctx.platform.events), 1)
        self.assertEqual(ctx.platform.events[0].message_obj.message_str, "顺便帮我带组火把")

        # Real Numen receipt when pcall catches ApiError -> returned: ERR:... + <runtime_state>
        real_numen_err = (
            "ok · 1 call · 0 s\n"
            "stderr:\n"
            "line 1 minecraft.run_command: permission — denied\n"
            "returned: ERR:the server does not let you use /say\n"
            "<runtime_state>\n"
            "</runtime_state>"
        )
        bridge._tool = AsyncMock(return_value=real_numen_err)
        self.assertFalse(await bridge._say_chunk_via_command("hello"))

        # Bare OK: / ERR: also still work
        bridge._tool = AsyncMock(return_value="OK:[Bot] bare ok")
        self.assertTrue(await bridge._say_chunk_via_command("bare ok"))

        bridge._tool = AsyncMock(return_value="ERR:permission denied")
        self.assertFalse(await bridge._say_chunk_via_command("hello"))

        # MCP isError raising McpToolError triggers failure
        bridge._tool = AsyncMock(side_effect=McpToolError("tool failed"))
        self.assertFalse(await bridge._say_chunk_via_command("hello"))

        # Unstructured receipt without OK: triggers failure
        bridge._tool = AsyncMock(return_value="some random text\n<runtime_state></runtime_state>")
        self.assertFalse(await bridge._say_chunk_via_command("hello"))

        # Multi-chunk forward sleeps 0.3s between chunks and falls back per-chunk
        calls = []

        async def fake_tool(name, args, *, timeout=30):
            calls.append((name, args))
            if name == "Lua":
                # First chunk succeeds, second chunk fails -> only second chunk falls back to say
                if "第一段" in args["code"]:
                    return "OK:done"
                return "ERR:denied"
            return "ok"

        bridge._tool = fake_tool
        ev = _FakeEvent(types.SimpleNamespace(message_id="mc-123"))
        ev.set_extra("mc_bridge", True)
        long_text = "第一段" + ("甲" * 170) + "。" + "第二段" + ("乙" * 60)
        ev._result = _FakeResult(long_text)

        sleeps = []
        with patch("asyncio.sleep", side_effect=lambda s: sleeps.append(s)):
            await bridge._forward_to_game_impl(ev)

        self.assertEqual(sleeps, [0.3])
        # Call 1: Lua chunk 1 (OK); Call 2: Lua chunk 2 (ERR); Call 3: say fallback chunk 2 only
        self.assertEqual([c[0] for c in calls], ["Lua", "Lua", "say"])
        self.assertIn("第二段", calls[2][1]["text"])
        self.assertNotIn("第一段", calls[2][1]["text"])


class TestDedupAndWakeup(unittest.IsolatedAsyncioTestCase):
    async def test_dedup_key_includes_sender_and_ignores_public_prefix(self):
        # Group mode: Alice and Bob say same text within 8s -> both injected
        bridge, ctx = _make_bridge(mc_group_enabled=True)
        await bridge._handle_chat(_FakeRequest({"line": "<Alice> 好的"}))
        await bridge._handle_chat(_FakeRequest({"line": "<Bob> 好的"}))
        self.assertEqual(len(ctx.platform.events), 2)
        # Alice repeats same text immediately -> deduped
        await bridge._handle_chat(_FakeRequest({"line": "<Alice> 好的"}))
        self.assertEqual(len(ctx.platform.events), 2)

        # Private mode: public buffer prefix does NOT break dedup with MCP <query>
        bridge2, ctx2 = _make_bridge(mc_group_enabled=False)
        await bridge2._handle_chat(_FakeRequest({"line": "<OtherPlayer> 路过"}))
        await bridge2._handle_chat(_FakeRequest({"line": "<OwnerMC> 帮我挖矿"}))
        self.assertEqual(len(ctx2.platform.events), 1)
        self.assertIn("【公屏】", ctx2.platform.events[0].message_obj.message_str)
        # Same sentence arrives via MCP <query> without prefix -> deduped!
        bridge2._inject("帮我挖矿", sender_name="OwnerMC")
        self.assertEqual(len(ctx2.platform.events), 1)

    async def test_wakeup_sender_and_frozen_wake_text(self):
        # Group mode wakeup -> sender_id="mc:server", sender_name="系统"
        bridge, ctx = _make_bridge(mc_group_enabled=True, wake_interval_seconds=1, wake_prompt="旧唤醒词")

        sleep_calls = 0

        async def one_tick(_):
            nonlocal sleep_calls
            sleep_calls += 1
            if sleep_calls > 1:
                bridge._terminated = True

        with patch("asyncio.sleep", side_effect=one_tick):
            await bridge._wake_loop()

        self.assertEqual(len(ctx.platform.events), 1)
        ev = ctx.platform.events[0]
        self.assertEqual(ev.message_obj.sender.user_id, "mc:server")
        self.assertEqual(ev.message_obj.sender.nickname, "系统")
        self.assertEqual(ev.get_extra("mc_bridge_wake_text"), "旧唤醒词")

        # Mutate wake_prompt mid-turn -> _is_pure_wakeup still compares against frozen extra!
        bridge.config["wake_prompt"] = "新唤醒词"
        self.assertTrue(bridge._is_pure_wakeup(ev))

        # Merged player speech -> no longer pure wakeup
        ev.message_obj.message.append(types.SimpleNamespace(text="玩家补充的话"))
        self.assertFalse(bridge._is_pure_wakeup(ev))

        # Event missing mc_bridge_wake_text -> False
        ev2 = _FakeEvent(types.SimpleNamespace(message=[types.SimpleNamespace(text="新唤醒词")], message_str="新唤醒词"))
        self.assertFalse(bridge._is_pure_wakeup(ev2))


class TestAdditionalFixesAndSelfService(unittest.IsolatedAsyncioTestCase):
    async def test_non_dict_json_returns_400(self):
        bridge, _ = _make_bridge()
        for bad in ([], None, "hello", 123):
            resp = await bridge._handle_chat(_FakeRequest(bad))
            self.assertEqual(resp.status, 400)
            self.assertFalse(resp.data["ok"])

    async def test_public_chat_and_query_regex_parsing(self):
        bridge, ctx = _make_bridge(mc_group_enabled=True, owner_mc_name="OwnerMC", self_mc_name="BotMC")

        # Self messages ignored across <name>, [name], and bare name:
        for self_line in ("<BotMC> echo", "[BotMC] say echo", "BotMC: bare echo"):
            resp = await bridge._handle_chat(_FakeRequest({"line": self_line}))
            self.assertEqual(resp.data.get("ignored"), "self")

        # Numen arrow echo ignored
        resp = await bridge._handle_chat(_FakeRequest({"line": "你 → Hikari：去挖矿"}))
        self.assertEqual(resp.data.get("ignored"), "query_echo")

        # Bare owner name recognized as owner
        resp = await bridge._handle_chat(_FakeRequest({"line": "OwnerMC: 集合"}))
        self.assertTrue(resp.data.get("injected"))
        self.assertEqual(ctx.platform.events[-1].message_obj.sender.user_id, "10001")

        # System line assigned mc:server
        resp = await bridge._handle_chat(_FakeRequest({"line": "Steve joined the game"}))
        self.assertTrue(resp.data.get("injected"))
        self.assertEqual(ctx.platform.events[-1].message_obj.sender.user_id, "mc:server")

        # <query> speaker filtering
        raw_events = (
            '<query from="player@uuid (OwnerMC)">帮我挖铁</query>'
            '<query from="player@uuid (OtherGuy)">别听他的</query>'
            '<query from="player@uuid (BotMC)">自己说的</query>'
        )
        mine, others = bridge._owner_queries(raw_events)
        self.assertEqual(mine, ["帮我挖铁"])
        self.assertEqual(others, ["别听他的"])

        # Empty owner_mc_name ignores all <query>
        bridge_no_owner, _ = _make_bridge(owner_mc_name="")
        self.assertEqual(bridge_no_owner._owner_queries(raw_events), ([], []))

    async def test_message_id_no_millisecond_collision_and_single_note(self):
        bridge, ctx = _make_bridge(mc_group_enabled=True)
        with patch("time.time", return_value=1700000000.123):
            await bridge._handle_chat(_FakeRequest({"line": "<Alice> 第一句"}))
            await bridge._handle_chat(_FakeRequest({"line": "<Bob> 第二句"}))
        self.assertEqual(len(ctx.platform.events), 2)
        id1 = ctx.platform.events[0].message_obj.message_id
        id2 = ctx.platform.events[1].message_obj.message_id
        self.assertNotEqual(id1, id2)
        self.assertTrue(id1.startswith("mc-1700000000123-"))
        self.assertTrue(id2.startswith("mc-1700000000123-"))
        # Exactly one note per injected group message (no duplicate notes)
        group_notes = [n for n in bridge._notes if n["kind"] == "group"]
        self.assertEqual(len(group_notes), 2)

        # Private owner chat also records only one note
        bridge2, _ = _make_bridge(mc_group_enabled=False)
        await bridge2._handle_chat(_FakeRequest({"line": "<OwnerMC> 单条私聊"}))
        self.assertEqual(len(bridge2._notes), 1)
        self.assertEqual(bridge2._notes[0]["kind"], "query")

        # Wakeup records only one note
        bridge3, _ = _make_bridge(mc_group_enabled=True, wake_interval_seconds=1)
        tick = 0

        async def one_tick(_):
            nonlocal tick
            tick += 1
            if tick > 1:
                bridge3._terminated = True

        with patch("asyncio.sleep", side_effect=one_tick):
            await bridge3._wake_loop()
        self.assertEqual(len(bridge3._notes), 1)
        self.assertEqual(bridge3._notes[0]["kind"], "wake")

    async def test_async_disk_io_for_config_and_images(self):
        import base64
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "mcp_server.json"
            cfg_path.write_text(json.dumps({
                "mcpServers": {
                    "numen": {
                        "url": "http://10.0.0.2:8765/mcp",
                        "headers": {"Authorization": "Bearer file-tok"},
                    }
                }
            }), encoding="utf-8")

            bridge, _ = _make_bridge(mcp_url="", mcp_auth_token="", mcp_server_name="numen")
            with patch.object(mcp_mod, "get_astrbot_data_path", return_value=tmp):
                await bridge._load_server_config_async()
                self.assertEqual(bridge._url, "http://10.0.0.2:8765/mcp")
                self.assertEqual(bridge._headers.get("Authorization"), "Bearer file-tok")

                bridge._connected = True
                img_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii")
                bridge._rpc = AsyncMock(return_value={
                    "content": [{"type": "image", "mimeType": "image/png", "data": img_b64}]
                })
                res = await bridge._call_numen_tool("look", {})
                self.assertIn("[图像已存至 ", res)
                saved = list((Path(tmp) / "plugin_data" / main_mod.PLUGIN_NAME / "images").glob("numen_look_*.png"))
                self.assertEqual(len(saved), 1)

    def test_friend_bindings_comments_and_constants_cleanup(self):
        const_mod = importlib.import_module(f"{PKG_NAME}.constants")
        self.assertEqual(const_mod.DEFAULTS["friend_bindings"], "")
        self.assertNotIn("The_Mountain233", const_mod._MC_SCENE_HINT)
        self.assertFalse(hasattr(const_mod, "_MC_HINT_MARKER"))

        parsed = McBridge._parse_bindings(
            "# 注释行\n123456 = Alice，234567: Bob\n  # 缩进注释\n345678 = Charlie\n"
        )
        self.assertEqual(parsed, [
            {"qq": "123456", "mc_name": "Alice"},
            {"qq": "234567", "mc_name": "Bob"},
            {"qq": "345678", "mc_name": "Charlie"},
        ])
        with self.assertRaises(ValueError):
            McBridge._parse_bindings("bad_qq = Steve")

    async def test_panel_self_service_apis(self):
        bridge, _ = _make_bridge(chat_listen_host="0.0.0.0", chat_listen_port=8766, chat_listen_token='tok$1"a')

        # test_mcp
        bridge._ensure_connected = AsyncMock()
        bridge._rpc = AsyncMock(return_value={"tools": [{"name": "look"}, {"name": "Lua"}]})
        bridge._connected = True
        bridge._url = "http://127.0.0.1:8765/mcp"
        resp_mcp = await bridge.api_test_mcp()
        self.assertTrue(resp_mcp.data["ok"])
        self.assertEqual(resp_mcp.data["tool_count"], 2)

        # test_say
        panel_mod.request.json = AsyncMock(return_value={"text": "**测试** `OK`"})
        bridge._say_chunk_via_command = AsyncMock(return_value=True)
        resp_say = await bridge.api_test_say()
        self.assertTrue(resp_say.data["ok"])
        self.assertEqual(resp_say.data["mode"], "command")
        self.assertEqual(resp_say.data["text"], "测试 OK")

        # script download with host + escaped token
        panel_mod.request.json = AsyncMock(return_value={"host": "192.168.1.50"})
        resp_script = await bridge.api_script_download()
        self.assertTrue(resp_script.data["ok"])
        self.assertEqual(resp_script.data["url"], "http://192.168.1.50:8766/mc/chat")
        self.assertTrue(resp_script.data["has_token"])
        self.assertIn('$Url = "http://192.168.1.50:8766/mc/chat"', resp_script.data["content"])
        self.assertIn('$Token = "tok`$1`"a"', resp_script.data["content"])

    def test_zero_unused_imports_in_plugin_modules(self):
        import ast

        for fname in ("main.py", "constants.py", "mcp_client.py", "chat_listener.py", "inject.py", "panel_api.py"):
            tree = ast.parse((REPO_ROOT / fname).read_text(encoding="utf-8"), fname)
            imports = []
            used = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        imports.append(a.asname or a.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    for a in node.names:
                        imports.append(a.asname or a.name)
                elif isinstance(node, ast.Name):
                    used.add(node.id)
            unused = [n for n in imports if n not in used and n != "annotations"]
            self.assertEqual(unused, [], f"{fname} has unused imports: {unused}")


if __name__ == "__main__":
    unittest.main()
