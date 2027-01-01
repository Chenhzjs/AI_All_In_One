"""Synthetic terminal snapshots. No real tmux, local logs or network traffic."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aihub import tmux
from aihub.hub import Hub
from aihub.node import Node
from aihub.task_chats import TaskChatConflict, TaskChats


class TerminalColors(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.plain = "Choose\n› 示例"
        self.styled = "Choose\n\x1b[32m› 示例\x1b[0m"
        self.pane = dict(kind="tmux", id="tmux:%4", pane="%4", agent="codex")
        self.log = SimpleNamespace(title="Example", path="/fixture/chat.jsonl",
                                   page=lambda **kw: {"messages": [], "first": 0, "total": 0})
        self.enterContext(patch.object(tmux, "pane_info", return_value=self.pane))
        self.enterContext(patch.object(tmux, "transcript_for", return_value=self.log))
        self.run = self.enterContext(patch.object(tmux, "run", side_effect=self.capture))
        self.node = Node.__new__(Node)
        self.node.gui = SimpleNamespace(read=AsyncMock(return_value={}))
        self.conn = SimpleNamespace(ws=SimpleNamespace(closed=False), info={}, call=AsyncMock(side_effect=self.rpc))
        self.hub = Hub.__new__(Hub)
        self.hub.nodes = {"mac": self.conn}
        self.hub.desktop_apps = True
        self.hub.collaboration = self.hub.isolation = None
        self.hub.task_chats = TaskChats(self.hub)

    def capture(self, *args):
        self.assertEqual(args[0], "capture-pane")
        for i, arg in enumerate(args):
            if arg == "-t":
                self.assertEqual(args[i + 1], "%4")
        if "-e" not in args:
            return self.plain + "\n"
        self.assertEqual(args.count("capture-pane"), 2)
        separator = args[args.index(";", args.index("display-message")) - 1]
        return f"{self.plain}\n{separator}\n{self.styled}\n"

    async def rpc(self, method, **kw):
        self.assertEqual(method, "read")
        return await self.node.rpc_read(**kw)

    async def read(self, session="tmux:%4", **query):
        req = SimpleNamespace(match_info=dict(node="mac", session=session), query=query)
        response = await self.hub.r_read(req)
        if "participant" in query:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
        return json.loads(response.body)

    async def test_opt_in_only_on_current_tmux_screen(self):
        for query in ({}, {"ansi": "true"}, {"ansi": "0"}, {"ansi": "1", "screen": "0"},
                      {"ansi": "1", "before": "10"}):
            with self.subTest(query=query):
                page = await self.read(**query, ansi_hash="stale")
                self.assertNotIn("screen_ansi", page)
                self.assertNotIn("ansi_hash", page)
                self.assertTrue({"ansi", "ansi_hash"}.isdisjoint(self.conn.call.await_args.kwargs))
                self.assertNotIn("-e", self.run.await_args.args)
        await self.read(session="gui:sample", ansi="1", ansi_hash="stale")
        self.assertTrue({"ansi", "ansi_hash"}.isdisjoint(self.conn.call.await_args.kwargs))
        await self.node.rpc_read("gui:sample", screen=True, ansi=True, ansi_hash="stale")
        self.node.gui.read.assert_awaited_with("sample", screen=True)
        for options in (dict(screen=False), dict(before=0)):
            page = await self.node.rpc_read("tmux:%4", ansi=True, **options)
            self.assertNotIn("screen_ansi", page)
            self.assertNotIn("-e", self.run.await_args.args)

    async def test_color_only_changes_leave_approval_hash_and_text_unchanged(self):
        first = await self.read(ansi="1")
        self.assertEqual((first["screen"], first["screen_ansi"]), (self.plain, self.styled))
        self.assertEqual(first["screen_hash"], (await self.read())["screen_hash"])
        cached = dict(ansi="1", since="0", screen_hash=first["screen_hash"], ansi_hash=first["ansi_hash"])
        same = await self.read(**cached)
        self.assertIsNone(same["screen"])
        self.assertIsNone(same["screen_ansi"])
        self.assertEqual(same["ansi_hash"], first["ansi_hash"])
        self.styled = self.styled.replace("32m", "38;2;0;100;255m")
        recolored = await self.read(**cached)
        self.assertIsNone(recolored["screen"])
        self.assertEqual(recolored["screen_hash"], first["screen_hash"])
        self.assertEqual(recolored["screen_ansi"], self.styled)
        self.assertNotEqual(recolored["ansi_hash"], first["ansi_hash"])
        self.styled = self.plain
        reset = await self.read(**cached)
        self.assertIsNone(reset["screen_ansi"])
        self.assertNotEqual(reset["ansi_hash"], first["ansi_hash"])

    async def test_hidden_hyperlink_target_never_leaves_the_node(self):
        for end in ("\x07", "\x1b\\"):
            link = f"\x1b]8;;https://example.invalid/hidden{end}"
            safe = "Choose\n\x1b[1;34m› 示例\x1b[0m"
            self.styled = safe.replace("示例", link + "示例" + "\x1b]8;;" + end)
            page = await self.read(ansi="1")
            self.assertEqual(page["screen_ansi"], safe)
            self.assertNotIn("hidden", json.dumps(page))

    async def test_redraw_or_non_style_controls_fall_back_to_plain_text(self):
        for unsafe in ("Choose\n\x1b[32m› stale\x1b[0m", "\x1b[2J" + self.styled,
                       self.styled + "\x1b]8;;unfinished", "\x1b[0m" * 128_001 + self.plain):
            self.styled = unsafe
            page = await self.read(ansi="1")
            self.assertEqual(page["screen"], self.plain)
            self.assertIsNone(page["screen_ansi"])
        for broken in (RuntimeError("capture failed"), "incomplete capture"):
            self.run.side_effect = [broken, self.plain + "\n"]
            page = await self.read(ansi="1")
            self.assertEqual(page["screen"], self.plain)
            self.assertIsNone(page["screen_ansi"])
            self.assertNotIn("-e", self.run.await_args.args)

    async def test_task_read_still_verifies_the_exact_conversation_and_pane(self):
        uid = "12345678-1234-4234-8234-123456789abc"
        self.log.path = f"/fixture/brain/{uid}/.system_generated/logs/transcript.jsonl"
        self.pane.update(agent="agy", conversation="agy:" + uid, transcript=self.log.path)
        self.enterContext(patch("aihub.node.agent_settings.current", return_value={}))
        query = dict(ansi="1", task_id="T-0001", participant="a" * 32)
        row = dict(node="mac", session="tmux:%4", kind="tmux", agent="agy", binding="agy:" + uid)
        self.hub.task_chats._member = AsyncMock(return_value=row)
        self.hub.resolve_conversation = AsyncMock(return_value=dict(session="tmux:%4", ready=True, state="idle"))
        page = await self.read(**query)
        self.assertEqual(page["screen_ansi"], self.styled)
        self.hub.task_chats._member.assert_awaited_once_with("T-0001", "a" * 32)
        self.hub.resolve_conversation.assert_awaited_once_with("mac", row["binding"])
        with self.assertRaises(TaskChatConflict):
            await self.read(session="tmux:%5", **query)
        self.run.assert_awaited_once()
        self.pane["conversation"] = "agy:other"
        with self.assertRaises(TaskChatConflict):
            await self.read(**query)
