"""Mac MCP receipt integration with synthetic node, transcripts and task workspace."""
import asyncio
import json
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aihub import relay_send, tmux, transcripts
from aihub.local_mac import MacHub, MacNode, local_mcp

if __package__:
    from . import test_collaboration as fixtures
else:
    import test_collaboration as fixtures


QUESTION, REPLY = "a1" * 16, "b2" * 16
DIRECT = dict(node="mac", session="tmux:%9", text="private assignment", wait=False)
RECIPIENT = "tmux:%1"
LEGACY = dict(node="mac", session="delivery:" + QUESTION, text="recover", wait=False)


def receipt(ident, delivered=False):
    return dict(delivery_id=ident, ok=delivered, delivery="delivered" if delivered else "unknown")


class CheckDelivery(unittest.IsolatedAsyncioTestCase):
    turn = fixtures.CollaborationTest.turn

    def setUp(self):
        fixtures.CollaborationTest.setUp(self)
        self.conn = self.hub.nodes["mac"]
        self.conn.info.update(delivery_receipts=True, workspace=str(self.hub.root))
        self.result = receipt(QUESTION)
        self.direct, self.checks, self.receipts = [], [], {}

    async def invoke(self, name="ask_agent", args=None, error=False):
        result = await fixtures.CollaborationTest.invoke(self, name, args, error)
        if error and name != "handoff":
            self.assertTrue(result["content"][0]["text"].startswith("Refused:"), result)
        return result

    async def rpc(self, method, **kw):
        if method == "list_sessions":
            pages = [await self.rpc("read", session=row["session"]) for row in self.rows]
            sessions = [dict(p["session"], transcript=p["transcript"]) for p in pages]
            return sessions + [dict(kind="tmux", id=DIRECT["session"], agent="codex", state="idle")]
        if method == "read" and kw["session"] == DIRECT["session"]:
            return dict(state="idle", messages=[], session=dict(id=kw["session"], agent="codex", kind="tmux"))
        if method == "send_verified":
            self.direct.append((kw["session"], kw["text"]))
            return self.result
        if method == "check_delivery":
            ident, recover = kw["delivery_id"], kw["recover"]
            self.checks.append((ident, recover))
            if self.sent and recover:
                self.assertTrue(self.hub.task_chats.reserves("mac", RECIPIENT))
            return self.receipts.get(ident, receipt(ident))
        return await fixtures.CollaborationTest.rpc(self, method, **kw)

    async def check(self, recover=False, *, error=False):
        return await self.invoke("check_delivery", dict(delivery_id=QUESTION, recover=recover), error=error)

    async def test_tool_advertised_only_to_local_clients_with_read_and_send(self):
        policy = self.ctx["policy"]
        for overrides, visible in (({}, True), (dict(node="mac"), False),
                                   (dict(policy=replace(policy, allow={"send"})), False),
                                   (dict(policy=replace(policy, allow={"read"})), False),
                                   (dict(policy=replace(policy, nodes=["other"])), False)):
            result = await self.hub.mcp_one(dict(id=1, method="tools/list"), {**self.ctx, **overrides})
            names = [tool["name"] for tool in result["result"]["tools"]]
            self.assertEqual("check_delivery" in names, visible)

    async def test_direct_notification_and_legacy_client_never_paste_again(self):
        self.assertEqual(await self.invoke(args=DIRECT), receipt(QUESTION))
        self.assertEqual(await self.check(), receipt(QUESTION))
        self.assertEqual(await self.invoke(args=dict(LEGACY, text="check")), receipt(QUESTION))
        self.receipts[QUESTION] = receipt(QUESTION, True)
        self.assertEqual(await self.invoke(args=LEGACY), receipt(QUESTION, True))
        self.assertEqual(self.checks, [(QUESTION, False), (QUESTION, False), (QUESTION, True)])
        self.assertEqual(self.direct, [(DIRECT["session"], DIRECT["text"])])

    async def test_waiting_call_on_uncertainty_stops_and_returns_a_usable_receipt(self):
        with patch.object(self.hub.calls, "wait") as wait:
            result = await self.invoke(args=dict(DIRECT, wait=True))
            wait.assert_not_awaited()
        self.assertEqual((result["status"], result["delivery_id"]), ("unconfirmed", QUESTION))
        self.assertFalse(self.hub.calls.active)
        self.assertEqual(await self.check(True), receipt(QUESTION))
        self.assertEqual(self.checks, [(QUESTION, True)])
        self.assertEqual(len(self.direct), 1)

    async def test_waiting_call_and_send_to_session_keep_their_own_receipts(self):
        self.result = receipt(QUESTION, True)
        with patch.object(self.hub.calls, "wait", return_value=dict(status="done", reply="done")):
            result = await self.invoke(args=dict(DIRECT, wait=True))
        self.assertEqual((result["reply"], result["delivery_id"]), ("done", QUESTION))
        self.result = receipt(REPLY)
        self.assertEqual(await self.invoke("send_to_session", DIRECT), self.result)
        self.receipts[QUESTION] = receipt(QUESTION, True)
        self.assertEqual(await self.check(), self.receipts[QUESTION])
        self.assertEqual(await self.invoke("check_delivery", dict(delivery_id=REPLY)), self.result)
        self.assertEqual(self.checks, [(QUESTION, False), (REPLY, False)])

    async def test_handoff_error_keeps_checkable_receipt(self):
        with patch.dict(self.ctx, caller="mac/tmux:%0"):
            result = await self.invoke("handoff", dict(src_node="mac", src_session="tmux:%0",
                                                      dst_node="mac", dst_session=RECIPIENT), error=True)
            self.assertEqual(json.loads(result["content"][0]["text"])["delivery_id"], QUESTION)
            self.assertEqual(await self.check(), receipt(QUESTION))
        self.assertEqual(self.checks, [(QUESTION, False)])

    async def test_receipt_scoped_to_the_original_local_client_and_connection(self):
        await self.invoke(args=DIRECT)
        policy = self.ctx["policy"]
        for overrides in (dict(caller="other"), dict(node="mac"), dict(policy=replace(policy)),
                          dict(policy=replace(policy, allow={"read"})), dict(policy=replace(policy, allow={"send"})),
                          dict(policy=replace(policy, nodes=["remote"]))):
            with patch.dict(self.ctx, overrides):
                await self.check(True, error=True)
                await self.invoke(args=LEGACY, error=True)
        with patch.dict(self.hub.nodes, mac=SimpleNamespace(**vars(self.conn))):
            await self.check(True, error=True)
        self.assertFalse(self.checks)

    async def test_forged_or_expired_id_and_malformed_requests_do_not_reach_node(self):
        await self.invoke(args=DIRECT)
        for changes in (dict(wait=True), dict(node="remote"), dict(text="Enter"), dict(call_id="c1")):
            await self.invoke(args=dict(LEGACY, **changes), error=True)
        for changes in (dict(delivery_id=None), dict(recover="true"), dict(session="tmux:%0")):
            await self.invoke("check_delivery", {"delivery_id": QUESTION, **changes}, error=True)
        self.hub._receipts.clear()
        for ident in (REPLY, QUESTION):
            result = await self.invoke("check_delivery", dict(delivery_id=ident, recover=True))
            self.assertEqual(result["delivery"], "expired")
            self.assertFalse(result["can_recover"])
        self.assertFalse(self.checks)
        self.assertEqual(len(self.direct), 1)

    async def test_direct_check_rejects_wrong_receipt_and_recovery_during_other_work(self):
        await self.invoke(args=DIRECT)
        self.receipts[QUESTION] = receipt(REPLY, True)
        await self.check(error=True)
        key = "mac", DIRECT["session"]
        with patch.dict(self.hub.task_chats._sending, {key: self.tid}):
            await self.check(True, error=True)
        with patch.dict(self.hub.calls.active, c1=SimpleNamespace(target=key)):
            await self.check(True, error=True)
        self.assertEqual(self.checks, [(QUESTION, False)])

    async def pending(self):
        result = await self.invoke()
        self.assertEqual((result["status"], result["delivery_id"]), ("uncertain", QUESTION))
        self.assertEqual(len(self.sent), 1)
        return self.relay.items[0]

    async def test_question_then_reply_confirmed_late_only_by_matching_receipts(self):
        x = await self.pending()
        self.receipts[QUESTION] = receipt(REPLY, True)
        await self.check(True, error=True)
        self.assertEqual(x["status"], "uncertain")
        self.assertFalse(self.hub.task_chats.reserves("mac", RECIPIENT))
        self.receipts[QUESTION] = receipt(QUESTION, True)
        self.assertEqual((await self.check(True))["exchange_status"], "waiting")
        self.assertEqual(x["status"], "waiting")
        self.assertNotIn(x["id"], self.relay.checks)
        self.logs[1].extend([dict(role="user", text=self.sent[0][1]),
                             dict(role="assistant", text="private answer", phase="final_answer")])
        self.result = receipt(REPLY)
        for _ in range(2):
            await self.relay.advance(x)
        self.assertEqual((x["direction"], x["status"]), ("reply", "uncertain"))
        self.assertEqual((await self.invoke(args=LEGACY))["exchange_status"], "uncertain")
        self.assertEqual(self.checks[-1], (QUESTION, False))
        self.receipts[REPLY] = receipt(REPLY, True)
        await self.relay.advance(x)
        self.assertEqual(x["status"], "delivered")
        self.assertEqual(self.checks[-1], (REPLY, False))
        self.assertEqual([row for row, _ in self.sent], [1, 0])
        for public in (self.relay.file.read_text(), self.hub.tasks.locate(self.tid).read_text(),
                       str(self.relay.view(self.task))):
            for private in (QUESTION, REPLY, self.question["text"], "private answer"):
                self.assertNotIn(private, public)

    async def test_worker_is_read_only_then_cancellation_blocks_recovery(self):
        x = await self.pending()
        await self.relay.advance(x)
        self.assertEqual(x["status"], "uncertain")
        self.receipts[QUESTION] = receipt(QUESTION, True)
        await self.relay.advance(x)
        self.assertEqual(x["status"], "waiting")
        self.relay.cancel(self.tid, x["id"])
        await self.check(True, error=True)
        await self.relay.advance(x)
        self.assertEqual(x["status"], "cancelled")
        self.assertEqual(self.checks, [(QUESTION, False), (QUESTION, False)])
        self.assertEqual(len(self.sent), 1)

    async def test_dismissal_or_chat_change_blocks_recovery(self):
        x = await self.pending()
        moved = [self.rows[0], dict(self.rows[1], session="tmux:%9"), self.rows[2]]
        self.hub.tasks.update(self.tid, {}, task_chats=moved)
        await self.check(True, error=True)
        self.hub.tasks.update(self.tid, {}, task_chats=self.rows)
        self.logs[0].append(dict(role="user", text="[AIHub call c2] Another task"))
        await self.check(True, error=True)
        self.logs[0].pop()
        self.relay.dismiss(self.tid, [x["id"]])
        await self.check(True, error=True)
        await self.relay.advance(x)
        self.assertFalse(self.checks)
        self.assertEqual(len(self.sent), 1)

    async def test_busy_recipient_and_expired_watch_never_trigger_an_enter(self):
        x = await self.pending()
        with patch.dict(self.hub.task_chats._sending, {("mac", RECIPIENT): self.tid}):
            await self.check(True, error=True)
        ticket = self.relay.checks[x["id"]]
        self.relay.checks[x["id"]] = (*ticket[:3], 0)
        await self.relay.advance(x)
        self.assertNotIn(x["id"], self.relay.checks)
        self.assertFalse(self.checks)
        await self.check(True)
        self.assertEqual(self.checks, [(QUESTION, False)])
        self.assertEqual(x["status"], "uncertain")

    async def test_overlapping_recovery_cannot_overwrite_a_late_confirmation(self):
        x = await self.pending()

        async def delayed(method, **kw):
            result = await self.rpc(method, **kw)
            if method == "check_delivery" and kw["recover"] and len(self.checks) == 1:
                await self.invoke(args=LEGACY, error=True)
                self.receipts[QUESTION] = receipt(QUESTION, True)
                await self.relay.advance(x)
            return result

        with patch.object(self.conn, "call", side_effect=delayed):
            await self.check(True)
        self.assertEqual(x["status"], "waiting")
        self.assertEqual(self.checks, [(QUESTION, True), (QUESTION, False)])
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.hub.task_chats.reserves("mac", RECIPIENT))

    async def test_restart_does_not_restore_a_recovery_capability(self):
        await self.pending()
        cfg = dict(workspace=str(self.hub.root), token="web", task_collaboration=True,
                   mcp=local_mcp("cli", {"agent_delegation": True}))
        self.hub = MacHub(cfg, self.data)
        self.ctx = dict(policy=self.hub.calls.policies["cli"])
        self.hub.nodes["mac"] = self.conn
        self.assertEqual((await self.check(True))["delivery"], "expired")
        relay = self.hub.collaboration
        x = relay.items[0]
        await relay.advance(x)
        self.assertEqual(x["status"], "uncertain")
        self.assertFalse(self.checks)
        self.assertEqual(len(self.sent), 1)


class MacReceiptRoute(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.node = MacNode.__new__(MacNode)
        self.node._conversation_open = asyncio.Lock()
        self.node.rpc_send = AsyncMock(return_value=dict(ok=True))
        self.node.rpc_relay_send = AsyncMock(return_value=receipt(QUESTION))

    async def test_native_agents_use_the_verified_conversation(self):
        for agent in ("codex", "claude", "agy"):
            conversation = agent + ":01234567-1234-1234-1234-012345678901"
            meta = dict(agent=agent, conversation=conversation)
            pane = dict(meta, transcript="/mock/agent")
            with patch.object(tmux, "pane_info", return_value=pane) as info, \
                    patch.object(transcripts, "conversation_from_path", return_value=meta) as read:
                result = await self.node.rpc_send_verified("tmux:%1", "message")
                self.assertEqual(result, receipt(QUESTION))
                info.assert_awaited_once_with("%1")
                read.assert_called_once_with(pane["transcript"])
                self.node.rpc_relay_send.assert_awaited_once_with("tmux:%1", conversation, "message")
                self.node.rpc_relay_send.reset_mock()
        self.node.rpc_send.assert_not_awaited()

    async def test_unbound_or_changed_native_chat_does_not_fall_back_to_paste(self):
        meta = dict(agent="codex", conversation="codex:original")
        for pane in ({}, dict(agent="zsh", is_agent=False), dict(agent="bash"), dict(agent="zsh", is_agent=True),
                     dict(meta, is_agent=False, transcript="fake"),
                     dict(meta), dict(meta, transcript="fake", conversation="codex:different"),
                     dict(meta, transcript="fake", agent="claude")):
            with patch.object(tmux, "pane_info", return_value=pane), \
                    patch.object(transcripts, "conversation_from_path", return_value=meta):
                result = await self.node.rpc_send_verified("tmux:%1", "message")
                self.assertEqual(result["delivery"], "not_attempted")
        self.node.rpc_send.assert_not_awaited()
        self.node.rpc_relay_send.assert_not_awaited()

    async def test_only_explicit_recovery_takes_the_conversation_lock(self):
        async def inspect(node, ident, recover=False):
            self.assertIs(node, self.node)
            self.assertEqual(node._conversation_open.locked(), recover)
            return receipt(ident)

        with patch.object(relay_send, "check", side_effect=inspect) as check:
            for ident, recover in ((None, True), ("tmux:%1", True), (QUESTION, 1)):
                with self.assertRaises(ValueError):
                    await self.node.rpc_check_delivery(ident, recover)
            check.assert_not_awaited()
            await self.node.rpc_check_delivery(QUESTION)
            check.assert_awaited_once_with(self.node, QUESTION)
            await self.node.rpc_check_delivery(QUESTION, recover=True)
            check.assert_awaited_with(self.node, QUESTION, recover=True)
            self.assertFalse(self.node._conversation_open.locked())
