"""Synthetic Gemini picker frames. Never open a real terminal."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aihub import tmux, transcripts
from aihub.hub import Hub, TaskChatConflict
from aihub.node import Node

SID = "tmux:%4"
CHAT = "agy:11111111-1111-4111-8111-111111111111"
FOOTER = "Space Toggle · Enter Submit · Esc Skip"
PICKER = ("─────\n> [AIHub reply] draft\n─────\n"
          "> Type to search workspace files...  File    Keep typing to filter files or directories\n"
          "↑/↓ Navigate · enter Select · esc Cancel\nGemini 0")


def frame(checked=(), cursor=1, prompt="选择要预览的页面？"):
    rows = [f"? {prompt}", "", "Question", "─" * 40, "", f"Question 1/1: {prompt}", ""]
    for i, text in enumerate(("(Recommended) 主页", "目录", "附录", "Write-in..."), 1):
        box = ("[x] " if i in checked else "[ ] ") if i < 4 else ""
        rows.append(f"{'>' if i == cursor else ' '} {i}. {box}{text}")
    return "\n".join(rows)


class QuestionParser(unittest.TestCase):
    def test_active_file_search_is_neither_consent_nor_an_idle_composer(self):
        self.assertTrue(tmux.agy_file_picker(PICKER))
        self.assertTrue(tmux.agy_file_picker(PICKER.replace("esc Cancel\n", "tab Complete · esc Close   ")))
        self.assertEqual(tmux._agy_state(PICKER, native_busy=True), "attention")
        self.assertIsNone(tmux.agy_question(PICKER))
        for tail in (frame(), "─────\n> \n─────\n? for shortcuts", "Allow once?\nenter Confirm"):
            self.assertFalse(tmux.agy_file_picker(PICKER + "\n" + tail))
        self.assertEqual(tmux._agy_state(PICKER + "\nAllow once?\nenter Confirm"), "attention")

    def test_checkbox_menu_takes_priority_over_busy(self):
        for screen in (frame(), frame().rsplit("\n", 1)[0] + "\n" + FOOTER):
            self.assertEqual(tmux._agy_state(screen, native_busy=True), "attention")
            question = tmux.agy_question(screen)
            self.assertFalse(question["read_only"])
            self.assertEqual(question["write_in"], "Write-in" in screen)
            self.assertEqual(question["prompt"], "选择要预览的页面？")
            self.assertEqual([c["checked"] for c in question["choices"]], [False] * 3)

    def test_incomplete_or_old_menu_cannot_be_answered(self):
        self.assertTrue(tmux.agy_question(frame().rsplit("\n", 1)[0])["read_only"])
        for screen in (frame(cursor=0), frame().replace(" 2.", " 3."), frame().replace(" 2.", "> 2."),
                       frame() + "\nYour answer: draft", frame() + "\n─────\n> \n─────\n? for shortcuts"):
            self.assertIsNone(tmux.agy_question(screen))


class QuestionSubmit(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.node = Node.__new__(Node)
        self.node._conversation_open = asyncio.Lock()
        self.node._answered = {}
        self.pane = dict(id=SID, pane="%4", agent="agy", conversation=CHAT, conversation_alive=True,
                         native_busy=True, transcript="/fixture/chat.jsonl")
        self.enterContext(patch.object(transcripts, "resolve_conversation",
                                      return_value=dict(agent="agy", conversation=CHAT, path=self.pane["transcript"])))
        self.enterContext(patch.object(tmux, "list_panes", return_value=[self.pane]))
        self.enterContext(patch.object(tmux, "transcript_for", return_value=None))
        self.enterContext(patch.object(tmux, "capture", side_effect=lambda *_: self.screen))
        self.enterContext(patch.object(tmux, "run", side_effect=self.terminal))
        self.screen = frame([1, 2])
        self.redraws = []
        self.sent = []

    def terminal(self, method, *args):
        if method == "display-message":
            return "0 off"
        self.assertEqual(method, "send-keys")
        self.assertEqual(args[:2], ("-t", "%4"))
        self.sent.append(args[-1])
        if self.redraws:
            self.screen = self.redraws.pop(0)

    async def choose(self, selection, keys=()):
        page = await tmux.read("%4", limit=1)
        return await self.node.rpc_keys(SID, list(keys), page["screen_hash"], CHAT, selection=selection)

    async def test_file_menu_flag_is_live_only_and_cannot_submit_choices(self):
        self.screen = PICKER
        page = await tmux.read("%4", screen=False)
        self.assertTrue(page["file_picker"])
        self.assertNotIn("question", page)
        self.assertNotIn("file_picker", await tmux.read("%4", before=1))
        with self.assertRaises(ValueError):
            await self.choose([1])
        self.assertEqual(self.sent, [])

    async def test_only_toggle_differences_then_submit_once(self):
        page = await tmux.read("%4", screen=False)
        self.assertEqual(page["question"]["choices"][1], {"text": "目录", "checked": True})
        self.redraws = [frame([1], 2), frame([1, 3], 3)]
        self.assertEqual(await self.choose([1, 3]), {"ok": True})
        with self.assertRaises(ValueError):
            await self.choose([1, 3])
        self.assertEqual(self.sent, ["2", "3", "Enter"])

    async def test_missing_echo_or_new_question_stops_before_another_key(self):
        for redraw in (self.screen, frame([1], 2, "下一题？")):
            with self.subTest(redraw=redraw):
                self.node._answered.clear()
                self.sent.clear()
                self.redraws = [redraw]
                with self.assertRaises(ValueError):
                    await self.choose([1, 3])
                self.assertEqual(self.sent, ["2"])

    async def test_invalid_or_unbound_answers_send_nothing(self):
        for selection in ([], [True], [0], [4], [1, 1], ["1"]):
            with self.assertRaises(ValueError):
                await self.choose(selection)
        for selection in (None, [1]):
            with self.assertRaises(ValueError):
                await self.choose(selection, ["Enter"])
        with self.assertRaises(ValueError):
            await self.node.rpc_keys(SID, [], "000000000000", CHAT, selection=[1])
        self.pane["conversation_alive"] = False
        with self.assertRaises(ValueError):
            await self.choose([1])
        self.assertEqual(self.sent, [])

    async def test_enter_on_write_in_is_not_submission(self):
        self.screen = frame([1], 4)
        with self.assertRaises(ValueError):
            await self.choose([1])
        self.assertEqual(self.sent, [])

    async def test_task_binding_wins_and_direct_chat_requires_its_own(self):
        hub = Hub.__new__(Hub)
        hub.desktop_apps = False
        conn = SimpleNamespace(call=AsyncMock(return_value={"ok": True}))
        hub.nodes = {"mac": conn}
        hub.task_chats = SimpleNamespace(scope=AsyncMock(return_value=({"binding": CHAT}, conn)))
        body = dict(selection=[1, 3], screen_hash="a0b1c2d3e4f5", conversation="agy:other")
        req = SimpleNamespace(match_info=dict(node="mac", session=SID), json=AsyncMock(return_value=body),
                              query=dict(task_id="T-0001", participant="a" * 32))
        await hub.r_keys(req)
        conn.call.assert_awaited_once_with("keys", session=SID, keys=[], selection=[1, 3],
                                           screen_hash=body["screen_hash"], conversation=CHAT)
        req.query.clear()
        del body["conversation"]
        with self.assertRaises(TaskChatConflict):
            await hub.r_keys(req)
        conn.call.assert_awaited_once()
