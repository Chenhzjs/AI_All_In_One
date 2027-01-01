"""Only synthetic conversations, CLI settings and terminal frames."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aihub import followups, tmux
from aihub.calls import Call
from aihub.hub import Hub
from aihub.task_chats import TaskChatConflict, _record

SID = "tmux:%12"
UID = "abcdef01-2345-6789-abcd-ef0123456789"
CHAT = f"codex:{UID}"
TARGET = "mac", SID
BUSY = "• Working (esc to interrupt)\n─────\n» Ask Codex to do anything\n─────"
AGY = "─────\n>\n─────\nesc to cancel · Gemini 0"


class Terminal(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(followups.antigravity, "home", return_value=self.home))
        self.enterContext(patch.object(followups.transcripts, "codex_home", return_value=self.home))
        self.pane = {"id": SID, "pane": "%12", "conversation_alive": True, "conversation_state": "busy"}
        self.node = SimpleNamespace(_conversation_pane=AsyncMock(return_value=self.pane))
        self.enterContext(patch.object(followups.transcripts, "resolve_conversation",
                                       side_effect=lambda c: dict(agent=c.split(":")[0])))
        self.run = self.enterContext(patch.object(tmux, "run", return_value="0 2 codex"))
        self.paste = self.enterContext(patch.object(tmux, "paste"))
        self.screen = self.enterContext(patch.object(tmux, "capture"))

    def gemini_fixture(self):
        self.pane.update(transcript="/mock/gemini.jsonl")
        followups.transcripts.resolve_conversation.side_effect = lambda c: dict(
            agent=c.split(":")[0], conversation=c, path=self.pane["transcript"])
        log = self.enterContext(patch.object(tmux, "transcript_for")).return_value
        log.page.return_value = dict(messages=[dict(role="user", ts="1", text="task")])
        self.run.return_value = "0 2 123 1 off agy"
        self.enterContext(patch.object(followups, "_gemini_receipt", return_value="recorded"))

    def claude_fixture(self):
        self.enterContext(patch.object(followups.transcripts, "claude_home", return_value=self.home))
        chat = "claude:" + UID
        self.pane.update(agent="claude", transcript="/mock/conversation.jsonl")
        followups.transcripts.resolve_conversation.side_effect = lambda c: dict(
            agent="claude", conversation=chat, path=self.pane["transcript"])
        frame = "✶ Working…\n─────\n❯ \n─────\n  esc to interrupt"
        log = self.enterContext(patch.object(tmux, "transcript_for")).return_value
        log.page.return_value = dict(messages=[dict(role="user", ts="1", text="task")])
        self.run.return_value = "0 2 123 1 off"
        return chat, frame, log

    async def test_claude_guidance_only_one_enter_and_never_interrupt(self):
        chat, frame, _ = self.claude_fixture()
        for text, echo in [("请先核对来源", "请先核对来源"), ("one\ntwo", "[Pasted text #1 +2 lines]")]:
            self.screen.side_effect = [frame, frame.replace("❯ ", "❯ " + echo)]
            self.run.reset_mock()
            result = await followups.deliver(self.node, SID, chat, text, "steer")
            self.assertEqual(result, {"ok": True, "followup": "steer"})
            self.paste.assert_awaited_with("%12", text)
            self.assertEqual([c.args for c in self.run.await_args_list if c.args[0] == "send-keys"],
                             [("send-keys", "-t", "%12", "Enter")])

    async def test_claude_folded_guidance_keeps_live_spinner_and_checks_line_count(self):
        chat, frame, _ = self.claude_fixture()
        folded = ("✢ Processing…\n ● high · /effort\n──────\n❯\u00a0[Pasted text #1 +4 lines] \n"
                  "──────\n  paste again to expand")
        self.assertEqual(tmux.conversation_terminal_state("claude", folded), "busy")
        self.assertEqual(tmux.conversation_terminal_state("claude", folded.replace("Processing…", "Done")), "idle")
        self.assertEqual(tmux.conversation_terminal_state("claude", folded + "\nEnter to confirm"), "attention")
        for echo, ok in [(folded, True), (folded.replace("+4", "+3"), False)]:
            self.screen.side_effect = [frame, echo]
            self.run.reset_mock()
            result = await followups.deliver(self.node, SID, chat, "旁问参考\n\n问\n\n答", "steer")
            self.assertEqual(result["ok"], ok)
            self.assertEqual([c.args[-1] for c in self.run.await_args_list if c.args[0] == "send-keys"],
                             ["Enter"] if ok else [])

    async def test_claude_never_overwrite_draft_or_answer_approval(self):
        chat, frame, _ = self.claude_fixture()
        for screen in (frame.replace("❯ ", "❯ my draft"), frame.replace("❯ ", "❯ \n   second line"),
                       frame + "\n❯ 1. Yes", frame.replace("esc to interrupt", "Do you want to proceed?")):
            self.screen.return_value = screen
            result = await followups.deliver(self.node, SID, chat, "text", "steer")
            self.assertEqual(result["delivery"], "not_attempted")
        self.assertEqual((await followups.deliver(self.node, SID, chat, "text", "queue"))["delivery"], "not_attempted")
        (self.home / "keybindings.json").write_text('{"custom":true}')
        self.assertEqual((await followups.deliver(self.node, SID, chat, "text", "steer"))["delivery"], "not_attempted")
        self.paste.assert_not_awaited()

    async def test_claude_new_turn_after_paste_never_press_enter(self):
        chat, frame, log = self.claude_fixture()
        self.screen.side_effect = [frame, frame.replace("❯ ", "❯ text")]
        log.page.side_effect = [dict(messages=[dict(role="user", text=q)]) for q in ("request", "new request")]
        self.assertEqual((await followups.deliver(self.node, SID, chat, "text", "steer"))["delivery"], "unknown")
        self.assertFalse(any(c.args[0] == "send-keys" for c in self.run.await_args_list))

    async def test_native_key_mapping(self):
        self.gemini_fixture()
        for cli, mode, behavior, key in [
            ("codex", "steer", None, "Enter"), ("codex", "queue", None, "Tab"),
            ("agy", "steer", None, "M-m"), ("agy", "queue", None, "Enter"),
            ("agy", "steer", "send-immediately", "Enter"), ("agy", "queue", "send-immediately", "M-m"),
        ]:
            with self.subTest(cli=cli, mode=mode, setting=behavior):
                self.pane.update(agent=cli)
                if behavior:
                    (self.home / "settings.json").write_text(json.dumps({"queuedMessages": behavior}))
                self.screen.side_effect = ([BUSY, BUSY.replace("Ask Codex to do anything", "先核对来源")]
                                           if cli == "codex" else [AGY, AGY.replace(">", "> 先核对来源")])
                self.paste.reset_mock()
                self.run.reset_mock()
                result = await followups.deliver(self.node, SID, cli + ":" + UID, "先核对来源", mode)
                self.assertTrue(result["ok"])
                self.paste.assert_awaited_once_with("%12", "先核对来源")
                self.assertEqual([c.args for c in self.run.await_args_list if c.args[0] == "send-keys"],
                                 [("send-keys", "-t", "%12", key)])

    async def test_busy_gemini_checks_full_wrapped_guidance_before_queue_or_steer(self):
        self.gemini_fixture()
        self.pane.update(agent="agy")
        rule = "─" * 100
        start = f"{rule}\n> \n{rule}\nesc to cancel          Gemini 0 Sample (Extra High)"
        lines = ["检查内容，不要重复执行。" + str(i) for i in range(18)]
        end = start.replace("> ", "> " + "\n  ".join(lines))
        for mode, key in [("steer", "M-m"), ("queue", "Enter")]:
            for after in [end, end.replace("执行。9", "执行。900"), end.replace("esc to cancel", "Enter Confirm")]:
                self.run.reset_mock()
                self.screen.side_effect = [start, after]
                reply = await followups.deliver(self.node, SID, "agy:" + UID, "\n".join(lines), mode)
                self.assertEqual(reply["ok"], after == end)
                self.assertEqual([c.args[-1] for c in self.run.await_args_list if c.args[0] == "send-keys"],
                                 [key] if after == end else [])

    async def test_reject_draft_approval_idle_or_changed_binding(self):
        for frame in (BUSY.replace("Ask Codex to do anything", "existing draft"), "» Hello",
                      BUSY + "\nPress Enter to confirm", BUSY + "\n› 1. Yes", "Working (esc to interrupt)"):
            self.screen.return_value = frame
            result = await followups.deliver(self.node, SID, CHAT, "direction", "steer")
            self.assertEqual(result["delivery"], "not_attempted")
        self.node._conversation_pane.return_value = {**self.pane, "id": "tmux:%13"}
        result = await followups.deliver(self.node, SID, CHAT, "direction", "steer")
        self.assertEqual(result["delivery"], "not_attempted")
        self.paste.assert_not_awaited()

    async def test_after_paste_never_submit_to_new_prompt(self):
        for frame in ("Press Enter to confirm", "» direction", BUSY, BUSY + "\n› 1. Yes"):
            self.screen.side_effect = [BUSY, frame]
            result = await followups.deliver(self.node, SID, CHAT, "direction", "steer")
            self.assertEqual(result["delivery"], "unknown")
        self.assertTrue(all(c.args[0] != "send-keys" for c in self.run.await_args_list))

    async def test_invalid_settings_and_custom_keys(self):
        for name, data, chat in [
            ("config.toml", "[tui.keymap.composer]\nsubmit=['f1']", CHAT),
            ("keybindings.json", '{"prompt.submit_alternate":"alt+z"}', "agy:" + UID),
            ("settings.json", "{broken", "agy:" + UID),
        ]:
            (self.home / name).write_text(data)
            result = await followups.deliver(self.node, SID, chat, "note", "steer")
            self.assertEqual(result["delivery"], "not_attempted")
        self.paste.assert_not_awaited()

    async def test_wrong_call_never_pastes(self):
        transcript = Mock()
        transcript.page.return_value = {"messages": [{"role": "user", "text": "another task"}]}
        with patch.object(tmux, "transcript_for", return_value=transcript):
            result = await followups.deliver(self.node, SID, CHAT, "note", "steer", "[AIHub call c1-aa00 ")
        self.assertEqual(result["delivery"], "not_attempted")
        self.paste.assert_not_awaited()

    async def test_session_switch_after_paste(self):
        self.node._conversation_pane.side_effect = [self.pane, None]
        self.screen.return_value = BUSY
        outcome = await followups.deliver(self.node, SID, CHAT, "test", "queue")
        self.assertEqual(outcome["delivery"], "unknown")
        self.paste.assert_awaited_once()
        self.assertFalse(any(c.args[0] == "send-keys" for c in self.run.await_args_list))


class Guidance(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        workspace = self.enterContext(tempfile.TemporaryDirectory())
        self.hub = Hub({"workspace": workspace, "token": "fixture"})
        self.rpc = AsyncMock(return_value={"ok": True, "followup": "steer"})
        self.hub.nodes["mac"] = SimpleNamespace(info={"cli_followups": True}, ws=SimpleNamespace(closed=False),
                                                 call=self.rpc)
        self.tid = self.hub.tasks.create({"title": "test"})["id"]
        self.session = dict(kind="tmux", node="mac", agent="codex", id=SID, state="busy",
                            transcript=f"/mock/rollout-date-{UID}.jsonl")
        row = _record(self.tid, self.session)
        self.member = row["id"]
        self.hub.tasks.update(self.tid, {"assignee_node": "mac", "assignee_session": SID}, task_chats=[row])
        self.chats = self.hub.task_chats

    def running(self):
        self.hub.runner.phase[self.tid] = "running"
        call = Call("c1-aa00", 1, None, TARGET, [TARGET], "test", internal=True, task_id=self.tid)
        self.hub.calls.active[call.id] = call
        return call

    def modes(self):
        return self.chats.followup_modes(self.tid, *TARGET, CHAT, "busy")

    async def test_claude_only_advertises_guidance_on_capable_node(self):
        claude = dict(self.session, agent="claude", transcript=f"/mock/{UID}.jsonl")
        row = _record(self.tid, claude)
        self.hub.tasks.update(self.tid, {}, task_chats=[row])
        self.assertEqual(self.chats.followup_modes(self.tid, *TARGET, row["binding"], "busy"), [])
        self.hub.nodes["mac"].info["claude_followups"] = True
        self.assertEqual(self.chats.followup_modes(self.tid, *TARGET, row["binding"], "busy"), ["steer"])
        self.assertEqual(self.chats.followup_modes(self.tid, *TARGET, row["binding"], "attention"), [])
        self.assertEqual(self.chats.interactive_options({"session": claude, "state": "busy"}, *TARGET)["followups"], ["steer"])
        result = await self.chats.followup(self.tid, row["id"], *TARGET, "继续", "steer")
        self.assertTrue(result["ok"])
        self.assertEqual(self.rpc.call_args.kwargs["conversation"], "claude:" + UID)
        with self.assertRaises(TaskChatConflict):
            await self.chats.followup(self.tid, row["id"], *TARGET, "more", "queue")

    async def test_direct_and_task_routes(self):
        options = self.chats.interactive_options({"session": self.session, "state": "busy"}, *TARGET)
        self.assertEqual(options["followup_chat"], CHAT)
        self.assertEqual(options["followups"], ["steer", "queue"])
        req = SimpleNamespace(match_info={"node": "mac", "session": SID}, query={}, content_type="application/json",
                              json=AsyncMock(return_value={"followup": "queue", "expected_chat": CHAT, "text": "next"}))
        result = await self.hub.r_send(req)
        self.assertEqual(json.loads(result.body), {"ok": True, "followup": "queue"})
        self.assertEqual(self.rpc.call_args.kwargs["text"], "next")
        req.query = dict(task_id=self.tid, participant=self.member)
        req.json.return_value = dict(followup="steer", text="change direction")
        await self.hub.r_send(req)
        self.assertEqual(self.rpc.call_args.kwargs["conversation"], CHAT)
        req.json.return_value.update(upload_ids=["file"])
        with self.assertRaises(ValueError):
            await self.hub.r_send(req)
        self.assertEqual(self.rpc.await_count, 2)

    async def test_active_run_allows_only_its_own_steering(self):
        run = self.running()
        self.assertEqual(self.modes(), ["steer"])
        self.assertEqual(self.chats.followup_modes("", *TARGET, CHAT, "busy"), [])
        with self.assertRaises(TaskChatConflict):
            await self.chats.followup(self.tid, self.member, *TARGET, "later", "queue")
        await self.chats.followup(self.tid, self.member, *TARGET, "scope", "steer")
        sent = self.rpc.call_args.kwargs
        self.assertEqual(sent["anchor"], "[AIHub call c1-aa00 ")
        self.assertTrue(sent["text"].startswith(run.guidance))
        self.assertIn("AIHUB-RESULT", sent["text"])
        self.assertNotIn("update_task", sent["text"])
        first = run.guidance
        self.rpc.return_value = {"ok": False, "delivery": "not_attempted"}
        with self.assertRaises(TaskChatConflict):
            await self.chats.followup(self.tid, self.member, *TARGET, "again", "steer")
        self.assertEqual(run.guidance, first)
        self.assertFalse(run.guiding)
        self.assertFalse(self.chats.reserves(*TARGET))
        self.hub.runner.phase[self.tid] = "verifying"
        self.assertEqual(self.modes(), [])
        self.hub.runner.phase[self.tid] = "running"
        run.task_id = "T-9999"
        self.assertEqual(self.modes(), [])

    async def test_no_double_send_or_command(self):
        for text in ("/quit", "!cmd", " ", "x\x1b"):
            with self.assertRaises(TaskChatConflict):
                await self.chats.followup(self.tid, self.member, *TARGET, text, "steer")
        started, pending = asyncio.Event(), asyncio.Event()
        async def hold(*args, **kwargs):
            started.set()
            await asyncio.wait_for(pending.wait(), 2)
            raise TimeoutError
        self.rpc.side_effect = hold
        first = asyncio.create_task(self.chats.followup(self.tid, self.member, *TARGET, "note", "steer"))
        await asyncio.wait_for(started.wait(), 2)
        with self.assertRaises(TaskChatConflict):
            await self.chats.followup(self.tid, self.member, *TARGET, "other", "steer")
        pending.set()
        self.assertEqual((await first)["delivery"], "unknown")
        self.rpc.assert_awaited_once()

    async def test_quick_message_and_stale_membership(self):
        req = SimpleNamespace(match_info={"tid": self.tid},
                              json=AsyncMock(return_value=dict(participant=self.member, text="note", followup="steer")))
        result = await self.hub.r_task_chat_message(req)
        self.assertEqual(json.loads(result.body), {"ok": True, "followup": "steer"})
        self.assertEqual(self.rpc.call_args.kwargs["conversation"], CHAT)
        with self.assertRaises(TaskChatConflict):
            await self.chats.followup(self.tid, self.member, "mac", "tmux:%13", "note", "steer")
        self.rpc.assert_awaited_once()

    async def test_guided_approval_resume_skips_pre_guidance_output(self):
        run = self.running()
        marker = "[AIHub guidance abc123]"
        res = dict(status="needs_input", waiting_on_prompt=True, call_id=run.id, session=SID, guidance=marker)
        await self.hub.runner._finish(self.tid, "mac", res, ("check",))
        pause = self.hub.tasks.get(self.tid)["human_action"]
        self.assertEqual(pause["guidance"], marker)
        self.hub.calls.active.clear()
        self.assertEqual(self.modes(), [])
        messages = [{"role": "user", "text": self.hub.calls._marker(run.id)},
                    {"role": "assistant", "text": "stale"}, {"role": "user", "text": marker},
                    {"role": "assistant", "text": "current"}]
        self.hub.read = AsyncMock(return_value={"messages": messages, "state": "idle"})
        with patch("aihub.calls.asyncio.sleep", new=AsyncMock()):
            answer = await self.hub.calls.monitor_task(*TARGET, run.id, 5, guidance=pause["guidance"])
        self.assertEqual(answer["reply"], "current")

    async def test_unconfirmed_guidance_does_not_accept_old_verdict(self):
        run = self.running()
        run.guidance = "[AIHub guidance unknown]"
        self.hub.read = AsyncMock(return_value={"messages": [
            {"role": "user", "text": self.hub.calls._marker(run.id)},
            {"role": "assistant", "text": "AIHUB-RESULT: done", "phase": "final_answer"}], "state": "idle"})
        with patch("aihub.calls.asyncio.sleep", new=AsyncMock()):
            result = await self.hub.calls.wait(*TARGET, self.hub.calls._marker(run.id), 5, run=run)
        self.assertEqual(result["status"], "unconfirmed")
        self.assertFalse(result["reply"])

    async def test_wait_ignores_stale_final_while_followup_arrives(self):
        run = self.running()
        marker = self.hub.calls._marker(run.id)
        before = [{"role": "user", "text": marker}, {"role": "assistant", "phase": "final_answer", "text": "old"}]
        after = before + [{"role": "user", "text": "[AIHub guidance xyz]"},
                          {"role": "assistant", "phase": "final_answer", "text": "latest"}]
        snapshots = iter([before, before, before, after, after])
        async def read(*args, **kw):
            page = next(snapshots)
            if self.hub.read.await_count == 2:
                run.guidance = "[AIHub guidance xyz]"
            return {"messages": page, "state": "busy" if page is before else "idle"}
        self.hub.read = AsyncMock(side_effect=read)
        with patch("aihub.calls.asyncio.sleep", new=AsyncMock()):
            result = await self.hub.calls.wait(*TARGET, marker, 5, run=run)
        self.assertEqual(result["reply"], "latest")
        self.assertEqual(self.hub.read.await_count, 5)
