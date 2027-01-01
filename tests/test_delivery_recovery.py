"""Exercise the real receipt and log readers with synthetic tmux frames and temporary JSONL files."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from aihub import antigravity, relay_send, tmux, transcripts


SESSION = "tmux:%8"
TEXT = "[AIHub question q1234 · T-0001 · @a → @b]\n请核查状态，并汇报结果。"
PRIOR = "An earlier request identifying this conversation on screen."
RULE = "─" * 96


class DeliveryRecovery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.node = SimpleNamespace(_conversation_pane=self.pane)
        for module, name in ((transcripts, "codex_home"), (transcripts, "claude_home"), (antigravity, "home")):
            self.enterContext(patch.object(module, name, return_value=self.home))
        self.enterContext(patch.object(transcripts, "_cache", {}))
        self.resolve = self.enterContext(patch.object(transcripts, "resolve_conversation"))
        self.enterContext(patch.object(antigravity, "thread_id", return_value="fixture"))
        self.lookup = self.enterContext(patch.object(antigravity, "lookup"))
        self.enterContext(patch.object(tmux, "run", side_effect=self.run_tmux))
        self.enterContext(patch.object(tmux, "capture", side_effect=self.screen))
        self.paste = self.enterContext(patch.object(tmux, "paste", side_effect=self.on_paste))
        self.enterContext(patch.object(relay_send.asyncio, "sleep", side_effect=lambda delay: self.tick(delay)))
        self.reset()

    def reset(self, agent="codex"):
        self.agent = agent
        self.chat = agent + ":" + str(uuid4())
        self.path = self.home / f"{uuid4()}.jsonl"
        self.meta = dict(agent=agent, conversation=self.chat, path=str(self.path))
        self.resolve.return_value = self.meta
        self.lookup.return_value = dict(path=str(self.path), title="fixture")
        self.draft = self.overlay = ""
        self.pid, self.presses, self.steps = 100, 0, 0
        self.show_on_paste, self.receipt_on_key = True, 0
        self.tick = lambda _: None
        self.paste.reset_mock()
        self.append(TEXT)   # An old matching entry must not confirm this delivery.
        self.append(PRIOR)

    def append(self, text):
        if self.agent == "agy":
            event = dict(type="USER_INPUT", source="USER_EXPLICIT", step_index=self.steps, status="DONE",
                         content=f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>private")
        elif self.agent == "claude":
            content = f'<pasted_content id="note">\n{text}\n</pasted_content id="note">'
            event = dict(type="user", message=dict(content=content))
        else:
            event = dict(type="event_msg", payload=dict(type="user_message", message=text))
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        self.steps += 1

    def screen(self, *_):
        marker = {"codex": "»", "claude": "❯", "agy": ">"}[self.agent]
        status = "Gemini 0 Sample" if self.agent == "agy" and self.draft else "? for shortcuts"
        return f"{PRIOR}\n{RULE}\n{marker} {self.draft}\n{RULE}\n{status}{self.overlay}"

    async def pane(self, meta):
        self.assertEqual(meta, self.meta)
        return dict(id=SESSION, pane="%8", agent=self.agent, conversation=self.chat, conversation_alive=True,
                    transcript=str(self.path), conversation_state=tmux.conversation_terminal_state(self.agent, self.screen()))

    def on_paste(self, ref, text):
        self.assertEqual((ref, text), ("%8", TEXT))
        if self.show_on_paste:
            self.draft = text

    def run_tmux(self, command, *args):
        if command == "display-message":
            return f"0 2 {self.pid} 1 off" if "pane_pid" in args[-1] else "0 2"
        self.assertEqual((command, *args), ("send-keys", "-t", "%8", "Enter"))
        self.presses += 1
        if self.presses == self.receipt_on_key:
            self.append(TEXT)
        return ""

    async def send(self):
        return await relay_send.deliver(self.node, SESSION, self.chat, TEXT)

    async def check(self, result, *, recover=True):
        return await relay_send.check(self.node, result["delivery_id"], recover=recover)

    async def test_two_samples_of_same_draft_can_recover_one_lost_enter_for_each_cli(self):
        for agent in ("agy", "codex", "claude"):
            with self.subTest(agent=agent):
                self.reset(agent)
                self.receipt_on_key = 2
                result = await self.send()
                self.assertEqual(result["delivery"], "delivered")
                self.assertEqual(self.presses, 2)
                self.assertEqual((await self.check(result))["enter_count"], 2)
                self.paste.assert_awaited_once()

    async def test_lost_claude_registration_on_final_recovery_sample_cancels_retry(self):
        self.reset("claude")
        owner = ("100", 102)
        with patch.object(tmux, "claude_relay_owner", side_effect=[owner, owner, owner, None]) as verify:
            self.assertEqual((await self.send())["delivery"], "unknown")
        self.assertEqual(verify.await_count, 4)
        self.assertEqual(self.presses, 1)
        self.paste.assert_awaited_once()

    async def test_empty_pre_paste_frame_then_render_then_one_enter(self):
        self.show_on_paste = False
        self.receipt_on_key = 1

        def render(delay):
            self.assertEqual(self.presses, 0)
            self.draft = TEXT

        self.tick = render
        self.assertTrue((await self.send())["ok"])
        self.assertEqual(self.presses, 1)
        self.paste.assert_awaited_once()

    async def test_long_codex_paste_needs_live_writer_on_a_static_pin(self):
        async def pinned(meta):
            pane = await self.pane(meta)
            return dict(pane, pin_only=True, resume_verified=pane["conversation_state"] == "idle")

        def wrap(ref, text):
            self.draft = "\n  ".join(text[i:i + 3] for i in range(0, len(text), 3))

        self.node._conversation_pane = pinned
        self.paste.side_effect = wrap
        for owner, sent in ((None, False), ((100, 101), True)):
            self.reset()
            self.receipt_on_key = 1
            with self.subTest(owner=owner), patch.object(tmux, "codex_server_owner", return_value=owner) as verify:
                self.assertEqual((await self.send())["ok"], sent)
                verify.assert_awaited_once()
                self.assertEqual(self.presses, int(sent))
                self.paste.assert_awaited_once()

    async def test_no_initial_render_manual_checks_are_bounded_even_without_a_receipt(self):
        self.show_on_paste = False
        result = await self.send()
        self.assertEqual(result["delivery"], "unknown")
        self.draft = TEXT
        self.assertEqual((await self.check(result, recover=False))["enter_count"], 0)
        for count in (1, 2, 2, 2):
            status = await self.check(result)
            self.assertEqual(status["enter_count"], count)
            self.assertFalse(status["ok"])
        self.assertFalse(status["can_recover"])
        self.assertEqual(self.presses, 2)
        self.paste.assert_awaited_once()
        self.append(TEXT)
        self.assertTrue((await self.check(result))["ok"])
        self.assertEqual(self.presses, 2)

    async def test_late_receipt_during_final_composer_recheck_cancels_extra_enter(self):
        def arrive(delay):
            if delay == .25:
                self.append(TEXT)

        self.tick = arrive
        self.assertTrue((await self.send())["ok"])
        self.assertEqual(self.presses, 1)
        self.paste.assert_awaited_once()

    async def test_other_user_submitted_before_first_key(self):
        self.show_on_paste = False

        def manual_submit(delay):
            self.append("Another message from the terminal")
            self.draft = TEXT

        self.tick = manual_submit
        result = await self.send()
        self.assertFalse(result["ok"])
        self.append(TEXT)
        self.assertFalse((await self.check(result))["ok"])
        self.assertEqual(self.presses, 0)
        self.paste.assert_awaited_once()

    async def test_changed_composer_process_or_log_prevents_retry(self):
        def replace_log():
            other = self.path.with_suffix(".other")
            other.write_bytes(self.path.read_bytes())
            other.replace(self.path)

        for reason, change in (
            ("pid", lambda: setattr(self, "pid", 200)),
            ("replacement", replace_log),
            ("log advanced", lambda: self.append("someone else's request")),
            ("user changed draft", lambda: setattr(self, "draft", TEXT.replace("核查", "修改"))),
            ("partial paste", lambda: setattr(self, "draft", TEXT[:25])),
            ("collapsed paste", lambda: setattr(self, "draft", "[Pasted Content 900 chars]")),
            ("empty", lambda: setattr(self, "draft", "")),
            ("approval", lambda: setattr(self, "overlay", "\n› 1. Allow\nenter to submit | esc to cancel")),
        ):
            with self.subTest(reason=reason):
                self.reset()
                self.tick = lambda delay: change() if delay == .25 else None
                result = await self.send()
                self.assertEqual(result["delivery"], "unknown")
                self.assertFalse((await self.check(result))["can_recover"])
                self.assertEqual(self.presses, 1)
                self.paste.assert_awaited_once()

    async def test_new_paste_invalidates_old_recovery_and_expiry_disables_keys(self):
        self.show_on_paste = False
        old = await self.send()
        new = await self.send()
        self.draft = TEXT
        self.assertFalse((await self.check(old))["can_recover"])
        receipt = self.node._delivery_receipts[new["delivery_id"]]
        receipt.start -= relay_send.REPAIR_WINDOW + 1
        self.assertFalse((await self.check(new))["can_recover"])
        receipt.start -= relay_send.LIFETIME
        self.assertEqual((await self.check(new))["delivery"], "expired")
        self.assertEqual(self.presses, 0)
