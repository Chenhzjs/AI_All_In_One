"""Task composer to local node, with a synthetic Gemini chat and no real terminal."""
import asyncio
import json
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aihub import followups, relay_send, tmux
from aihub.hub import Hub
from aihub.local_mac import MacNode
from aihub.task_chats import TaskChatConflict, _record


SID = "tmux:%9"
UID = "11111111-2222-4333-8444-555555555555"
CHAT = "agy:" + UID


class GeminiDispatch(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        workspace = self.enterContext(tempfile.TemporaryDirectory())
        self.hub = Hub({"workspace": workspace, "token": "fixture"})
        self.tid = self.hub.tasks.create({"title": "Check rendering"})["id"]
        self.chats = self.hub.task_chats
        self.pane = dict(kind="tmux", agent="agy", node="mac", id=SID, state="idle", conversation=CHAT,
                         transcript=f"/fixture/brain/{UID}/.system_generated/logs/transcript.jsonl")
        self.row = _record(self.tid, self.pane)
        self.hub.tasks.update(self.tid, {}, task_chats=[self.row])
        self.enterContext(patch.object(self.hub, "resolve_conversation",
                                       return_value=dict(session=SID, ready=True, state="idle")))
        self.enterContext(patch.object(self.chats, "participants",
                                       return_value=[dict(self.row, handle="@reader")]))
        self.node = MacNode.__new__(MacNode)
        self.node._conversation_open = asyncio.Lock()
        info = dict(relay_send=True, delivery_receipts=True, gemini_task_files=True)
        self.rpc = AsyncMock(side_effect=self.call)
        self.conn = self.hub.nodes["mac"] = SimpleNamespace(info=info, ws=SimpleNamespace(closed=False),
                                                           call=self.rpc)
        self.deliver = self.enterContext(patch.object(relay_send, "deliver",
                                                     return_value=dict(ok=True, delivery="delivered")))
        self.raw = self.enterContext(patch.object(tmux, "send"))

    async def call(self, method, timeout=None, **kw):
        self.assertTrue(self.chats.reserves("mac", SID))
        return await getattr(self.node, "rpc_" + method)(**kw)

    async def send(self, text="Review\r\nthis", *, submit=True, files=None):
        return await self.chats.dispatch(self.tid, self.row, self.conn, text, submit=submit, files=files or [])

    async def test_task_page_confirms_original_thread_and_complete_message(self):
        req = SimpleNamespace(match_info=dict(node="mac", session=SID), content_type="application/json",
                              query=dict(task_id=self.tid, participant=self.row["id"]),
                              json=AsyncMock(return_value=dict(text="Review\r\nthis")))
        response = await self.hub.r_send(req)
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.body)["delivery"], "delivered")
        self.assertEqual(self.rpc.await_args.args, ("relay_send",))
        self.assertNotIn("files", self.rpc.await_args.kwargs)
        self.deliver.assert_awaited_once()
        node, session, chat, text = self.deliver.await_args.args
        self.assertEqual((node, session, chat), (self.node, SID, CHAT))
        self.assertIn("Check rendering", text)
        self.assertIn("Review\nthis", text)
        self.assertIn("[AIHub task context:", text)
        self.assertTrue(self.hub.tasks.get(self.tid)["task_chats"][0]["briefed"])
        self.raw.assert_not_awaited()

    async def test_no_fallback_on_missing_receipt_timeout_or_refusal(self):
        for result in ({"ok": True}, {"ok": False, "delivery": "unknown"}, TimeoutError()):
            self.rpc.reset_mock()
            self.deliver.side_effect = [result]
            self.assertEqual((await self.send())["delivery"], "unknown")
            self.rpc.assert_awaited_once()
            self.assertFalse(self.chats.reserves("mac", SID))
        self.deliver.side_effect = [dict(ok=False, delivery="not_attempted", error="Existing draft")]
        with self.assertRaisesRegex(TaskChatConflict, "Existing draft"):
            await self.send()
        self.assertFalse(self.hub.tasks.get(self.tid)["task_chats"][0].get("briefed"))
        self.assertFalse(self.chats.reserves("mac", SID))
        self.raw.assert_not_awaited()

    async def test_upload_and_original_paths_reach_the_same_verified_paste_in_order(self):
        upload = {"rel": "inbox/example.png"}
        self.node.fetch_files = AsyncMock(return_value=["/fixture/sample file.png"])
        self.node.rpc_list_sessions = AsyncMock(return_value=[self.pane])
        self.node.original_files = SimpleNamespace(resolve=AsyncMock(return_value=["/fixture/original.md"]))
        for files in ([upload], [upload, {"original_id": "selected"}]):
            self.deliver.reset_mock()
            result = await self.send("", files=files)
            self.assertTrue(result["ok"])
            self.deliver.assert_awaited_once()
            text = self.deliver.await_args.args[-1]
            expected = ["/fixture/sample file.png", "/fixture/original.md"][:len(files)]
            self.assertEqual(result["files"], expected)
            self.assertEqual([json.loads(line) for line in text.splitlines()[-len(files):]], expected)
        self.node.original_files.resolve.assert_awaited_once_with(["selected"], [self.pane], SID)
        self.raw.assert_not_awaited()

    async def test_commands_unsubmitted_drafts_and_older_nodes_keep_the_original_rpc(self):
        self.rpc.side_effect = None
        self.rpc.return_value = {"ok": True}
        for text, submit in ((" /help", True), ("!echo", True), ("draft", False)):
            self.assertTrue((await self.send(text, submit=submit))["ok"])
            self.assertEqual(self.rpc.await_args.args, ("send",))
            self.assertIs(self.rpc.await_args.kwargs["submit"], submit)
        self.conn.info.pop("gemini_task_files")
        self.assertTrue((await self.send(files=[{"rel": "inbox/example.png"}]))["ok"])
        self.assertEqual(self.rpc.await_args.args, ("send",))
        self.conn.info.clear()
        self.assertTrue((await self.send())["ok"])
        self.assertEqual(self.rpc.await_args.args, ("send",))

    async def test_attachments_cannot_be_queued_as_automatic_replies(self):
        with self.assertRaises(followups.NotReady):
            await self.node.rpc_relay_send(SID, CHAT, "note", queue_reply=True, files=[{"rel": "example"}])
        self.deliver.assert_not_awaited()

    async def test_agents_page_uses_live_gemini_chat_and_waits_for_receipt(self):
        self.node.fetch_files = AsyncMock(return_value=[])
        with patch.object(tmux, "run", return_value="agy"), patch.object(tmux, "capture", return_value="> "), \
                patch.object(tmux, "pane_info", return_value=self.pane):
            self.deliver.side_effect = [dict(ok=False, delivery="unknown"), dict(ok=True, delivery="delivered")]
            self.assertFalse((await self.node.rpc_send(SID, "review"))["ok"])
            self.assertTrue((await self.node.rpc_send(SID, "test"))["ok"])
            self.assertEqual(self.deliver.await_args.args[1:], (SID, CHAT, "test"))
            self.raw.assert_not_awaited()
