"""Return several task replies to working agents, with no actual terminals or credentials."""
import asyncio
import hashlib
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aihub.collaboration import Collaboration, TTL
from aihub.task_chats import TaskChatConflict

if __package__:
    from . import test_collaboration as fixtures
else:
    import test_collaboration as fixtures


class ParallelReplies(unittest.IsolatedAsyncioTestCase):
    invoke = fixtures.CollaborationTest.invoke
    turn = fixtures.CollaborationTest.turn
    ask = fixtures.CollaborationTest.ask

    def setUp(self):
        fixtures.CollaborationTest.setUp(self)
        self.conn = self.hub.nodes["mac"]
        self.conn.info.update(cli_followups=True, claude_followups=True, busy_replies=True, delivery_receipts=True)
        self.submissions = []
        self.receipts = {}
        self.queries = []
        self.confirmed = set()
        self.reject = False
        self.idle_reply = False

    async def rpc(self, method, **kw):
        await asyncio.sleep(0)
        if method == "check_delivery":
            self.assertFalse(kw["recover"])
            ident = kw["delivery_id"]
            self.queries.append(ident)
            if ident not in self.receipts:
                return dict(delivery_id=ident, delivery="expired", ok=False)
            ok = ident in self.confirmed
            return dict(delivery_id=ident, delivery="delivered" if ok else "queued", ok=ok)
        if method == "relay_send" and kw["text"].startswith("[AIHub reply "):
            target = int(kw["session"][-1])
            self.assertTrue(self.hub.task_chats.reserves("mac", kw["session"]))
            if self.state[target] == "busy":
                self.assertTrue(kw["queue_reply"])
                user = next(m for m in reversed(self.logs[target]) if m["role"] == "user")
                expected = hashlib.sha256(user["text"].replace("\r\n", "\n").strip().encode()).hexdigest()
                self.assertEqual(kw["user_digest"], expected)
                if self.reject:
                    return dict(ok=False, delivery="not_attempted")
                self.submissions.append(kw["text"])
                ident = f"ca11{len(self.submissions):028x}"
                self.receipts[ident] = kw["text"]
                return dict(delivery_id=ident, delivery="queued", ok=False)
            self.assertNotIn("queue_reply", kw)
            self.idle_reply = True
        return await fixtures.CollaborationTest.rpc(self, method, **kw)

    async def pair(self):
        first = await self.ask()
        await self.invoke(args={**self.question, "session": self.source + ":@agy"})
        second = self.relay.items[0]
        self.state[0] = "busy"
        self.logs[1].append(dict(role="assistant", text="Codex reviewed", phase="final_answer"))
        self.logs[2].append(dict(role="assistant", text="Gemini reviewed"))
        return first, second

    async def polls(self, n=2):
        for _ in range(n):
            await self.relay._poll()

    def reboot(self):
        self.hub.collaboration = self.relay = Collaboration(self.hub, self.data)
        return tuple(reversed(self.relay.items))

    def accept(self, i=1, target=0):
        ident = f"ca11{i:028x}"
        self.logs[target].append(dict(role="user", text=self.receipts[ident]))
        self.confirmed.add(ident)

    async def test_simultaneous_answers_use_fifo_and_one_unconfirmed_submission(self):
        first, second = await self.pair()
        await self.polls(5)
        self.assertEqual([first["status"], second["status"]], ["confirming", "queued"])
        self.assertIn("previous", second["detail"])
        self.assertEqual(len(self.submissions), 1)
        self.assertIn("Codex reviewed", self.submissions[0])
        self.assertIn("以用户最新要求为准", self.submissions[0])
        with self.assertRaises(TaskChatConflict):
            self.relay.cancel(self.tid, first["id"])
        self.accept()
        await self.polls()
        self.assertEqual([first["status"], second["status"]], ["delivered", "confirming"])
        self.assertEqual(len(self.submissions), 2)
        self.assertIn("Gemini reviewed", self.submissions[1])
        self.accept(2)
        await self.polls(4)
        self.assertEqual(second["status"], "delivered")
        self.assertEqual(len(self.submissions), 2)
        self.assertEqual(self.state[0], "busy")
        self.assertFalse(self.idle_reply)
        for saved in (self.relay.file.read_text(), json.dumps(self.relay.view(self.task))):
            for secret in (*self.receipts, "Codex reviewed", "Gemini reviewed", "secret-123"):
                self.assertNotIn(secret, saved)

    async def test_later_question_can_be_ready_first_and_remain_first_after_restart(self):
        first, second = await self.pair()
        self.logs[1][-1]["phase"] = "commentary"
        self.state[0] = "attention"
        await self.polls()
        self.logs[1][-1]["phase"] = "final_answer"
        await self.polls()
        self.assertLess(second["queue_seq"], first["queue_seq"])
        first, second = self.reboot()
        self.state[0] = "busy"
        await self.polls(3)
        self.assertEqual([first["status"], second["status"]], ["queued", "confirming"])
        self.assertEqual(len(self.submissions), 1)
        self.assertIn("Gemini reviewed", self.submissions[0])
        self.relay.cancel(self.tid, first["id"])
        self.accept()
        await self.polls()
        self.assertEqual([first["status"], second["status"]], ["cancelled", "delivered"])
        self.assertEqual(len(self.submissions), 1)

    async def test_legacy_manual_retries_keep_retry_order_not_question_order(self):
        first, second = await self.pair()
        self.state[0] = "attention"
        await self.polls()
        for x in (first, second):
            x.pop("queue_seq")
            x["attempt"] = 1
            x["created"] -= TTL
        second["updated"] -= 3
        for x in (first, second):
            x["retry_at"] = x["updated"]
        self.relay._save()
        first, second = self.reboot()
        self.state[0] = "busy"
        await self.polls(3)
        self.assertLess(second["queue_seq"], first["queue_seq"])
        self.assertEqual([first["status"], second["status"]], ["queued", "confirming"])
        self.assertEqual(len(self.submissions), 1)
        self.assertIn("Gemini reviewed", self.submissions[0])

    async def test_restart_only_observes_exact_reply_and_releases_next(self):
        await self.pair()
        await self.polls()
        first, second = self.reboot()
        self.logs[0].append(dict(role="assistant", text=self.submissions[0]))
        self.logs[0].append(dict(role="user", text=self.submissions[0] + " extra text"))
        await self.polls(3)
        self.assertEqual(first["status"], "confirming")
        self.assertEqual(len(self.submissions), 1)
        self.logs[0].pop()
        self.accept()
        await self.polls()
        self.assertEqual([first["status"], second["status"]], ["delivered", "confirming"])
        self.assertEqual(len(self.submissions), 2)
        # Simulate a crash after the native keystroke but before the RPC returned.
        self.relay._set(second, "delivering")
        first, second = self.reboot()
        self.assertEqual(second["status"], "confirming")
        self.accept(2)
        await self.polls()
        self.assertEqual(second["status"], "delivered")
        self.assertEqual(len(self.submissions), 2)

    async def test_restart_verifies_merged_gemini_reply_without_another_send(self):
        self.conn.info["mcp_tools"] = {"agy": 1}
        await self.invoke(args=dict(self.question, session=self.turn(2) + ":@claude"))
        self.logs[0].append(dict(role="assistant", text="Reviewed.\n" * 20))
        self.state[2] = "busy"
        await self.polls()
        reply, = self.submissions
        self.assertIn("msg:", reply)
        item, = self.reboot()
        self.assertEqual(item["status"], "confirming")
        self.logs[2].append(dict(role="user", text=reply + "\n请核对一项补充要求。"))
        await self.polls(3)
        self.assertEqual(item["status"], "delivered")
        self.assertEqual(self.submissions, [reply])

    async def test_confirm_timeout_is_an_issue_never_a_retry(self):
        first, second = await self.pair()
        await self.polls()
        self.relay.cancel(self.tid, second["id"])
        first["submitted_at"] -= TTL
        await self.polls(3)
        self.assertEqual(first["status"], "uncertain")
        self.assertNotIn(first["id"], self.relay.checks)
        self.assertFalse((await self.relay.detail(self.tid, first["id"]))["can_retry"])
        self.assertEqual(len(self.submissions), 1)

    async def test_definite_pre_paste_refusal_can_fall_back_to_idle(self):
        first, second = await self.pair()
        self.reject = True
        await self.polls(4)
        self.assertFalse(self.submissions)
        self.assertNotIn("busy_digest", first)
        self.assertEqual(first["status"], "queued")
        self.assertLess(first["queue_seq"], second["queue_seq"])
        self.state[0] = "idle"
        self.reject = False
        await self.polls(3)
        self.assertEqual([first["status"], second["status"]], ["delivered", "delivered"])
        self.assertEqual([i for i, _ in self.sent], [1, 2, 0, 0])
        self.assertIn("Codex reviewed", self.sent[2][1])
        self.assertIn("Gemini reviewed", self.sent[3][1])

    async def test_busy_codex_and_gemini_require_capable_unreserved_same_chat(self):
        for i in (1, 2):
            source = self.turn(i)
            await self.invoke(args={**self.question, "session": source + ":@claude"})
            x = self.relay.items[0]
            self.logs[0].append(dict(role="assistant", text="Reviewed"))
            self.state[i] = "busy"
            target = ("mac", self.rows[i]["session"])
            with patch.dict(self.conn.info, busy_replies=False):
                await self.polls()
            with patch.dict(self.hub.calls.active, remote=SimpleNamespace(target=target)):
                await self.polls()
            with patch.object(self.hub.runner, "phase_for", return_value="running"):
                await self.polls()
            with patch.object(self.hub.runner, "paused_target", return_value=True):
                await self.polls()
            self.assertEqual(x["status"], "queued")
            await self.polls()
            self.assertEqual(x["status"], "confirming")
            self.accept(i, target=i)
            await self.polls()
            self.assertEqual(x["status"], "delivered")
            self.state[i] = "idle"
        self.assertEqual(len(self.submissions), 2)

    async def test_busy_sender_switching_task_after_first_receipt_blocks_next(self):
        first, second = await self.pair()
        await self.polls()
        self.accept()
        self.logs[0].append(dict(role="user", text="[AIHub task context: T-9999]"))
        await self.polls()
        self.assertEqual([first["status"], second["status"]], ["delivered", "blocked"])
        self.assertEqual(len(self.submissions), 1)

    async def test_overlapping_worker_polls_cannot_submit_twice(self):
        first, second = await self.pair()
        await self.polls(1)
        await asyncio.gather(*(self.relay._poll() for _ in range(4)))
        self.assertEqual(len(self.submissions), 1)
        self.assertEqual([first["status"], second["status"]], ["confirming", "queued"])
        self.accept()
        await asyncio.gather(*(self.relay._poll() for _ in range(4)))
        self.assertEqual(len(self.submissions), 2)
        self.assertEqual(second["status"], "confirming")
