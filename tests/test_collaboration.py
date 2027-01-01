"""Synthetic MacHub, no real terminals, calls, profiles or workspace."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aihub import tasks, transcripts
from aihub.calls import Refused
from aihub.collaboration import Collaboration, TTL
from aihub.local_mac import MacHub, local_mcp
from aihub.task_chats import TaskChatConflict


class CollaborationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cfg = dict(workspace=str(self.data / "workspace"), token="web", task_collaboration=True,
                   mcp=local_mcp("cli", {"agent_delegation": True}))
        self.hub = MacHub(cfg, self.data)
        tasks.create_project(self.hub.root, "demo")
        self.ctx = {"policy": self.hub.calls.policies["cli"]}
        self.hub.nodes["mac"] = SimpleNamespace(info=dict(tmux=True, relay_send=True), call=self.rpc,
                                                ws=SimpleNamespace(closed=False))
        self.tid = self.hub.tasks.create(dict(title="Demo", project="demo"))["id"]
        self.rows = [dict(id=f"{i:032x}", agent=agent, label=agent, node="mac", kind="tmux", session=f"tmux:%{i}",
                          binding=f"{agent}:01234567-1234-1234-1234-01234567890{i}", briefed=True)
                     for i, agent in enumerate(("claude", "codex", "agy"))]
        self.task = self.hub.tasks.update(self.tid, {}, task_chats=self.rows)
        self.state = ["idle"] * 3
        self.logs = [[], [], []]
        self.sent = []
        self.result = {"ok": True}
        self.relay = self.hub.collaboration
        self.source = self.turn(0)
        self.question = dict(node="mac", session=self.source + ":@codex", text="check schema secret-123", wait=False)

    def turn(self, i):
        members = [dict(row, handle="@" + row["agent"]) for row in self.rows]
        me = members.pop(i)
        note = self.hub.task_chats.context_note(self.task, me, members)
        self.logs[i].append(dict(role="user", text="Please ask.\n\n" + note))
        return re.search(r"Return address (\S+)\.", note)[1]

    async def rpc(self, method, **kw):
        if method == "list_sessions":
            return []
        if method == "resolve_conversation":
            row = next(r for r in self.rows if kw["conversation"] == r["binding"])
            i = self.rows.index(row)
            return dict(conversation=row["binding"], agent=row["agent"], session=row["session"], title="",
                        state=self.state[i], ready=self.state[i] == "idle", running=True, resumable=False)
        i = int(kw["session"][-1])
        if method == "read":
            row = self.rows[i]
            uid = row["binding"].split(":")[1]
            path = (f"/brain/{uid}/.system_generated/logs/transcript.jsonl" if row["agent"] == "agy" else
                    f"/mock/rollout-date-{uid}.jsonl" if row["agent"] == "codex" else f"/mock/{uid}.jsonl")
            live = dict(row, id=row["session"], conversation=row["binding"])
            return dict(state=self.state[i], messages=self.logs[i], session=live,
                        screen="not evidence", transcript=path)
        if method == "relay_send":
            self.assertEqual(kw["conversation"], self.rows[i]["binding"])
            self.assertTrue(self.hub.task_chats.reserves("mac", kw["session"]))
            self.sent.append((i, kw["text"]))
            if self.result.get("ok"):
                self.logs[i].append(dict(role="user", text=kw["text"]))
            return self.result
        self.fail(method)

    async def invoke(self, name="ask_agent", args=None, error=False):
        req = dict(id=1, method="tools/call", params=dict(name=name, arguments=args or self.question))
        data = (await self.hub.mcp_one(req, self.ctx))["result"]
        self.assertEqual(data.get("isError", False), error, data)
        return data if error else json.loads(data["content"][0]["text"])

    async def ask(self):
        result = await self.invoke()
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(len(self.sent), 1)
        return self.relay.items[0]

    async def test_idle_revision_is_opaque_and_requires_a_verified_idle_binding(self):
        from aihub.node import Node
        node = Node.__new__(Node)
        node.gui = SimpleNamespace(list=lambda: [])
        row = self.rows[1]
        log = self.data / ("rollout-date-" + row["binding"].split(":")[1] + ".jsonl")
        pane = dict(id=row["session"], agent="codex", kind="tmux", node="mac", state="idle", transcript=str(log))

        async def roster():
            with patch("aihub.node.tmux.list_panes", return_value=[pane.copy()]), \
                    patch("aihub.node.agent_settings.current", return_value={}):
                live, = await node.rpc_list_sessions()
            with patch.object(self.hub, "list_sessions", return_value=[live]):
                members = await self.hub.task_chats.participants(self.tid)
            return members[1].get("transcript_revision")

        self.assertIsNone(await roster())
        log.write_text("hello")
        first = await roster()
        self.assertRegex(first, r"^[a-f0-9]{24}$")
        self.assertEqual(await roster(), first)
        replacement = self.data / "replacement"
        replacement.write_text("world")
        replacement.replace(log)
        second = await roster()
        self.assertNotEqual(second, first)  # same name and size, new inode
        node._transcript_epoch = b"reconnected"
        self.assertNotEqual(await roster(), second)
        self.state[1] = "busy"
        self.assertIsNone(await roster())
        self.state[1] = "idle"
        pane["state"] = "attention"
        self.assertIsNone(await roster())
        pane["state"] = "idle"
        pane["transcript"] = str(log.rename(self.data / "different.jsonl"))
        self.assertIsNone(await roster())

    async def test_handoffs_are_read_only_and_require_current_task_and_members(self):
        x = await self.ask()
        x.update(status="delivered", direction="reply")
        self.logs[1].append(dict(role="assistant", phase="final_answer", text="Done " + self.source))
        self.logs[1].append(dict(role="user", text="Unrelated"))
        self.logs[1].append(dict(role="assistant", phase="final_answer", text="A later reply"))
        self.assertEqual(self.relay.handoffs([dict(self.task, context_sharing="off")]), [])
        self.assertEqual(self.relay.handoffs([dict(self.task, created="different")]), [])
        summary = json.loads((await self.hub.r_task_exchanges(None)).text)["items"]
        self.assertEqual(summary[0]["task"], self.tid)
        recent = json.loads((await self.hub.r_task_exchanges(SimpleNamespace(query={"view":"recent"}))).text)
        self.assertEqual(recent["total"], len(summary))
        self.assertEqual(set(recent["items"][0]), {"task", "title", "from", "to", "status", "updated"})
        for field in ("binding", "source", "sender", "recipient", "question", "reply", "token"):
            self.assertNotIn(field, summary[0])
        req = SimpleNamespace(query={"view": "handoff"}, match_info={"tid": self.tid, "exchange": x["id"]})
        response = await self.hub.r_exchange_detail(req)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        detail = json.loads(response.text)
        self.assertEqual(detail["reply"], "Done [task address]")
        self.assertEqual(detail["question"], self.question["text"])
        self.assertNotIn("token", detail)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(x["status"], "delivered")
        self.hub.tasks.update(self.tid, {}, task_chats=self.rows[:1])
        with self.assertRaises(TaskChatConflict):
            await self.hub.r_exchange_detail(req)

    async def test_new_memory_cannot_overwrite_an_existing_note(self):
        from unittest.mock import AsyncMock
        req = SimpleNamespace(match_info={"path": "memory/example.md"}, headers={"If-None-Match": "*"},
                              text=AsyncMock(return_value="Example"))
        await self.hub.r_fs_put(req)
        req.text.return_value = "Changed"
        with self.assertRaisesRegex(ValueError, "already exists"):
            await self.hub.r_fs_put(req)
        self.assertEqual((self.hub.root / "memory/example.md").read_text(), "Example")

    async def test_restart_waits_for_verified_history_without_replaying_the_question(self):
        await self.ask()
        relay = Collaboration(self.hub, self.data)
        x = relay.items[0]
        original = relay.file.read_bytes()
        self.logs[1].append(dict(role="assistant", phase="final_answer", text="Done"))
        await relay.advance(x)
        self.assertIn(x["id"], relay.observed)

        async def unavailable(method, **kw):
            if failure == "timeout":
                raise TimeoutError()
            if failure == "absent":
                return dict(await self.rpc(method, **kw), session="", state="absent", ready=False, running=False)
            if method == "read":
                raise ConnectionError()
            return await self.rpc(method, **kw)

        for failure in ("timeout", "absent", "read"):
            with patch.object(self.hub.nodes["mac"], "call", unavailable):
                await relay.advance(x)
            self.assertEqual(x["status"], "waiting")
            self.assertNotIn(x["id"], relay.observed)
            self.assertEqual(relay.file.read_bytes(), original)
            await relay.advance(x)
            self.assertEqual(len(self.sent), 1)
        await relay.advance(x)
        self.assertEqual(x["status"], "delivered")
        self.assertEqual([i for i, _ in self.sent], [1, 0])

    async def test_restart_still_blocks_a_different_live_session(self):
        await self.ask()
        relay = Collaboration(self.hub, self.data)

        async def moved(method, **kw):
            self.assertEqual(method, "resolve_conversation")
            return dict(await self.rpc(method, **kw), session="tmux:%90")

        with patch.object(self.hub.nodes["mac"], "call", moved):
            await relay.advance(relay.items[0])
        self.assertEqual(relay.items[0]["status"], "blocked")
        self.assertEqual(len(self.sent), 1)

    async def test_return_exactly_once_after_restart_busy_approval_and_stable_final(self):
        x = await self.ask()
        self.assertTrue((await self.invoke())["duplicate"])
        self.assertIn("[AIHub question " + x["id"], self.sent[0][1])
        self.logs[1] += [dict(role="assistant", phase="commentary", text="partial")]
        for _ in range(3):
            await self.relay.advance(x)
        self.assertEqual(x["status"], "waiting")
        self.logs[1].append(dict(role="assistant", phase="final_answer", text="verified v2"))
        self.state[0] = "busy"
        for _ in range(2):
            await self.relay.advance(x)
        self.assertEqual(x["status"], "queued")
        self.assertNotIn("secret-123", self.relay.file.read_text())
        self.assertNotIn("verified v2", self.relay.file.read_text())
        restarted = Collaboration(self.hub, self.data)
        self.state[0] = "attention"
        y = restarted.items[0]
        for _ in range(2):
            await restarted.advance(y)
        self.assertEqual(len(self.sent), 1)
        self.state[0] = "idle"
        for _ in range(3):
            await restarted.advance(y)
        self.assertEqual(y["status"], "delivered")
        self.assertEqual([i for i, _ in self.sent], [1, 0])
        self.assertIn("verified v2", self.sent[1][1])
        self.assertNotIn("partial", self.sent[1][1])
        self.assertNotIn("binding", json.dumps(restarted.view(self.task)))
        self.assertEqual(self.relay.file.stat().st_mode & 0o777, 0o600)

    async def test_claude_and_gemini_stable_idle_answers(self):
        for idx in (0, 2):
            self.question["session"] = self.turn(1) + ":@" + self.rows[idx]["agent"]
            self.assertEqual((await self.invoke())["status"], "waiting")
            self.logs[idx].append(dict(role="assistant", text="done"))
            x = self.relay.items[0]
            await self.relay.advance(x)
            await self.relay.advance(x)
            self.assertEqual(x["status"], "delivered")
            self.assertEqual(self.sent[-1][0], 1)

    def test_codex_event_preserves_explicit_phase(self):
        for phase in ("commentary", "final_answer"):
            record = dict(type="event_msg", payload=dict(type="agent_message", message="result", phase=phase))
            self.assertEqual(transcripts.parse_codex_record(record)[0]["phase"], phase)

    async def test_queued_answer_survives_parallel_work_in_same_task(self):
        x = await self.ask()
        self.state[0] = "busy"
        self.turn(0)
        self.logs[1].append(dict(role="assistant", phase="final_answer", text="front end in progress"))
        for _ in range(2):
            await self.relay.advance(x)
        self.assertEqual(x["status"], "queued")
        self.assertEqual(len(self.sent), 1)
        self.state[0] = "idle"
        await self.relay.advance(x)
        self.assertEqual(x["status"], "delivered")
        self.assertIn("以用户最新要求为准", self.sent[-1][1])

    async def test_same_conversation_allows_plain_guidance_and_scoped_turns(self):
        x = await self.ask()
        self.logs[0].append(dict(role="user", text="work on the chart first"))
        self.turn(0)
        self.logs[0].append(dict(role="user", text="[image]"))
        self.logs[1].append(dict(role="assistant", phase="final_answer", text="late"))
        for _ in range(3):
            await self.relay.advance(x)
        self.assertEqual(x["status"], "delivered")
        self.assertEqual(len(self.sent), 2)
        self.assertIn("以用户最新要求为准", self.sent[1][1])
        self.assertIn("不恢复暂停或已被取代的工作", self.sent[1][1])

    async def test_late_reply_stops_at_the_original_question_even_after_reverse_exchange(self):
        x = await self.ask()
        self.logs[1] += [dict(role="assistant", phase="commentary", text="progress"),
                         dict(role="tool", text="output"),
                         dict(role="assistant", phase="final_answer", text="original answer")]
        self.turn(1)
        # A previously delivered reverse question has its own return address and roster.
        reverse = dict(x, id="q111111111111", sender=x["recipient"], recipient=x["sender"],
                       status="delivered", **{"from": x["to"], "to": x["from"]})
        self.relay.items.insert(0, reverse)
        self.logs[0].append(dict(role="user", text=self.relay._header(reverse) + "\ncheck" +
                                 self.relay._footer(reverse, False)))
        self.logs[1].append(dict(role="assistant", phase="final_answer", text="newer unrelated answer"))
        self.state[1] = "busy"
        for _ in range(3):
            await self.relay.advance(x)
        self.assertEqual(x["status"], "delivered")
        self.assertIn("original answer", self.sent[1][1])
        self.assertNotIn("newer unrelated", self.sent[1][1])
        self.assertIn("仅供参考", self.sent[1][1])

    async def test_no_relay_across_a_different_task_call_or_duplicate(self):
        x = await self.ask()
        self.logs[1].append(dict(role="assistant", phase="final_answer", text="late"))
        for text in ("[AIHub task context: T-9999] You are @claude;",
                     "[AIHub guidance abcd] Continue the same task T-9999.",
                     "[AIHub call id from another session]", "[AIHub continuation other]",
                     "[AIHub question unknown]", self.relay._header(x, True)):
            with self.subTest(text=text):
                self.logs[0][1:] = [dict(role="user", text=text)]
                self.turn(0)
                self.assertFalse(self.relay._same_task_turns(x, {"messages": self.logs[0]})[0])
        for _ in range(2):
            await self.relay.advance(x)
        self.assertEqual(x["status"], "blocked")
        self.assertEqual(len(self.sent), 1)

    async def test_unmarked_guidance_must_be_unambiguous_and_anchored(self):
        x = await self.ask()
        other = self.hub.tasks.create(dict(title="Different", project="demo"))
        self.hub.tasks.update(other["id"], {}, task_chats=self.rows[:1])
        self.logs[0].append(dict(role="user", text="unscoped update"))
        self.assertFalse(self.relay._same_task_turns(x, {"messages": self.logs[0]})[0])
        self.logs[0].pop()
        self.turn(0)
        self.assertTrue(self.relay._same_task_turns(x, {"messages": self.logs[0]})[0])
        self.assertFalse(self.relay._same_task_turns(x, {"messages": self.logs[0][1:]})[0])

    async def test_historical_answer_must_not_be_partial_ambiguous_or_an_isolated_attachment(self):
        x = await self.ask()
        first = self.logs[1][0]
        newer = [dict(role="user", text="new turn"), dict(role="assistant", phase="final_answer", text="wrong")]
        for last in [dict(role="assistant", phase="commentary", text="progress"),
                     dict(role="assistant", text="untagged"),
                     dict(role="tool", text="output")]:
            page = {"messages": [first, last] + newer}
            self.assertEqual(self.relay._turn(x, page)[1], "")
        with self.assertRaises(Refused):
            self.relay._turn(x, {"messages": [first, first] + newer})
        attachment = dict(role="assistant", phase="final_answer", text="result", attachments=["secret.txt"])
        private = dict(x, isolated=True)
        original = dict(role="user", text=self.relay._header(private) + "\nsummary please")
        with self.assertRaises(Refused):
            self.relay._turn(private, {"messages": [original, attachment] + newer})

    async def test_moved_claude_answer_requires_a_finished_turn_when_reported(self):
        self.question["session"] = self.turn(1) + ":@claude"
        x = await self.ask()
        for reason in ("tool_use", "max_tokens", None, "end_turn"):
            reply = transcripts.parse_claude_record(dict(type="assistant", message=dict(
                stop_reason=reason, content=[dict(type="text", text="answer")])))[0]
            messages = self.logs[0] + [reply, dict(role="user", text="next question")]
            self.assertEqual(self.relay._turn(x, {"messages": messages})[1],
                             "answer" if reason == "end_turn" else "")

    async def test_old_questions_expand_transcript_window_and_retry_survives_restart(self):
        x = await self.ask()
        self.logs[1].append(dict(role="assistant", phase="final_answer", text="reviewed answer"))
        for chat in self.logs[:2]:
            chat.extend([dict(role="user", text="next"),
                         dict(role="assistant", phase="final_answer", text="latest")] * 301)
        async def paged(method, **kw):
            data = await self.rpc(method, **kw)
            if method == "read":
                data.update(transcripts.page(data["messages"], limit=kw["limit"]))
            return data
        self.hub.nodes["mac"].call = paged
        x["created"] -= TTL + 100
        await self.relay.advance(x)
        self.assertEqual(x["status"], "expired")
        detail = await self.relay.detail(self.tid, x["id"])
        self.assertEqual(detail["reply"], "reviewed answer")
        await self.relay.retry(self.tid, x["id"], detail["token"])
        restarted = Collaboration(self.hub, self.data)
        for _ in range(3):
            await restarted.advance(restarted.items[0])
        self.assertEqual(restarted.items[0]["status"], "delivered")
        self.assertEqual(len(self.sent), 2)
        self.assertIn("reviewed answer", self.sent[1][1])
        self.assertNotIn("latest", self.sent[1][1])

    async def guide_recipient(self, x, text, *, mode="steer", ok=True):
        row = self.rows[1]
        self.state[1] = "busy"
        conn = self.hub.nodes["mac"]
        conn.info.update(cli_followups=True)
        async def send(method, **kw):
            if method != "followup":
                return await self.rpc(method, **kw)
            self.logs[1].append(dict(role="user", text=kw["text"]))
            # The transcript can change before the RPC releases the input reservation.
            await self.relay.advance(x)
            self.assertEqual(x["status"], "waiting")
            return dict(ok=ok, followup=mode)
        with patch.object(conn, "call", send):
            result = await self.hub.task_chats.followup(self.tid, row["id"], "mac", row["session"],
                                                        text, mode, row["binding"])
            self.assertEqual(result["ok"], ok)

    async def test_receiver_steering_keeps_the_original_reply_after_restart(self):
        x = await self.ask()
        for note in ("Check the draft.", "Include the verification."):
            self.logs[1].append(dict(role="assistant", phase="commentary", text="Working."))
            await self.guide_recipient(x, note)
            await self.relay.advance(x)
            self.assertEqual(x["status"], "waiting")
            self.assertNotIn(note, self.relay.file.read_text())
        relay = Collaboration(self.hub, self.data)
        self.logs[1].append(dict(role="assistant", phase="final_answer", text="Verified."))
        self.state[1] = "idle"
        for _ in range(3):
            await relay.advance(relay.items[0])
        self.assertEqual(relay.items[0]["status"], "delivered")
        self.assertEqual([i for i, _ in self.sent], [1, 0])
        self.assertIn("Verified.", self.sent[-1][1])
        self.assertNotIn("Include the verification.", self.sent[-1][1])

    async def test_steer_receipt_cannot_move_a_final_answer_or_cross_unverified_input(self):
        x = await self.ask()
        await self.guide_recipient(x, "Confirm the count.")
        first, guide = self.logs[1]
        final = dict(role="assistant", phase="final_answer", text="First.")
        other = dict(role="assistant", phase="final_answer", text="Other.")
        for extra in ([guide, guide], [dict(guide, text="Other task")], [dict(guide, text="[AIHub task T-9999]")]):
            self.assertFalse(self.relay._turn(x, dict(state="idle", messages=[first, *extra, other]))[1])
        page = dict(state="idle", messages=[first, final, guide, other])
        self.assertEqual(self.relay._turn(x, page)[1], "First.")

    async def test_unconfirmed_or_queued_guidance_cannot_extend_a_relay(self):
        x = await self.ask()
        for mode, ok, text in (("steer", False, "Unconfirmed."), ("queue", True, "Next."),
                               ("steer", True, "[AIHub task T-9999] Other.")):
            await self.guide_recipient(x, text, mode=mode, ok=ok)
            self.assertNotIn("steers", x)
        await self.relay.advance(x)
        self.assertEqual(x["status"], "blocked")
        self.assertEqual(len(self.sent), 1)

    async def test_unrelated_answer_and_cancellation(self):
        x = await self.ask()
        self.logs[1].extend([dict(role="user", text="separate"), dict(role="assistant", text="unrelated")])
        await self.relay.advance(x)
        self.assertEqual(x["status"], "blocked")
        with self.assertRaises(TaskChatConflict):
            self.relay.cancel(self.tid, x["id"])
        self.assertEqual(len(self.sent), 1)

    async def test_cancel_while_waiting(self):
        x = await self.ask()
        self.relay.cancel(self.tid, x["id"])
        await self.relay.advance(x)
        self.assertEqual(x["status"], "cancelled")
        self.assertEqual(len(self.sent), 1)

    async def test_slow_claude_keeps_only_this_questions_files_and_returns_once_after_restart(self):
        self.question["session"] = self.turn(2) + ":@claude"
        x = await self.ask()
        source = re.search(r"Return address (\S+)\.", self.logs[0][-1]["text"])[1]
        self.state[0] = "busy"
        with patch("time.time", return_value=x["created"]) as clock:
            args = dict(action="claim", source=source, paths=["app.py", "released.py"])
            claim = await self.invoke("task_files", args)
            self.assertTrue(claim["ok"])
            await self.invoke("task_files", dict(args, action="release", paths=["released.py"]))
            self.relay.claims.change(self.task, dict(self.rows[0], handle="@claude"), "claim", ["old.py"])
            for minutes in (10, 23, 31, 42, 51, 65):
                clock.return_value = x["created"] + minutes * 60
                await self.relay.advance(x)
                self.assertEqual(x["status"], "waiting")
                self.assertEqual(len(self.sent), 1)
                self.assertFalse(self.relay.claims.reserved("demo", "released.py"))
                self.assertTrue(self.relay.claims.reserved("demo", "app.py"))
            self.assertFalse(self.relay.claims.reserved("demo", "old.py"))
            self.assertIn("Still working", self.relay.view(self.task)["exchanges"][0]["detail"])
            released = await self.invoke("task_files", dict(args, action="release"))
            self.assertEqual(released["paths"], ["app.py"])
            self.assertEqual(released["remaining"], [])
            relay = Collaboration(self.hub, self.data)
            x = relay.items[0]
            self.state[0] = "idle"
            self.logs[0].append(dict(role="assistant", text="Complete", stop_reason="end_turn"))
            for _ in range(4):
                await relay.advance(x)
            self.assertEqual(x["status"], "delivered")
            self.assertEqual([i for i, _ in self.sent], [0, 2])
            self.assertIn("Complete", self.sent[-1][1])

    async def test_verified_busy_can_cross_deadline_and_queue_gets_its_own_window(self):
        x = await self.ask()
        self.state[1] = "busy"
        with patch("time.time", return_value=x["created"] + TTL + 1) as clock:
            await self.relay.advance(x)
            self.assertEqual(x["status"], "waiting")
            saved = self.relay.file.read_bytes()
            clock.return_value += 1
            await self.relay.advance(x)
            self.assertEqual(saved, self.relay.file.read_bytes())
            clock.return_value += TTL - 10
            self.state[:2] = ["attention", "idle"]
            self.logs[1].append(dict(role="assistant", phase="final_answer", text="Done"))
            for _ in range(2):
                await self.relay.advance(x)
            self.assertEqual(x["status"], "queued")
            queued = x["queued_at"]
            relay = Collaboration(self.hub, self.data)
            x = relay.items[0]
            clock.return_value = queued + TTL - 1
            for _ in range(2):
                await relay.advance(x)
            self.assertEqual(x["status"], "queued")
            clock.return_value += 1
            await relay.advance(x)
            self.assertEqual(x["status"], "expired")
            self.assertIn("Reply ready", x["detail"])
            self.assertEqual(len(self.sent), 1)

    async def test_unverified_busy_and_offline_have_no_automatic_extension(self):
        x = await self.ask()
        self.state[1] = "busy"
        self.logs[1].clear()
        with patch("time.time", return_value=x["created"] + TTL):
            await self.relay.advance(x)
            self.assertEqual(x["status"], "expired")
            self.assertNotIn("last_work_at", x)
            x["status"] = "waiting"
            self.hub.nodes.clear()
            await self.relay.advance(x)
            self.assertEqual(x["status"], "expired")
            self.assertEqual(len(self.sent), 1)

    async def test_other_turn_cannot_renew_or_forward(self):
        x = await self.ask()
        self.state[1] = "busy"
        self.turn(1)
        with patch("time.time", return_value=x["created"] + 1200):
            await self.relay.advance(x)
        self.assertEqual(x["status"], "blocked")
        self.assertNotIn("last_work_at", x)
        self.assertEqual(len(self.sent), 1)

    async def test_expiry_and_no_retry_on_uncertain(self):
        x = await self.ask()
        x["created"] -= TTL
        await self.relay.advance(x)
        self.assertEqual(x["status"], "expired")
        self.relay._set(x, "delivering")
        self.assertEqual(Collaboration(self.hub, self.data).items[0]["status"], "uncertain")
        self.result = {"ok": False, "delivery": "unknown"}
        self.question["session"] = self.turn(0) + ":@agy"
        self.assertEqual((await self.invoke())["status"], "uncertain")
        self.assertTrue((await self.invoke())["duplicate"])
        self.assertEqual(len(self.sent), 2)

    async def test_refuse_spoofed_address_and_headers_self_busy_nested_or_unshared(self):
        for changes in (dict(session=self.source + ":@claude"), dict(node="remote"), dict(wait=True),
                        dict(session=self.source.replace("@claude", "@agy") + ":@codex")):
            await self.invoke(args={**self.question, **changes}, error=True)
        self.ctx["caller"] = "mac/unknown"
        await self.invoke(error=True)
        del self.ctx["caller"]
        self.state[1] = "busy"
        await self.invoke(error=True)
        self.assertFalse(self.sent)
        self.state[1] = "idle"
        x = await self.ask()
        reply_source = re.search(r"Return address (\S+)\.", self.logs[1][-1]["text"])[1]
        await self.invoke(args={**self.question, "session":reply_source + ":@agy"}, error=True)
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        await self.relay.advance(x)
        self.assertEqual(x["status"], "blocked")
        self.assertEqual(len(self.sent), 1)

    async def test_reject_reused_handle_and_filter_return_addresses(self):
        page = await self.invoke("read_member", {"id": self.tid, "member": "@claude"})
        self.assertNotIn(self.source, json.dumps(page))
        self.assertIn("[task address]", json.dumps(page))
        self.hub.tasks.update(self.tid, {}, task_chat_labels={self.rows[1]["id"]: "agy", self.rows[2]["id"]: "codex"})
        await self.invoke(error=True)
        self.assertEqual(self.sent, [])

    async def test_relinked_member_is_not_original(self):
        x = await self.ask()
        changed = dict(self.rows[0], binding=self.rows[2]["binding"])
        self.hub.tasks.update(self.tid, {}, task_chats=[changed] + self.rows[1:])
        await self.relay.advance(x)
        self.assertEqual(x["status"], "blocked")

    async def test_file_coordination_uses_active_task_and_current_member(self):
        other = self.turn(1)
        claim = dict(action="claim", source=self.source, paths=["main.py"])
        self.assertTrue((await self.invoke("task_files", claim))["ok"])
        self.assertFalse((await self.invoke("task_files", dict(claim, source=other)))["ok"])
        self.assertEqual(self.relay.view(self.task)["conflicts"][0]["owner"], "@claude")
        self.assertTrue((await self.invoke("task_files", dict(claim, action="release")))["ok"])
        self.assertEqual(self.relay.view(self.task)["conflicts"], [])
        self.assertTrue((await self.invoke("task_files", dict(claim, source=other)))["ok"])

    async def test_saved_receipt_precedes_history_and_matches_disk(self):
        result = await self.invoke("update_task", {"id": self.tid, "summary": "Schema verified"})
        self.assertEqual(next(iter(result)), "summary_saved")
        self.assertIs(result["summary_saved"], True)
        self.assertEqual(result["summary"], self.hub.tasks.get(self.tid)["summary"])
        self.assertTrue(result["summary_at"])
        self.assertNotIn("summary_saved", await self.invoke("update_task", {"id": self.tid, "comment": "note"}))

    async def test_approval_route_forwards_screen_and_binding(self):
        row = self.rows[1]
        req = SimpleNamespace(match_info=dict(node="mac", session=row["session"]),
                              query=dict(task_id=self.tid, participant=row["id"]))
        async def body(_):
            return {"keys": ["1"], "screen_hash": "abcdef123456"}
        self.state[1] = "attention"
        with patch("aihub.hub._json", body), patch.object(self.hub.nodes["mac"], "call", wraps=self.rpc) as node:
            async def reply(method, **kwargs):
                if method == "keys":
                    return {"ok": True}
                return await self.rpc(method, **kwargs)
            node.side_effect = reply
            await self.hub.r_keys(req)
            self.assertEqual(node.call_args.kwargs["conversation"], row["binding"])
            self.assertEqual(node.call_args.kwargs["screen_hash"], "abcdef123456")
