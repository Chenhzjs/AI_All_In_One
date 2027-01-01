"""Resume round tables after a user interruption, including older saved discussions."""
import asyncio
import unittest
from unittest.mock import patch

from aihub.calls import Refused
from aihub.chat_context import task_context_hint
from aihub.followups import attachment_message
from aihub.task_chats import TaskChatConflict

if __package__:
    from . import test_discussion as fixture
else:
    import test_discussion as fixture


class DiscussionResume(unittest.IsolatedAsyncioTestCase):
    setUp = fixture.DiscussionTest.setUp
    turn = fixture.DiscussionTest.turn
    pane = fixture.DiscussionTest.pane
    rpc = fixture.DiscussionTest.rpc
    current = fixture.DiscussionTest.current
    start = fixture.DiscussionTest.start
    control = fixture.DiscussionTest.control
    poll = fixture.DiscussionTest.poll
    sent_turn = fixture.DiscussionTest.sent_turn
    answer = fixture.DiscussionTest.answer

    def restart(self):
        self.hub.discussions = self.discussions = type(self.discussions)(self.hub, self.data)

    def context(self):
        return [(m["author"], m["text"]) for m in self.current()["messages"] if m.get("context") is True]

    async def test_legacy_blocked_discussion_resumes_only_with_interrupted_guests_followup(self):
        original = await self.start(members=self.ids, rounds=0)
        self.logs[2].append(dict(role="user", text="Earlier private question"))
        self.answer(2, "Earlier private response")
        await self.sent_turn(1, 1)
        self.answer(1, "First opinion")
        interrupted = await self.sent_turn(2, 2)
        await self.control("message", text="Please consider latency")
        self.logs[1].append(dict(role="user", text="Other member question"))
        self.answer(1, "Other member response")
        self.logs[2].append(dict(role="user", text="What is the latency budget?"))
        self.answer(2, "Under 100 ms")
        self.logs[2].append(dict(role="user", text="Other task question\n\n" + task_context_hint("T-0099")))
        self.answer(2, "Other task response")
        # The previous release cleared both the marker and the speaker on interruption.
        saved = self.discussions.current[self.tid]
        saved.update(state="blocked", speaker="", detail="The chat moved on before a final answer could be verified.")
        saved.pop("marker")
        self.discussions._save(saved)
        self.restart()
        before = self.current()
        self.assertTrue(before["can_resume"])
        await self.poll(3)
        self.assertEqual(len(self.sent), 2)
        resumed = await self.control("resume")
        self.assertEqual((resumed["state"], resumed["id"], resumed["round"]), ("active", original["id"], 1))
        self.assertEqual(resumed["messages"][:len(before["messages"])], before["messages"])
        prompt = await self.sent_turn(3, 2)
        self.assertNotEqual(prompt.splitlines()[0], interrupted.splitlines()[0])
        self.assertEqual(self.context(), [("user", "What is the latency budget?"), (self.ids[2], "Under 100 ms")])
        self.answer(2, "Actual reply")
        host = await self.sent_turn(4, 0)
        self.assertIn("Actual reply", host)
        for turn in (prompt, host):
            self.assertIn("First opinion", turn)
            self.assertIn("Please consider latency", turn)
            self.assertIn("What is the latency budget?", turn)
            self.assertIn("Under 100 ms", turn)
            self.assertNotIn("Earlier private", turn)
            self.assertNotIn("Other member", turn)
            self.assertNotIn("Other task", turn)
        self.assertEqual([m["text"] for m in self.current()["messages"] if not m.get("context")],
                         ["First opinion", "Please consider latency", "Actual reply"])

    async def test_stopped_turn_collects_verified_late_reply_once_after_restart(self):
        await self.start(rounds=0)
        await self.sent_turn(1, 1)
        stopped = await self.control("stop")
        self.assertTrue(stopped["can_resume"])
        self.assertNotIn("marker", stopped)
        self.answer(1, "Late but verified answer")
        self.logs[1].append(dict(role="user", text="Different question"))
        self.answer(1, "Unrelated answer")
        self.restart()
        await self.poll(2)
        self.assertFalse(self.current()["messages"])
        await self.control("resume")
        host = await self.sent_turn(2, 0)
        self.assertIn("Late but verified answer", host)
        self.assertNotIn("Unrelated answer", host)
        self.assertEqual([m["text"] for m in self.current()["messages"]], ["Late but verified answer"])
        # A resume only authorizes recovery of the interrupted turn, never future ones.
        self.logs[0].append(dict(role="user", text="Interrupt the next turn"))
        self.answer(0, "Other conversation")
        await self.poll(4)
        self.assertEqual(self.current()["state"], "blocked")
        self.assertFalse(self.context())
        self.assertEqual(len(self.sent), 2)

    async def test_resuming_while_original_speaker_is_busy_waits_for_the_same_turn(self):
        await self.start(rounds=0)
        await self.sent_turn(1, 1)
        self.state[1] = "busy"
        await self.control("stop")
        await self.control("resume")
        await self.poll(4)
        self.assertEqual(len(self.sent), 1)
        self.answer(1, "Original response")
        self.assertIn("Original response", await self.sent_turn(2, 0))

    async def test_interrupted_turn_shares_verified_questions_and_answers_only_once(self):
        await self.start(rounds=0)
        first = await self.sent_turn(1, 1)
        self.logs[1].append(dict(role="assistant", phase="commentary", text="Partial opinion"))
        self.logs[1].extend([dict(role="user", text="What about eviction?"),
                             dict(role="assistant", phase="commentary", text="Working draft"),
                             dict(role="tool", text="Internal tool result")])
        self.answer(1, "Use LRU")
        await self.poll(2)
        self.assertEqual(self.current()["state"], "blocked")
        self.assertFalse(self.context())
        self.logs[1].append(dict(role="user", text="What capacity?\n\n" + task_context_hint(self.tid)))
        self.answer(1, "2000 entries")
        peer = f"[AIHub question q123456789abc · {self.tid} · @test → @codex]\nPeer request"
        self.logs[1].append(dict(role="user", text=peer))
        self.answer(1, "Peer reply")
        self.restart()
        await self.control("resume")
        second = await self.sent_turn(2, 1)
        self.assertNotEqual(second.splitlines()[0], first.splitlines()[0])
        self.restart()
        self.answer(1, "Round table answer")
        host = await self.sent_turn(3, 0)
        self.assertEqual(self.context(), [("user", "What about eviction?"), (self.ids[1], "Use LRU"),
                                          ("user", "What capacity?"), (self.ids[1], "2000 entries")])
        for turn in (second, host):
            for _, text in self.context():
                self.assertEqual(turn.count(text), 1)
            for text in ("Partial opinion", "Working draft", "Internal tool result", "Peer request", "Peer reply"):
                self.assertNotIn(text, turn)
        self.assertIn("Round table answer", host)

    async def test_interrupted_upload_shared_without_exposing_session_bound_local_paths(self):
        conn = self.hub.nodes["mac"]
        conn.info["discussion_files"] = True
        uploads = self.hub.chat_uploads
        ident, data = "a" * 32, b"\x89PNG\r\n\x1a\n"
        uploads.start(ident, "diagram.png", len(data))
        uploads.append(ident, 0, data)
        image = uploads.reference(ident)
        path = str(self.hub.root / image["rel"])
        original = str(self.data / "not-shared.txt")
        await self.start(rounds=0)
        await self.sent_turn(1, 1)
        self.logs[1].append(dict(role="user", text=attachment_message("Look at the diagram", [path])))
        self.answer(1, "First observation")
        self.logs[1].append(dict(role="user", text=attachment_message("Local note", [original], originals=True)))
        self.answer(1, "Second observation")
        await self.poll(2)
        await self.control("resume")
        self.restart()
        with patch.object(conn, "call", wraps=conn.call) as rpc:
            await self.sent_turn(2, 1)
            self.answer(1, "Shared observation")
            await self.sent_turn(3, 0)
            calls = [c.kwargs for c in rpc.await_args_list if c.args[0] == "relay_send"]
        question = next(m for m in self.current()["messages"] if m["text"] == "Look at the diagram")
        self.assertEqual([f["rel"] for f in question["attachments"]], [image["rel"]])
        self.assertEqual([f["rel"] for f in calls[-1]["files"]], [image["rel"]])
        self.assertNotIn(original, str(calls))
        self.assertNotIn(str(self.data), str(self.current()))

    async def test_finished_discussion_resumes_for_a_new_round_without_replacing_history(self):
        first = await self.start(rounds=1)
        await self.sent_turn(1, 1)
        self.answer(1, "Guest idea")
        await self.sent_turn(2, 0)
        self.answer(0, "Round one summary")
        await self.poll(4)
        ended = self.current()
        self.assertEqual(ended["state"], "finished")
        self.assertTrue(ended["can_resume"])
        self.logs[0].append(dict(role="user", text="Follow-up after the summary"))
        self.answer(0, "Private conclusion")
        results = await asyncio.gather(self.control("resume"), self.control("resume"), return_exceptions=True)
        self.assertTrue(all(isinstance(r, (dict, Refused, TaskChatConflict)) for r in results), results)
        await asyncio.gather(self.poll(2), self.poll(2))
        resumed = self.current()
        self.assertEqual((resumed["id"], resumed["round"], resumed["state"]), (first["id"], 2, "active"))
        self.assertEqual(resumed["messages"], ended["messages"])
        prompt = await self.sent_turn(3, 1)
        self.assertIn("Round one summary", prompt)
        self.assertNotIn("Private conclusion", prompt)
        self.assertEqual([i for i, _ in self.sent], [1, 0, 1])

    async def test_stale_or_relinked_members_and_disabled_sharing_cannot_resume(self):
        first = await self.start()
        await self.control("stop")
        second = await self.start(topic="Other topic")
        await self.control("stop")
        args = dict(action="resume", id=second["id"])
        with self.assertRaises((Refused, TaskChatConflict)):
            await self.control("resume", id=first["id"])
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        with self.assertRaises((Refused, TaskChatConflict)):
            await self.discussions.action(self.tid, args)
        changed = dict(self.rows[1], relay_link="changed")
        self.hub.tasks.update(self.tid, {"context_sharing": "on"}, task_chats=[self.rows[0], changed])
        with self.assertRaises((Refused, TaskChatConflict)):
            await self.discussions.action(self.tid, args)
        await self.poll(3)
        self.assertEqual(self.current()["state"], "stopped")
        self.assertFalse(self.sent or self.launches)

    async def test_verified_same_conversation_after_wake_uses_its_new_pane(self):
        original = await self.start()
        await self.control("stop")
        previous = self.rows[1]["session"]
        self.rows[1] = dict(self.rows[1], session="tmux:%11", previous_sessions=[previous])
        self.hub.tasks.update(self.tid, {}, task_chats=self.rows)
        await self.control("resume")
        conn = self.hub.nodes["mac"]
        with patch.object(conn, "call", wraps=conn.call) as rpc:
            await self.sent_turn(1, 1)
            sent, = [c.kwargs for c in rpc.await_args_list if c.args[0] == "relay_send"]
        self.assertEqual((sent["session"], sent["conversation"]), ("tmux:%11", self.rows[1]["binding"]))
        self.assertEqual(self.current()["id"], original["id"])
        self.assertFalse(self.launches)
