"""Use simulated CLI input and native logs. No agent receives a real request."""
import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aihub import antigravity, followups, relay_send, tmux, transcripts
from aihub.local_mac import MacNode

SID = "tmux:%8"
CHAT = "01234567-89ab-cdef-0123-456789abcdef"
REQUEST = "Verify the current project and give a short summary."
DIGEST = hashlib.sha256(REQUEST.encode()).hexdigest()
REPLY = "[AIHub reply q0123456789ab · T-0002 · @codex → @gemini]\n检查已完成。\n\n[AIHub relay] 仅供参考。"
OTHER = REPLY.replace("q0123456789ab", "qabcdef012345")
RULE = "─" * 80


class BusyReplyQueue(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for module, name in [(transcripts, "codex_home"), (transcripts, "claude_home"), (antigravity, "home")]:
            self.enterContext(patch.object(module, name, return_value=self.home))
        self.resolve = self.enterContext(patch.object(transcripts, "resolve_conversation"))
        self.run = self.enterContext(patch.object(tmux, "run", side_effect=self.props))
        self.screen = self.enterContext(patch.object(tmux, "capture"))
        self.paste = self.enterContext(patch.object(tmux, "paste"))
        self.log = Mock()
        self.enterContext(patch.object(tmux, "transcript_for", return_value=self.log))
        self.configure("codex")

    def configure(self, agent):
        self.node = MacNode.__new__(MacNode)
        self.node._conversation_open = asyncio.Lock()
        self.chat = agent + ":" + CHAT
        self.meta = dict(agent=agent, path=str(self.home / "current.jsonl"), conversation=self.chat)
        self.resolve.return_value = self.meta
        self.pane = dict(id=SID, pane="%8", transcript=self.meta["path"], conversation_alive=True,
                         conversation_state="busy", conversation=self.chat, agent=agent)
        self.node._conversation_pane = AsyncMock(return_value=self.pane)
        self.messages = [dict(role="user", text=REQUEST)]
        self.log.page.side_effect = lambda limit: transcripts.page(self.messages, limit=limit)
        self.props_value = "0 2 101 1 off " + agent
        self.paste.reset_mock(side_effect=True)
        self.run.reset_mock()
        if agent == "agy":
            self.frame = f"{RULE}\n> \n{RULE}\nesc to cancel · Gemini 0"
            self.echo = self.frame.replace("> ", "> " + REPLY)
        else:
            prompt = "❯ " if agent == "claude" else "» "
            self.frame = f"{REQUEST}\n• Working (esc to interrupt)\n{RULE}\n{prompt}\n{RULE}"
            self.echo = self.frame.replace(prompt, prompt + REPLY)
        self.screen.side_effect = [self.frame, self.echo]

    def props(self, command, *args):
        if command == "send-keys":
            return ""
        self.assertEqual(command, "display-message")
        return self.props_value

    def keys(self):
        return [call.args[-1] for call in self.run.await_args_list if call.args[0] == "send-keys"]

    async def send(self, message=REPLY, digest=DIGEST):
        return await self.node.rpc_relay_send(SID, self.chat, message, queue_reply=True, user_digest=digest)

    async def test_replaced_claude_process_behind_same_launcher_cannot_receive_queued_reply(self):
        self.configure("claude")
        with patch.object(tmux, "claude_relay_owner", side_effect=[("101", 111), ("101", 112)]):
            self.assertEqual((await self.send())["delivery"], "unknown")
        self.paste.assert_awaited_once()
        self.assertEqual(self.keys(), [])

    async def test_native_keys_and_late_receipts_with_intervening_assistant_and_tool_output(self):
        for cli, key, behavior in [("codex", "Tab", ""), ("claude", "Enter", ""),
                                    ("agy", "Enter", "queue"), ("agy", "M-m", "send-immediately")]:
            with self.subTest(cli=cli, behavior=behavior):
                self.configure(cli)
                if behavior:
                    (self.home / "settings.json").write_text(json.dumps({"queuedMessages": behavior}))
                self.messages.extend(dict(role="tool", text=str(n)) for n in range(140))
                self.paste.side_effect = lambda *_: self.messages.append(dict(role="assistant", text="Working…"))
                response = await self.send()
                self.assertEqual(response["delivery"], "queued")
                self.assertFalse(response["ok"])
                ident = response["delivery_id"]
                receipt = self.node._delivery_receipts[ident]
                self.assertFalse(receipt.text)
                receipt.start -= relay_send.LIFETIME + 1
                self.messages.extend(dict(role="tool", text=str(n)) for n in range(150))
                result = await self.node.rpc_check_delivery(ident, recover=True)
                self.assertEqual(result["delivery"], "queued")
                self.assertFalse(result["can_recover"])
                self.messages.append(dict(role="user", text=REPLY))
                self.assertTrue((await self.node.rpc_check_delivery(ident, recover=True))["ok"])
                self.assertEqual(self.keys(), [key])
                self.paste.assert_awaited_once_with("%8", REPLY)

    async def test_only_gemini_accepts_a_plain_reply_and_never_selects_a_file(self):
        plain = REPLY.replace("@", "")
        for agent in ("claude", "codex", "agy"):
            self.configure(agent)
            self.assertEqual((await self.send(REPLY.replace("@", "", 1)))["delivery"], "not_attempted")
            if agent != "agy":
                self.assertEqual((await self.send(plain))["delivery"], "not_attempted")
            self.paste.assert_not_awaited()
        self.screen.side_effect = [self.frame, self.echo.replace(REPLY, plain)]
        self.assertEqual((await self.send(plain))["delivery"], "queued")
        self.assertEqual(self.keys(), ["Enter"])
        self.configure("agy")
        picker = "> Type to search workspace files...  File    Keep typing to filter files or directories"
        self.screen.side_effect = [self.frame, f"{RULE}\n> {plain}\n{RULE}\n{picker}\n↑/↓ Navigate · enter Select"]
        self.assertEqual((await self.send(plain))["delivery"], "unknown")
        self.assertEqual(self.keys(), [])

    async def test_concurrent_replies_do_not_share_composer_before_receipt(self):
        self.screen.side_effect = [self.frame, self.echo, self.frame, self.echo.replace(REPLY, OTHER)]
        first, second = await asyncio.gather(self.send(), self.send(OTHER))
        self.assertEqual((first["delivery"], second["delivery"]), ("queued", "not_attempted"))
        self.paste.assert_awaited_once()
        self.messages.append(dict(role="user", text=REPLY))
        self.assertEqual((await self.send(OTHER, hashlib.sha256(REPLY.encode()).hexdigest()))["delivery"], "queued")
        self.assertEqual(self.keys(), ["Tab", "Tab"])

    async def test_queue_eligibility_and_busy_safety_before_paste(self):
        for text, digest in [("hello", DIGEST), (REPLY.replace("reply", "question"), DIGEST),
                             (REPLY, ""), (REPLY, "a" * 64)]:
            self.assertEqual((await self.send(text, digest))["delivery"], "not_attempted")
        for frame in [self.frame.replace("» ", "» draft"), self.frame.replace("» ", "» \n  more"),
                      self.frame + "\nQueued follow-up inputs", self.frame + "\n2 messages queued",
                      self.frame + "\n› 1. Allow\nenter to submit | esc to cancel"]:
            self.screen.side_effect = [frame]
            self.assertEqual((await self.send())["delivery"], "not_attempted")
        for props in ["1 2 100 1 off", "0 13 100 1 off", "0 2 100 0 off", "0 2 100 1 on"]:
            self.props_value = props
            self.screen.side_effect = [self.frame]
            self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()
        self.assertEqual(self.keys(), [])

    async def test_gemini_background_shell_panel_below_composer(self):
        self.configure("agy")
        self.pane["native_busy"] = True
        job = "  ● [00:12:35] python verify.py ... running"
        status = "? for shortcuts        Gemini 0 Sample (Extra High) · 1 task(s)"
        frame = f"{RULE}\n  >   \n{RULE}\n{job}\n{RULE}\n{status}"
        self.assertEqual(tmux.agy_composer(frame), (["   "], status))
        for unsafe in (frame.replace(">   ", "> draft"), "Queued messages\n" + frame,
                       frame.replace(job, "1. Approve\n" + job),
                       frame.replace(job, "● [00:12:35] Approve?"),
                       frame.replace(status, "enter to confirm · " + status)):
            self.screen.side_effect = [unsafe]
            self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()
        echo = frame.replace(">   ", "> " + REPLY).replace(job, job + "\n" + job)
        self.screen.side_effect = [frame, echo.replace("? for shortcuts", "")]
        self.assertEqual((await self.send())["delivery"], "queued")
        self.assertEqual(self.keys(), ["Enter"])
        self.paste.assert_awaited_once_with("%8", REPLY)

    async def test_mixed_background_jobs_verify_the_current_input_only(self):
        self.configure("agy")
        self.pane["native_busy"] = True
        child = "  ● Agent(reader: Check files) · Gemini 0 Sample (High)  Reading... · 6s"
        job = "  ● [00:01:02] python example.py ... running"
        status = "? for shortcuts    Gemini 0 Sample · 1 task(s) · 1 subagent(s)"
        frame = f"{RULE}\n> \n{RULE}\n{child}\n{job}\n{RULE}\n{status}"
        self.screen.side_effect = [frame, frame.replace("> ", "> " + REPLY).replace("? for shortcuts", "")]
        self.assertEqual((await self.send())["delivery"], "queued")
        self.assertEqual(self.keys(), ["Enter"])
        self.paste.assert_awaited_once()
        for malformed in (frame.replace(child, "1. Approve?"), frame.replace(" · 6s", ""),
                          frame.replace(job, "Unknown action")):
            self.assertIsNone(tmux.agy_frame(malformed))
            self.assertEqual(followups.composer_state(malformed, "agy", "", "idle"), "unknown")

    async def test_busy_named_gemini_with_dot_effort_and_folded_reply(self):
        reply = REPLY.replace("检查已完成。", "line\n" * 131 + "ok")
        self.assertEqual(len(reply.split("\n")), 135)
        for label, expected in (("medium", True), ("medium · 1 task(s)", True),
                                ("medium · 2 tasks · /tasks", True), ("medium · /tasks", False),
                                ("choose", False), ("medium · Enter to confirm", False)):
            with self.subTest(label=label):
                self.configure("agy")
                self.pane["native_busy"] = True
                footer = "esc to cancel" + " " * 120 + "Gemini Sample · " + label
                echo = f"{RULE}\n> [Pasted text #1 +135 lines]\n{RULE}\n{footer}"
                self.screen.side_effect = [self.frame, echo]
                result = await self.send(reply)
                self.assertEqual(result["delivery"], "queued" if expected else "unknown")
                self.assertEqual(self.keys(), ["Enter"] if expected else [])
                self.paste.assert_awaited_once()

    async def test_gemini_finishes_during_paste_only_send_the_initial_enter(self):
        long_reply = REPLY.replace("检查已完成。", "步骤\n" * 37 + "检查已完成。")
        for visible in (long_reply, "[Pasted text #1 +41 lines]"):
            self.configure("agy")
            self.pane["native_busy"] = True
            def finish(*_):
                self.pane.update(native_busy=False, conversation_state="starting")
                self.messages.append(dict(role="assistant", text="Already checked"))
            self.paste.side_effect = finish
            self.screen.side_effect = [self.frame, f"{RULE}\n> {visible}\n{RULE}\nGemini 0 Sample"]
            result = await self.send(long_reply)
            self.assertEqual(result["delivery"], "queued")
            await self.node.rpc_check_delivery(result["delivery_id"], recover=True)
            self.assertEqual(self.keys(), ["Enter"])
            self.paste.assert_awaited_once()

    async def test_gemini_finishing_turn_draft_or_alternate_key_never_submits(self):
        for case in ("draft", "wrong count", "approval", "new request", "alternate"):
            self.configure("agy")
            if case == "alternate":
                (self.home / "settings.json").write_text(json.dumps({"queuedMessages":"send-immediately"}))
            def finish(*_):
                self.pane.update(native_busy=False, conversation_state="starting")
                if case == "new request":
                    self.messages.append(dict(role="user", text="changed task"))
            self.paste.side_effect = finish
            visible = {"draft": "edited", "wrong count": "[Pasted text #1 +45 lines]"}.get(case, REPLY)
            status = "Gemini 0 Sample" + (" · enter to confirm" if case == "approval" else "")
            self.screen.side_effect = [self.frame, f"{RULE}\n> {visible}\n{RULE}\n{status}"]
            result = await self.send()
            self.assertEqual(result["delivery"], "unknown")
            self.assertEqual(self.keys(), [])

    async def test_native_gemini_busy_with_hidden_status_and_queued_controls(self):
        self.configure("agy")
        self.pane["native_busy"] = True
        self.screen.side_effect = ["Queued messages\n" + self.frame, self.frame,
                                   self.echo.replace("esc to cancel · ", "")]
        self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.assertEqual((await self.send())["delivery"], "queued")
        self.assertEqual(self.keys(), ["Enter"])

    async def test_changed_target_or_prompt_after_paste_never_send_a_key(self):
        for reason, switch in [
            ("idle", lambda: self.pane.update(conversation_state="idle")),
            ("binding", lambda: self.pane.update(conversation="different")),
            ("pid", lambda: setattr(self, "props_value", "0 2 102 1 off")),
            ("request", lambda: self.messages.append(dict(role="user", text="other task"))),
            ("approval", lambda: setattr(self.screen, "side_effect", [self.echo + "\n› 1. Allow"])),
            ("modified paste", lambda: setattr(self.screen, "side_effect", [self.echo.replace("已", "未")])),
        ]:
            with self.subTest(reason=reason):
                self.configure("codex")
                self.paste.side_effect = lambda *_: switch()
                response = await self.send()
                self.assertEqual(response["delivery"], "unknown")
                self.assertFalse((await self.node.rpc_check_delivery(response["delivery_id"],
                                                                     recover=True))["can_recover"])
                self.assertEqual(self.keys(), [])

    async def test_native_queue_accepts_reply_about_queued_messages(self):
        for agent in ("codex", "agy", "claude"):
            with self.subTest(agent=agent):
                self.configure(agent)
                reply = REPLY.replace("检查已完成。", "Queued messages and queued follow-up inputs")
                self.screen.side_effect = [self.frame, self.echo.replace(REPLY, reply)]
                self.assertEqual((await self.send(reply))["delivery"], "queued")

    async def test_gemini_merged_guidance_completes_original_delivery_without_resending(self):
        self.configure("agy")
        reply = REPLY + " Return address task:T-0002:gemini:" + "a" * 28 + "."
        self.screen.side_effect = [self.frame, self.echo.replace(REPLY, reply)]
        ident = (await self.send(reply))["delivery_id"]
        for invalid in (reply + " changed", reply + "\n[AIHub call c1]", reply[:-1] + "\nguidance"):
            self.messages.append(dict(role="user", text=invalid))
            self.assertFalse((await self.node.rpc_check_delivery(ident, recover=True))["ok"])
        self.messages.append(dict(role="user", text=reply + "\n请继续"))
        self.assertTrue((await self.node.rpc_check_delivery(ident, recover=True))["ok"])
        self.assertEqual(self.keys(), ["Enter"])
        self.paste.assert_awaited_once()

    async def test_guidance_and_rewritten_log_before_receipt(self):
        self.configure("agy")
        ident = (await self.send())["delivery_id"]
        self.messages.extend([dict(role="user", text="new guidance"), dict(role="assistant", text=REPLY),
                              dict(role="user", text=REPLY + " changed")])
        self.log.page.side_effect = lambda limit: dict(transcripts.page(self.messages), messages_revision="changed")
        self.assertFalse((await self.node.rpc_check_delivery(ident, recover=True))["ok"])
        self.messages.append(dict(role="user", text=REPLY))
        self.assertTrue((await self.node.rpc_check_delivery(ident, recover=True))["ok"])
        self.assertEqual(self.keys(), ["Enter"])

    async def test_wrong_message_and_expiry_do_not_confirm_or_replay(self):
        ident = (await self.send())["delivery_id"]
        self.messages.append(dict(role="user", text=OTHER))
        self.assertFalse((await self.node.rpc_check_delivery(ident, recover=True))["ok"])
        self.messages[:] = [dict(role="user", text=REPLY)]
        self.assertFalse((await self.node.rpc_check_delivery(ident, recover=True))["ok"])
        self.node._delivery_receipts[ident].start -= relay_send.QUEUE_LIFETIME + 1
        self.assertEqual((await self.node.rpc_check_delivery(ident, recover=True))["delivery"], "expired")
        self.assertEqual(self.keys(), ["Tab"])

    async def test_old_matching_native_entry_never_repeats_a_reply(self):
        self.messages.insert(0, dict(role="user", text=REPLY))
        self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()
