"""Mid-turn Antigravity guidance. All terminal frames and chat entries are synthetic."""
import asyncio
import json
import shlex
from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aihub import agent_settings, followups

if __package__:
    from . import test_busy_reply_queue as terminal, test_followups as hub
else:
    import test_busy_reply_queue as terminal
    import test_followups as hub


TEXT = "先核对这两项，无需重新运行。"
CHILD = "  ● Agent(reader: Check input) · Gemini 0 Sample (Extra High)  Reading text... · 3m32s"
OTHER = "  ● Agent(reviewer: 检查输出) · Gemini Example (High)  Reviewing... · 42s"


def child_frame(*jobs, draft="", count=2, hint="? for shortcuts"):
    rule = terminal.RULE
    status = f"{hint}   Gemini Example (Extra High) · Agent · {count} subagent(s)"
    return "\n".join([rule, "> " + draft, rule, *jobs, rule, status])


class GeminiSteer(unittest.IsolatedAsyncioTestCase):
    configure = terminal.BusyReplyQueue.configure
    keys = terminal.BusyReplyQueue.keys

    def setUp(self):
        terminal.BusyReplyQueue.setUp(self)
        self.configure("agy")
        self.enterContext(patch.object(asyncio, "sleep", new=AsyncMock()))
        self.pane["native_busy"] = True
        self.echo = self.frame.replace("> ", "> " + TEXT)
        self.screen.side_effect = [self.frame, self.echo]
        self.on_key = None
        self.pid = "101"

    def props(self, command, *args):
        if command == "send-keys":
            if self.on_key:
                self.on_key()
            return ""
        if args[-1] == "#{pane_pid} #{cursor_x} #{pane_in_mode}":
            return f"{self.pid} 2 0"
        if args[-1] == "#{pane_pid}":
            return self.pid
        return self.props_value

    async def send(self, mode="steer"):
        self.node._conversation_open = asyncio.Lock()
        return await self.node.rpc_followup(terminal.SID, self.chat, TEXT, mode)

    async def test_named_model_with_background_tasks_shortcut(self):
        rule = terminal.RULE
        job = "  ● [00:03:12] python example.py ... running"
        status = "Gemini Sample · medium · 1 task(s) · /tasks"
        frame = f"{rule}\n> \n{rule}\n{job}\n{rule}\n? for shortcuts    {status}"
        for unsafe in (frame.replace("> ", "> existing draft"), frame.replace(job, "1. Allow"),
                       frame.replace("1 task(s) · ", ""), frame.replace("/tasks", "/tasks-extra"),
                       frame + " · Enter to confirm"):
            self.screen.side_effect = [unsafe]
            self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()
        self.assertFalse(self.keys())
        echo = frame.replace("> ", "> " + TEXT).replace("? for shortcuts", "")
        for mode, key in (("steer", "M-m"), ("queue", "Enter")):
            with self.subTest(mode=mode):
                self.run.reset_mock()
                self.paste.reset_mock()
                self.screen.side_effect = [frame, echo, frame, frame]
                self.assertEqual((await self.send(mode))["delivery"], "accepted")
                self.paste.assert_awaited_once_with("%8", TEXT)
                self.assertEqual(self.keys(), [key])

    async def test_progress_agent_footer_allows_a_verified_composer(self):
        rule = terminal.RULE
        status = "aihub-progress-0123456789ab (Gemini Example · high)    /agents"
        frame = f"{rule}\n> \n{rule}\n? for shortcuts    {status}"
        echo = frame.replace("> ", "> " + TEXT).replace("? for shortcuts", "")
        self.assertEqual(followups.composer_state(echo, "agy", TEXT), "full")
        self.assertNotEqual(followups.composer_state(echo + " · Enter to confirm", "agy", TEXT), "full")
        job = "  ● [00:03:12] python example.py ... running"
        running = frame.replace("? for shortcuts", f"{job}\n{rule}\nesc to cancel")
        self.screen.side_effect = [running, running.replace("> ", "> " + TEXT), running, running]
        self.assertEqual((await self.send("steer"))["delivery"], "accepted")
        self.assertEqual(self.keys(), ["M-m"])

    async def test_background_agents_keep_native_busy_and_followup_mode(self):
        for mode, key in (("steer", "M-m"), ("queue", "Enter")):
            with self.subTest(mode=mode):
                self.run.reset_mock()
                self.paste.reset_mock()
                ready = child_frame(CHILD, OTHER)
                updated = CHILD.replace("Reading text", "Checking lines").replace("3m32s", "3m33s")
                echo = child_frame(updated, OTHER, draft=TEXT, hint="")
                clear = child_frame(updated, count=1)
                self.screen.side_effect = [ready, echo, clear, clear]
                result = await self.send(mode)
                self.assertEqual(result["delivery"], "accepted")
                self.paste.assert_awaited_once_with("%8", TEXT)
                self.assertEqual(self.keys(), [key])

    async def test_named_model_with_subagent_shortcut_and_changing_timer(self):
        rule = terminal.RULE
        job = "  ● Agent(self: Check layout) · Gemini Example  Checking layout... · 1m49s"
        status = "Gemini Example · medium · 1 subagent · /agents"
        ready = f"{rule}\n> \n{rule}\n{job}\n{rule}\n? for shortcuts    {status}"
        for unsafe in (ready.replace("> ", "> draft"), ready.replace(job, "1. Allow"),
                       ready.replace("1 subagent", "2 subagents"), ready.replace(" · 1m49s", ""),
                       ready.replace("/agents", "/agents-extra"), ready + " · Enter to confirm"):
            self.screen.side_effect = [unsafe]
            self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()
        self.assertFalse(self.keys())
        echo = ready.replace("> ", "> " + TEXT).replace("? for shortcuts", "").replace("1m49s", "1m50s")
        clear = ready.replace("1m49s", "1m51s")
        for mode, key in (("steer", "M-m"), ("queue", "Enter")):
            with self.subTest(mode=mode):
                self.run.reset_mock()
                self.paste.reset_mock()
                self.screen.side_effect = [ready, echo, clear, clear]
                self.assertEqual((await self.send(mode))["delivery"], "accepted")
                self.paste.assert_awaited_once_with("%8", TEXT)
                self.assertEqual(self.keys(), [key])

    async def test_malformed_progress_and_live_controls_never_allow_paste(self):
        for frame in (child_frame(CHILD, "1. Approve?"), child_frame(CHILD, OTHER, "Allow once"),
                      child_frame(CHILD, OTHER, count=1), child_frame(CHILD, OTHER, hint="Enter to confirm"),
                      child_frame(CHILD, OTHER, draft="unfinished"), child_frame(CHILD, "Unexpected panel"),
                      child_frame(CHILD, OTHER).replace(terminal.RULE + "\n" + CHILD, CHILD),
                      "Queued messages\n" + child_frame(CHILD, OTHER)):
            self.screen.side_effect = [frame]
            result = await self.send()
            self.assertEqual(result["delivery"], "not_attempted")
        self.paste.assert_not_awaited()
        self.assertFalse(self.keys())

    async def test_agent_progress_replaced_by_approval_before_key(self):
        self.screen.side_effect = [child_frame(CHILD, OTHER), child_frame(CHILD, "1. Allow", draft=TEXT)]
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.paste.assert_awaited_once()
        self.assertFalse(self.keys())

    async def test_no_receipt_from_an_old_duplicate_or_a_stuck_draft(self):
        self.messages.insert(0, dict(role="user", text=TEXT))
        self.on_key = lambda: self.messages.append(dict(role="assistant", text=TEXT))
        self.screen.side_effect = [self.frame] + [self.echo] * 8
        result = await self.send()
        self.assertFalse(result["ok"])
        self.assertEqual(result["delivery"], "unknown")
        self.assertEqual(self.keys(), ["M-m"])
        self.paste.assert_awaited_once()

    async def test_current_step_can_finish_before_native_receipt(self):
        self.messages.append(dict(role="user", text=TEXT))
        self.paste.side_effect = lambda *_: self.messages.append(dict(role="tool", text="In progress"))
        self.on_key = lambda: self.messages.extend([dict(role="assistant", text="Step done"),
                                                    dict(role="user", ts="next", text=TEXT)])
        self.assertEqual((await self.send())["delivery"], "recorded")
        self.assertEqual(self.keys(), ["M-m"])

    async def transfer(self):
        self.scope = [terminal.SID, "task", "member"]
        result = await self.node.rpc_followup(terminal.SID, self.chat, TEXT, "steer", side_scope=self.scope)
        self.token = result["receipt"]
        self.assertNotIn(TEXT, repr(self.node._side_receipts))
        return result

    async def check(self, scope=None, binding=None):
        result = await self.node.rpc_side_question(terminal.SID, binding or self.chat, scope or self.scope,
                                                   receipt=self.token)
        return result["delivery"]

    async def test_side_transfer_after_redraw_verifies_only_the_original_writer_and_scope(self):
        self.screen.side_effect = [self.frame, self.echo] + ["redrawing"] * 6
        result = await self.transfer()
        self.assertFalse(result["ok"])
        self.assertEqual(result["delivery"], "unknown")
        self.assertEqual(await self.check(), "pending")
        self.messages.append(dict(role="user", ts="later", text=TEXT))
        self.assertEqual(await self.check(scope=[terminal.SID, "other", "member"]), "expired")
        self.assertEqual(await self.check(binding="other"), "expired")
        self.assertEqual(await self.check(), "recorded")
        self.pid = "999"
        self.assertEqual(await self.check(), "expired")
        self.assertEqual(self.keys(), ["M-m"])
        self.paste.assert_awaited_once()

    async def test_side_transfer_clear_is_not_a_receipt_even_with_old_text_or_model_echo(self):
        self.messages.insert(0, dict(role="user", text=TEXT))
        self.on_key = lambda: self.messages.append(dict(role="assistant", text=TEXT))
        self.screen.side_effect = [self.frame, self.echo] + [self.frame] * 6
        result = await self.transfer()
        self.assertEqual(result["delivery"], "accepted")
        self.assertEqual(await self.check(), "pending")
        self.messages.extend([dict(role="user", text="Different"), dict(role="user", text=TEXT)])
        self.assertEqual(await self.check(), "expired")
        self.assertEqual(self.keys(), ["M-m"])
        self.paste.assert_awaited_once()

    async def test_queued_side_transfer_is_confirmed_only_after_the_matching_user_entry(self):
        queued = self.frame.replace("esc to cancel", "1 queued message")
        self.screen.side_effect = [self.frame, self.echo, queued, queued]
        result = await self.transfer()
        self.assertEqual(result["delivery"], "queued")
        self.assertEqual(await self.check(), "pending")
        self.messages.append(dict(role="user", text=TEXT))
        self.assertEqual(await self.check(), "recorded")
        self.assertEqual(self.keys(), ["M-m"])
        self.paste.assert_awaited_once()

    async def test_delayed_paste_only_waits_before_first_key(self):
        self.screen.side_effect = [self.frame] * 3 + [self.echo, self.frame, self.frame]
        self.assertEqual((await self.send())["delivery"], "accepted")
        self.paste.assert_awaited_once()
        self.assertEqual(self.keys(), ["M-m"])

    async def test_busy_redraw_waits_for_full_echo_before_the_only_key(self):
        ready = child_frame(CHILD, OTHER)
        for mode, key, hint in (("steer", "M-m", ""), ("queue", "Enter", "? for shortcuts")):
            with self.subTest(mode=mode):
                self.run.reset_mock()
                self.paste.reset_mock()
                self.screen.reset_mock()
                self.on_key = lambda: self.assertEqual(self.screen.await_count, 4)
                full = child_frame(CHILD, OTHER, hint=hint, draft=TEXT)
                prefix = full.replace(TEXT, TEXT[:3])
                self.screen.side_effect = [ready, prefix, full.splitlines()[-1], full, ready, ready]
                self.assertEqual((await self.send(mode))["delivery"], "accepted")
                self.paste.assert_awaited_once_with("%8", TEXT)
                self.assertEqual(self.keys(), [key])

    async def test_busy_redraw_stops_at_controls_wrong_text_or_timeout(self):
        partial = self.echo.replace(TEXT, TEXT[:3])
        bound = followups.GEMINI_PASTE_SAMPLES
        for redraw in ([partial] * bound, ["Gemini 0"] * bound, [partial, "Gemini 0 · Enter to confirm"],
                       [partial, self.frame, self.echo.replace(TEXT, "[Pasted text #1 +1 lines]")],
                       [partial, "Gemini 0 · 1 queued message"], [partial, self.echo.replace(TEXT, "changed")]):
            self.paste.reset_mock()
            self.screen.side_effect = [self.frame, *redraw, self.echo, self.frame, self.frame]
            self.assertEqual((await self.send())["delivery"], "unknown")
            self.paste.assert_awaited_once_with("%8", TEXT)
            self.assertFalse(self.keys())

    async def test_native_queue_cannot_be_reported_as_current_turn(self):
        frame = self.frame.replace("esc to cancel", "1 queued message")
        self.screen.side_effect = [self.frame, self.echo, frame, frame]
        self.assertEqual(await self.send(), dict(ok=True, followup="steer", delivery="queued"))
        self.assertEqual(self.keys(), ["M-m"])

    async def test_send_immediately_mode_respects_inverted_keys_and_distinct_receipts(self):
        (self.home / "settings.json").write_text(json.dumps(dict(queuedMessages="send-immediately")))
        self.on_key = lambda: self.messages.append(dict(role="user", text=TEXT))
        self.assertEqual((await self.send())["delivery"], "recorded")
        self.on_key = None
        queued = "Queued messages\n" + self.frame
        self.screen.side_effect = [self.frame, self.echo, queued, queued]
        self.assertEqual((await self.send("queue"))["delivery"], "queued")
        self.assertEqual(self.keys(), ["Enter", "M-m"])

    async def test_survey_setting_preserves_guidance_and_other_overrides_still_block(self):
        cmd = shlex.join(["/example/agy", *agent_settings.AGY_NO_SURVEY, "--model", "example",
                          "--prompt-interactive", "Explain the CLI's --settings option"])
        for command in (cmd, json.dumps(cmd)):
            self.assertFalse(followups._custom_agy_settings(command))
        self.props_value = "0 2 101 1 off " + json.dumps(cmd)
        self.on_key = lambda: self.messages.append(dict(role="user", text=TEXT))
        self.assertEqual((await self.send())["delivery"], "recorded")
        self.assertEqual(self.keys(), ["M-m"])
        for invalid in (cmd + " --settings=custom.json", cmd + " --settings other.json",
                        cmd.replace("false", 'false,"queuedMessages":"send-immediately"'),
                        "agy --settings '{", "sh -c 'agy --settings sample.json'"):
            self.assertTrue(followups._custom_agy_settings(invalid))

    async def test_queue_or_unsafe_terminal_before_paste_preserves_input(self):
        for props, frame in [("0 2 101 1 on agy", self.frame), ("0 2 101 0 off agy", self.frame),
                             ("0 2 101 1 off agy --settings custom.json", self.frame),
                             ("0 2 101 1 off agy", "Queued messages\n" + self.frame),
                             ("0 2 101 1 off agy", self.echo),
                             ("0 2 101 1 off agy", self.frame + "\nEnter to confirm")]:
            self.props_value = props
            self.screen.side_effect = [frame]
            self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()
        self.assertEqual(self.keys(), [])

    async def test_new_user_or_turn_end_during_paste_never_steers(self):
        self.paste.side_effect = lambda *_: self.messages.append(dict(role="user", text="Another task"))
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.paste.side_effect = lambda *_: self.pane.update(conversation_state="idle")
        self.screen.side_effect = [self.frame]
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.assertEqual(self.keys(), [])

    async def test_new_writer_or_mismatching_first_user_not_confirmed(self):
        self.on_key = lambda: self.messages.extend([dict(role="user", text="other"), dict(role="user", text=TEXT)])
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.screen.side_effect = [self.frame, self.echo]
        self.on_key = lambda: setattr(self, "pid", "999")
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.assertEqual(self.keys(), ["M-m", "M-m"])

    async def test_busy_steer_and_automatic_reply_require_full_echo_after_resize(self):
        for auto in (False, True):
            for changed in (True, False):
                with self.subTest(auto=auto, changed=changed):
                    self.configure("agy")
                    self.pane["native_busy"] = True
                    visible = self.echo if auto else self.frame.replace("> ", "> " + TEXT)
                    clipped = self.frame.replace("> ", "> ↑ 4 more lines\n   last line")
                    if changed:
                        visible = visible.replace("> ", "> edited ")
                    self.screen.side_effect = [self.frame, clipped, visible, self.frame, self.frame]
                    events = []

                    @asynccontextmanager
                    async def expand(ref, pid):
                        self.assertEqual((ref, pid), ("%8", "101"))
                        events.append("open")
                        try:
                            yield
                        finally:
                            events.append("close")

                    with patch.object(followups, "expand_gemini", expand):
                        result = await (terminal.BusyReplyQueue.send(self) if auto else self.send())
                    self.assertEqual(events, ["open", "close"])
                    self.paste.assert_awaited_once()
                    self.assertEqual(self.keys(), [] if changed else ["Enter" if auto else "M-m"])
                    self.assertEqual(result["delivery"], "unknown" if changed else "queued" if auto else "accepted")


class GeminiRoutes(unittest.IsolatedAsyncioTestCase):
    setUp = hub.Guidance.setUp

    async def test_receipt_and_mode_must_come_back_from_node(self):
        chat = "agy:" + hub.UID
        self.hub.tasks.update(self.tid, {}, task_chats=[dict(id=self.member, agent="agy", label="gemini",
                              session=hub.SID, kind="tmux", node="mac", binding=chat)])
        for route in ("direct", "task"):
            for value in ("accepted", "queued", "recorded", "", "mismatch"):
                payload = dict(text=TEXT, followup="steer")
                match = dict(node="mac", session=hub.SID)
                if route == "direct":
                    payload.update(expected_chat=chat)
                    call = self.hub.r_send
                else:
                    match["tid"] = self.tid
                    payload.update(participant=self.member)
                    call = self.hub.r_task_chat_message
                req = SimpleNamespace(match_info=match, query={}, content_type="application/json",
                                      json=AsyncMock(return_value=payload))
                result = {"ok": True, "followup": "queue" if value == "mismatch" else "steer"}
                if value:
                    result["delivery"] = "queued" if value == "mismatch" else value
                self.rpc.return_value = result
                response = await call(req)
                data = json.loads(response.body)
                if value in ("", "mismatch"):
                    self.assertEqual(response.status, 409)
                    self.assertEqual(data["delivery"], "unknown")
                else:
                    self.assertEqual(data, result)
