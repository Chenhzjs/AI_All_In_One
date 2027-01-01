"""Synthetic local task members only. No agent process or real project is used."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aihub.calls import Calls, Refused, _isolated_reply, check_isolated_text
from aihub.collaboration import Collaboration, _address, collaboration_note


class IsolatedRelayTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        uid = "01234567-1234-1234-1234-012345678900"
        self.sender, self.recipient = [
            dict(id=name, label=name, handle="@" + name, agent=name, node="mac",
                 session=name, kind="tmux", binding=name + ":" + uid)
            for name in ("codex", "claude")]
        self.recipient["isolation_id"] = "a" * 32
        self.members = [self.sender, self.recipient]
        self.task = dict(id="T-0017", status="doing", created=1, task_chats=self.members, project="test")
        self.source = _address(self.task, "@codex", [self.recipient])
        self.logs = {"codex": [dict(role="user", text="Ask. Return address " + self.source + ".")], "claude": []}
        self.sent = []

        async def rpc(method, **kw):
            self.assertEqual(method, "relay_send")
            self.sent.append(kw["text"])
            self.logs[kw["session"]].append(dict(role="user", text=kw["text"]))
            return {"ok": True}

        async def snapshot(row, *args, **kw):
            log = f"/mock/rollout-date-{uid}.jsonl" if row["agent"] == "codex" else f"/mock/{uid}.jsonl"
            return {"state": "idle", "messages": self.logs[row["session"]], "transcript": log,
                    "session": dict(row, id=row["session"])}

        conn = SimpleNamespace(info=dict(relay_send=True), call=rpc)
        chats = SimpleNamespace(_require_sharing=lambda tid: self.task,
                                participants=AsyncMock(return_value=self.members),
                                _member=AsyncMock(side_effect=lambda tid, id: next(r for r in self.members if r["id"] == id)),
                                _live=AsyncMock(return_value=(conn, "idle", "mock")), _snapshot=snapshot,
                                _busy=lambda row: False, reserves=lambda node, session: False, _sending={})
        self.hub = SimpleNamespace(task_chats=chats, root=self.data, nodes={"mac": conn},
                                   runner=SimpleNamespace(phase_for=lambda task: None), changed=lambda: None,
                                   send=AsyncMock(), read=AsyncMock(return_value={"state": "idle"}))
        self.hub.isolation = SimpleNamespace(
            identify=lambda node, session: dict(id="a" * 32, binding="claude:" + uid, task=self.task["id"])
            if session == "claude" else None,
            outgoing=lambda node, session, text, **kw: text)
        self.hub.calls = Calls(self.hub, {"token": "synthetic"})
        self.ctx = {"policy": SimpleNamespace(node_ok=lambda node: True, allow={"read", "send"})}
        self.relay = Collaboration(self.hub, self.data)
        self.question = dict(node="mac", session=self.source + ":@claude", text="Is schema.py ready?", wait=False)
        self.direct = dict(node="mac", session="claude", text="Is schema.py ready?")

    async def test_task_question_only_sends_plain_summary(self):
        await self.relay.ask(self.question, self.ctx)
        self.assertIn("Is schema.py ready?", self.sent[0])
        for private in ("Return address", "task_files", "ask_agent", "T-0017", "@codex", "task context"):
            self.assertNotIn(private, self.sent[0])
        self.assertEqual(collaboration_note(self.task, self.recipient, [self.sender]), "")
        self.logs["claude"].append(dict(role="assistant", text="Ready for review."))
        reopened = Collaboration(self.hub, self.data)
        item = reopened.items[0]
        await reopened.advance(item)
        await reopened.advance(item)
        self.assertEqual(item["status"], "delivered")
        self.assertIn("Ready for review.", self.sent[1])

    async def test_isolated_auto_reply_with_code_blocked_even_after_restart(self):
        await self.relay.ask(self.question, self.ctx)
        self.logs["claude"].append(dict(role="assistant", text="def code(): return 42"))
        reopened = Collaboration(self.hub, self.data)
        await reopened.advance(reopened.items[0])
        self.assertEqual(reopened.items[0]["status"], "blocked")
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn("return 42", reopened.file.read_text())

    async def test_task_question_checks_content_and_outgoing_permissions(self):
        for change in (dict(files=["schema.py"]), dict(context="implicit"),
                       dict(text="~~~py\nprint(42)\n~~~"), dict(text="x" * 2001),
                       dict(text="[AIHub task context: T-0017] instructions")):
            with self.assertRaises(Refused):
                await self.relay.ask(dict(self.question, **change), self.ctx)
        self.sender["isolation_id"] = "b" * 32
        with self.assertRaises(Refused):
            await self.relay.ask(self.question, self.ctx)
        with self.assertRaises(Refused):
            await self.relay.files(dict(source=self.source, paths=["schema.py"], action="claim"), self.ctx)
        self.assertEqual(self.sent, [])

    async def test_direct_call_has_no_caller_path_or_tool_advertisement(self):
        async def read(*args, **kw):
            if not self.hub.send.await_count:
                return {"state": "idle"}
            return dict(state="idle", screen="host private", messages=[
                dict(role="user", text=self.hub.send.await_args.kwargs["isolated_header"] + self.hub.send.await_args.args[2]),
                dict(role="assistant", text="hidden progress"),
                dict(role="assistant", text="Ready for review.")])
        self.hub.read.side_effect = read
        with patch("aihub.calls.asyncio.sleep", new=AsyncMock()):
            result = await self.hub.calls.ask(self.direct, ("mac", "/host/source/private"))
        sent = self.hub.send.await_args.kwargs["isolated_header"] + self.hub.send.await_args.args[2]
        self.assertNotIn("/host/source", sent)
        self.assertNotIn("ask_agent", sent)
        self.assertEqual(result["reply"], "Ready for review.")
        self.assertNotIn("screen", result)

    async def test_no_task_run_or_continuation_or_direct_attachment(self):
        calls = self.hub.calls
        with self.assertRaises(Refused):
            await calls.ask(self.direct, None, max_timeout=30, task_id="T-0017")
        with self.assertRaises(Refused):
            await calls.continue_task("mac", "claude", "c1", "full task", 15, resume_id="r")
        with self.assertRaises(Refused):
            await calls.ask(dict(self.direct, attachments=["sample.txt"]), None)
        with self.assertRaises(Refused):
            await calls.ask(dict(self.direct, session="codex"), ("mac", "claude"))
        self.hub.send.assert_not_awaited()

    def test_never_return_screen_code_or_later_turn(self):
        marker = "[AIHub call c1 "
        prompt = dict(role="user", text=marker + "isolated]")
        code = dict(role="assistant", text="~~~py\nprint(42)\n~~~")
        for messages in (None, [prompt, code], [prompt, dict(role="user", text="other"),
                                                dict(role="assistant", text="not this call")]):
            result = _isolated_reply(dict(state="idle", screen="host private", messages=messages), marker)
            self.assertEqual(result["reply"], "")
            self.assertNotIn("screen", result)
        for text in ("See /Users/example/file", "token='abc'", "See @schema.py", "x = 42"):
            with self.assertRaises(Refused):
                check_isolated_text(text)
