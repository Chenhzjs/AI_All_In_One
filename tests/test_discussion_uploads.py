"""Discussion uploads remain scoped to the table and follow each participant's turn."""
import unittest
from unittest.mock import patch

from aihub.calls import Refused

if __package__:
    from . import test_discussion as fixture
else:
    import test_discussion as fixture


class DiscussionUploads(unittest.IsolatedAsyncioTestCase):
    turn = fixture.DiscussionTest.turn
    pane = fixture.DiscussionTest.pane
    rpc = fixture.DiscussionTest.rpc
    current = fixture.DiscussionTest.current
    start = fixture.DiscussionTest.start
    control = fixture.DiscussionTest.control
    poll = fixture.DiscussionTest.poll
    sent_turn = fixture.DiscussionTest.sent_turn
    answer = fixture.DiscussionTest.answer

    def setUp(self):
        fixture.DiscussionTest.setUp(self)
        self.conn = self.hub.nodes["mac"]
        self.conn.info["discussion_files"] = True
        self.a, self.b = "a" * 32, "b" * 32
        for uid, name, data in ((self.a, "图.png", b"\x89PNG\r\n\x1a\n"), (self.b, "notes.md", b"Example")):
            self.hub.chat_uploads.start(uid, name, len(data))
            self.hub.chat_uploads.append(uid, 0, data)

    async def test_share_once_per_member_including_mid_turn_attachments_after_restart(self):
        first = await self.start(upload_ids=[self.a], rounds=0, members=self.ids)
        self.assertEqual(first["attachments"][0]["name"], "图.png")
        with patch.object(self.conn, "call", wraps=self.conn.call) as rpc:
            await self.sent_turn(1, 1)
            await self.control("message", upload_ids=[self.b], text=" ")
            self.hub.discussions = self.discussions = type(self.discussions)(self.hub, self.data)
            msg = self.current()["messages"][-1]
            self.assertEqual(msg["attachments"][0]["name"], "notes.md")
            self.assertTrue(msg["text"])
            for n, (speaker, following) in enumerate([(1, 2), (2, 0), (0, 1), (1, 2)], 2):
                self.answer(speaker, "Reply")
                await self.sent_turn(n, following)
            files = [[f["name"] for f in c.kwargs.get("files", [])] for c in rpc.await_args_list
                     if c.args[0] == "relay_send"]
        self.assertEqual(files, [["图.png"], ["图.png", "notes.md"], ["图.png", "notes.md"], ["notes.md"], []])
        self.assertNotIn(str(self.hub.root), str(self.current()))

    async def test_reject_forged_original_duplicate_incomplete_or_unsupported_files(self):
        await self.start(rounds=0)
        self.hub.chat_uploads.start("c" * 32, "unfinished.txt", 300)
        for ids in ([self.a, self.a], ["c" * 32], ["local-" + self.a], [self.a] * 9, ["../outside"], None):
            with self.assertRaises(ValueError):
                await self.control("message", text="Files", upload_ids=ids)
        with self.assertRaises(ValueError):
            await self.control("message", text="Files", attachments=[{"rel": "tasks/file"}])
        self.conn.info["discussion_files"] = False
        with self.assertRaises(Refused):
            await self.control("message", text="Files", upload_ids=[self.a])
        self.assertEqual(self.current()["messages"], [])

    async def test_recovering_idle_speaker_accepts_late_final_instead_of_sending_twice(self):
        await self.start(rounds=0, upload_ids=[self.a])
        await self.sent_turn(1, 1)
        await self.control("stop")
        await self.control("resume")
        await self.poll()
        self.answer(1, "Slow final")
        self.assertIn("Slow final", await self.sent_turn(2, 0))
        self.assertEqual([i for i, _ in self.sent], [1, 0])
