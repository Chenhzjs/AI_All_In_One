"""Physical terminal keyboard tests. No real terminal or session is used."""
import asyncio
import re
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aihub import tmux
from aihub.hub import Hub, WEB
from aihub.node import Node
from aihub.task_chats import TaskChatConflict


class TerminalInput(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hub = Hub.__new__(Hub)
        self.hub.desktop_apps = False
        self.hub.isolation = None
        self.conn = SimpleNamespace(call=AsyncMock(return_value={"ok": True}))
        self.hub.nodes = {"mac": self.conn}
        self.hub.task_chats = SimpleNamespace(scope=AsyncMock(return_value=({}, self.conn)))
        self.req = SimpleNamespace(match_info=dict(node="mac", session="tmux:%4"), query={},
                                   json=AsyncMock(return_value={"text": "终端 -l Enter"}))
        self.node = Node.__new__(Node)
        self.node._conversation_open = asyncio.Lock()
        self.run = self.enterContext(patch.object(tmux, "run", return_value="%4\t0\toff\t/example\n"))

    async def test_signed_out_page_loads_scripts_without_exposing_task_data(self):
        handler = AsyncMock(return_value="ok")
        scripts = re.findall(r'<script src="([^"?]+)', (WEB / "index.html").read_text())
        self.assertIn("/terminal-input.js", scripts)
        for path in scripts:
            self.assertTrue((WEB / path[1:]).is_file())
            self.assertEqual(await self.hub.auth_mw(SimpleNamespace(path=path), handler), "ok")
        for path in ("/api/task-exchanges", "/api/project-artifacts", "/api/nodes/mac/sessions/tmux:%4/keys"):
            with self.assertRaises(web.HTTPUnauthorized):
                await self.hub.auth_mw(SimpleNamespace(path=path, cookies={}, headers={}), handler)

    async def test_direct_and_task_use_existing_keys_scope(self):
        for query in ({}, dict(task_id="T-0001", participant="a" * 32)):
            self.req.query = query
            self.conn.call.reset_mock()
            await self.hub.r_keys(self.req)
            self.conn.call.assert_awaited_once_with("keys", session="tmux:%4", keys=[], text="终端 -l Enter")
        self.hub.task_chats.scope.assert_awaited_once_with("T-0001", "a" * 32, "mac", "tmux:%4", action="keys")
        self.hub.task_chats.scope.side_effect = TaskChatConflict("changed")
        with self.assertRaises(TaskChatConflict):
            await self.hub.r_keys(self.req)
        self.conn.call.assert_awaited_once()

    async def test_no_mixed_operations_or_control_characters(self):
        for value in ("", "\r", "x\n", "x\t", "\x00", "\x1b", "\x7f", "\u2028", "\ud800", 1, False, [], None,
                      "x" * 4097):
            self.req.json.return_value = {"text": value}
            with self.assertRaises(ValueError):
                await self.hub.r_keys(self.req)
        for extra in ({"keys": ["Enter"]}, {"selection": [1]}, {"screen_hash": "0" * 12}, {"codex_permissions": True}):
            self.req.json.return_value = {"text": "hello", **extra}
            with self.assertRaises(ValueError):
                await self.hub.r_keys(self.req)
        self.conn.call.assert_not_awaited()
        for sid, keys, text in (("gui:test", [], "a"), ("tmux:wrong", [], "a"), ("tmux:%4", [], "\n"),
                                ("tmux:%4", ["Enter"], "yes")):
            with self.assertRaises(ValueError):
                await self.node.rpc_keys(sid, keys, text=text)
        self.run.assert_not_awaited()

    async def test_isolated_and_synchronized_terminals_block_literal_input(self):
        self.hub.isolation = SimpleNamespace(identify=lambda *_: {"id": "private"})
        with self.assertRaises(TaskChatConflict):
            await self.hub.r_keys(self.req)
        self.req.query = dict(task_id="T-0001", participant="a" * 32)
        self.hub.isolation = None
        self.hub.task_chats.scope.return_value = ({"isolation_id": "private"}, self.conn)
        with self.assertRaises(TaskChatConflict):
            await self.hub.r_keys(self.req)
        self.conn.call.assert_not_awaited()
        self.node._private_cwd = lambda cwd: cwd == "/private"
        for props in ("%4\t0\toff\t/private", "%4\t1\toff\t/example", "%4\t0\ton\t/example", "%5\t0\toff\t/example", ""):
            self.run.return_value = props
            with self.assertRaises(ValueError):
                await self.node.rpc_keys("tmux:%4", [], text="test")
        self.assertTrue(all(c.args[0] == "display-message" for c in self.run.await_args_list))

    async def test_text_is_literal_and_never_submitted_implicitly(self):
        for value in (" ", "中文拼音", "中文，测试！\u3000继续", "Enter", "C-c", "-X", ";", "x" * 4096):
            self.run.reset_mock()
            await self.node.rpc_keys("tmux:%4", [], text=value)
            self.assertEqual(self.run.await_count, 2)
            self.run.assert_awaited_with("send-keys", "-t", "%4", "-l", "--", r"\;" if value == ";" else value)

    async def test_named_keys_and_approvals_stay_separate(self):
        keys = ["Home", "End", "C-a", "C-e", "C-k", "C-u", "C-w", "C-l", "Enter", "Delete"]
        with patch.object(asyncio, "sleep", new=AsyncMock()):
            await self.node.rpc_keys("tmux:%4", keys)
        self.assertEqual([c.args[-1] for c in self.run.await_args_list], keys[:-1] + ["DC"])
        self.run.reset_mock()
        with self.assertRaises(ValueError):
            await self.node.rpc_keys("tmux:%4", ["C-l"], screen_hash="0" * 12)
        with self.assertRaises(ValueError):
            await self.node.rpc_keys("tmux:%4", ["Enter", "arbitrary"])
        self.run.assert_not_awaited()
