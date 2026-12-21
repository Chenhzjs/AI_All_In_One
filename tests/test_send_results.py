"""The hub must stop before waiting, reassigning or advancing an unconfirmed submission."""
import json
import unittest
from unittest.mock import AsyncMock

from aiohttp.web import HTTPBadGateway

if __package__:
    from . import test_mac_delegation as fixtures
else:
    import test_mac_delegation as fixtures


RECEIPT = "d4" * 16
REQUEST = dict(node="mac", session="tmux:%7", text="private assignment")


class SendResults(unittest.IsolatedAsyncioTestCase):
    invoke = fixtures.Delegation.invoke

    def setUp(self):
        fixtures.Delegation.setUp(self)
        self.hub.read.return_value.update(messages=[])
        self.hub.calls.wait = AsyncMock(return_value=dict(status="done", reply="answer"))
        self.hub.list_sessions = AsyncMock(return_value=[dict(id=REQUEST["session"], agent="codex")])

    async def test_unconfirmed_waiting_call_returns_receipt_without_waiting_or_leaking_text(self):
        for delivery, status in (("unknown", "unconfirmed"), ("not_attempted", "not_attempted")):
            self.hub.send.return_value = dict(ok=False, delivery=delivery, delivery_id=RECEIPT,
                                              error="private error", screen="private screen", reply="private reply")
            result = await self.invoke("ask_agent", **REQUEST)
            self.assertNotIn("private", str(result))
            payload = json.loads(result["content"][0]["text"])
            self.assertFalse(payload["ok"])
            self.assertEqual((payload["delivery"], payload["status"]), (delivery, status))
            self.assertEqual(payload["delivery_id"], RECEIPT)
            self.assertEqual(payload["session"], REQUEST["session"])
            if delivery == "unknown":
                self.assertIn("check_delivery", payload["note"])
            self.assertEqual(self.hub.calls.recent[0].status, status)
            self.assertFalse(self.hub.calls.active)
        self.hub.calls.wait.assert_not_awaited()
        self.assertEqual(self.hub.send.await_count, 2)

    async def test_legacy_success_and_valid_receipts_still_wait_for_the_reply(self):
        for sent, ident in ((None, None), ({"ok": True}, None), (dict(ok=True, delivery_id="private"), None),
                            (dict(ok=True, delivery_id=RECEIPT, text="private"), RECEIPT)):
            self.hub.send.return_value = sent
            reply = await self.hub.calls.ask(REQUEST, None)
            self.assertEqual(reply["reply"], "answer")
            self.assertEqual(reply.get("delivery_id"), ident)
            self.assertNotIn("private", str(reply))
        self.assertEqual(self.hub.calls.wait.await_count, 4)

    async def test_empty_or_unsafe_message_never_reaches_the_terminal(self):
        for tool, wait in (("ask_agent", True), ("ask_agent", False), ("send_to_session", False)):
            for text in ("", " \t\n", None, "a\rb", "a\x1b[A", "\x00", "\x9b31m", "a\u202eb"):
                result = await self.invoke(tool, **dict(REQUEST, text=text, wait=wait))
                self.assertTrue(result["isError"])
        self.hub.read.assert_not_awaited()
        self.hub.send.assert_not_awaited()
        self.hub.calls.wait.assert_not_awaited()
        await self.invoke("ask_agent", **dict(REQUEST, text="第一行\r\n\tsecond", wait=False))
        self.hub.send.assert_awaited_once_with("mac", REQUEST["session"], "第一行\n\tsecond")

    async def test_runner_never_starts_waiting_for_an_unconfirmed_or_refused_run(self):
        for delivery in ("unknown", "not_attempted"):
            tid = self.hub.tasks.create(dict(title="Run task", status="in_progress"))["id"]
            self.hub.send.return_value = dict(ok=False, delivery=delivery)
            await self.hub.runner._run(tid, "mac", REQUEST["session"], "", REQUEST["text"], "", criteria=())
            task = self.hub.tasks.get(tid)
            self.assertEqual(task["status"], "in_progress")
            self.assertEqual(task["result"], "failed" if delivery == "not_attempted" else "")
            self.assertNotIn(tid, self.hub.runner.phase)
        self.hub.list_sessions.assert_not_awaited()
        self.hub.calls.wait.assert_not_awaited()

    async def test_only_confirmed_non_attempt_allows_the_user_to_submit_a_continuation_again(self):
        for delivery in ("unknown", "not_attempted"):
            for rpc_error in (False, True):
                tid = self.hub.tasks.create(dict(title="Paused task", status="in_progress"))["id"]
                state = dict(id="prompt", state="continuation_uncertain", resume_id="resume", call_id="c1",
                             session=REQUEST["session"], node="mac", mode="send", verify="review")
                self.hub.tasks.update(tid, {}, human_action=state)
                result = dict(ok=False, delivery=delivery)
                self.hub.send.return_value = result
                self.hub.send.side_effect = (HTTPBadGateway(text=json.dumps(result), content_type="application/json")
                                             if rpc_error else None)
                if rpc_error and delivery == "unknown":
                    with self.assertLogs("aihub.runner", level="WARNING"):
                        await self.hub.runner._resume(tid, state)
                else:
                    await self.hub.runner._resume(tid, state)
                task = self.hub.tasks.get(tid)
                self.assertEqual(task["human_action"]["state"],
                                 "waiting_user" if delivery == "not_attempted" else "continuation_uncertain")
                self.assertEqual(task["result"], "")
                self.assertFalse(self.hub.calls.active)
        self.hub.calls.wait.assert_not_awaited()

    async def test_confirmed_continuation_is_never_resent(self):
        self.hub.read.return_value["messages"] = [dict(role="user", text="[AIHub continuation abc]\n\nContinue")]
        result = await self.hub.calls.continue_task("mac", REQUEST["session"], "c1", "Continue", 30, resume_id="abc")
        self.assertEqual(result["reply"], "answer")
        self.hub.send.assert_not_awaited()

    async def test_handoff_only_changes_the_assignee_after_submission(self):
        original = self.hub.tasks.create(dict(title="Transfer", assignee_node="mac", assignee_session="tmux:%4"))
        args = dict(src_node="mac", src_session="tmux:%4", dst_node="mac", dst_session=REQUEST["session"],
                    task=original["id"])
        bad = await self.invoke("handoff", **args, note="note\x1b")
        self.assertTrue(bad["isError"])
        self.hub.send.assert_not_awaited()
        for delivery in ("unknown", "not_attempted"):
            self.hub.send.return_value = dict(ok=False, delivery=delivery, delivery_id=RECEIPT, text="private")
            result = await self.invoke("handoff", **args)
            self.assertTrue(result["isError"])
            body = json.loads(result["content"][0]["text"])
            self.assertEqual(body["delivery"], delivery)
            self.assertEqual(body["delivery_id"], RECEIPT)
            self.assertNotIn("private", str(body))
            self.assertTrue((self.hub.root / body["handoff"]).exists())
            self.assertEqual(self.hub.tasks.get(original["id"]), original)
        self.hub.send.return_value = dict(ok=True, delivery_id=RECEIPT)
        result = await self.invoke("handoff", **args)
        self.assertEqual(json.loads(result["content"][0]["text"])["delivery_id"], RECEIPT)
        self.assertEqual(self.hub.tasks.get(original["id"])["assignee_session"], REQUEST["session"])
