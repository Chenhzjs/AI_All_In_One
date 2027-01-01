"""Gemini CLI relays using synthetic terminal frames and transcript events only."""
import unittest
from unittest.mock import patch

from aihub import tmux, transcripts

if __package__:
    from . import test_relay_send as fixtures
else:
    import test_relay_send as fixtures


RULE = "─" * 200
MODEL = "Gemini 0 Sample (Extra High)"
IDLE = f"{RULE}\n> \n{RULE}\n? for shortcuts     {MODEL}"
HEADER = "[AIHub question q123456789abc · T-0002 · @codex → @gemini]"
REVIEW = "请核对中文与英文混排的图表说明，以及不同屏幕尺寸下页面是否正常换行。" * 26
RELAY = "[AIHub relay] Return your answer in the final reply."
QUESTION = f"{HEADER}\n{REVIEW}\n\n{RELAY}"


def composer(lines):
    return f"{RULE}\n> " + "\n  ".join(lines) + f"\n{RULE}\n{MODEL}"


FILLED = composer([HEADER, *(REVIEW[i:i + 88] for i in range(0, len(REVIEW), 88)), "", RELAY])


class GeminiSubmit(unittest.IsolatedAsyncioTestCase):
    configure = fixtures.RelaySend.configure
    keys = fixtures.RelaySend.keys
    send = fixtures.RelaySend.send

    def setUp(self):
        fixtures.RelaySend.setUp(self)
        self.configure("agy")
        self.paste.side_effect = self.on_paste

    def on_paste(self, ref, text):
        self.pasted = text

    def frames(self, before=IDLE, after=FILLED, *, props="0 52 100 1 off", receipt=True, **changes):
        self.pasted = ""
        self.run.reset_mock()
        self.paste.reset_mock()
        self.screen.side_effect = lambda *_: after if self.pasted else before
        current = dict(self.pane, conversation_state=tmux._agy_state(before))
        updated = dict(self.pane, conversation_state=tmux._agy_state(after))
        updated.update(changes)
        self.panes.side_effect = lambda **_: [updated if self.pasted else current]
        self.after_props = props
        self.receipt = receipt
        self.messages = []
        self.revision = "original"
        self.log.page.side_effect = lambda **kw: dict(transcripts.page(self.messages, **kw),
                                                     messages_revision=self.revision)

    async def props(self, *args):
        if args[0] == "send-keys":
            if self.receipt:
                self.messages.append(dict(role="user", text=self.pasted if self.receipt is True else self.receipt))
            return ""
        return self.after_props if self.pasted else "0 2 100 1 off"

    async def test_long_wrapped_question_with_no_shortcut_hint_submits_once(self):
        self.assertGreater(len(FILLED.splitlines()), 12)
        self.frames()
        self.assertTrue((await self.send(QUESTION))["ok"])
        self.paste.assert_awaited_once_with("%8", QUESTION)
        self.assertEqual(self.keys(), [("send-keys", "-t", "%8", "Enter")])

    async def test_named_model_with_tasks_shortcut_keeps_verified_composer(self):
        footer = "Gemini Sample · high · 1 task(s) · /tasks"
        job = "● [00:01:03] python example.py ... running"
        before = f"{RULE}\n> \n{RULE}\n{job}\n{RULE}\n? for shortcuts  {footer}"
        after = before.replace("> ", "> " + HEADER).replace("? for shortcuts", "")
        self.frames(before, after)
        self.assertEqual((await self.send(HEADER))["delivery"], "delivered")
        self.paste.assert_awaited_once_with("%8", HEADER)
        self.assertEqual(self.keys(), [("send-keys", "-t", "%8", "Enter")])

    async def test_approval_phrases_in_the_exact_message_are_not_live_controls(self):
        lines = [HEADER, "Would you like to run this check?", "Translate ‘allow once’ into Chinese."]
        self.frames(after=composer(lines))
        self.assertTrue((await self.send("\n".join(lines)))["ok"])
        self.assertEqual(self.keys(), [("send-keys", "-t", "%8", "Enter")])

    async def test_different_or_missing_receipt_does_not_retry_or_claim_success(self):
        with patch("aihub.relay_send.asyncio.sleep"):
            for receipt in (False, HEADER + "\nA different question"):
                with self.subTest(receipt=receipt):
                    self.frames(receipt=receipt)
                    self.assertEqual((await self.send(QUESTION))["delivery"], "unknown")
                    self.paste.assert_awaited_once_with("%8", QUESTION)
                    self.assertEqual(self.keys(), [("send-keys", "-t", "%8", "Enter")])

    async def test_delayed_receipt_in_a_long_transcript_confirms_only_one_enter(self):
        self.frames(receipt=False)
        self.messages.extend(dict(role="assistant", text=f"Earlier note {i}") for i in range(24))

        def receive(_delay):
            self.assertEqual(self.keys(), [("send-keys", "-t", "%8", "Enter")])
            self.messages.append(dict(role="user", text=QUESTION))

        with patch("aihub.relay_send.asyncio.sleep", side_effect=receive) as sleep:
            self.assertTrue((await self.send(QUESTION))["ok"])
        sleep.assert_awaited_once()
        self.paste.assert_awaited_once_with("%8", QUESTION)
        self.assertEqual(self.keys(), [("send-keys", "-t", "%8", "Enter")])

    async def test_transcript_changed_during_paste_never_presses_enter(self):
        def advance(ref, text):
            self.on_paste(ref, text)
            self.messages.append(dict(role="user", text="someone else's message"))

        self.frames()
        self.paste.side_effect = advance
        self.assertEqual((await self.send(QUESTION))["delivery"], "unknown")
        self.paste.assert_awaited_once_with("%8", QUESTION)
        self.assertEqual(self.keys(), [])

    async def test_same_size_transcript_rewritten_during_paste_never_presses_enter(self):
        def rewrite(ref, text):
            self.on_paste(ref, text)
            self.messages[0] = dict(role="user", text="replacement")
            self.revision = "rewritten"

        self.frames()
        self.messages.append(dict(role="user", text="previous"))
        self.paste.side_effect = rewrite
        self.assertEqual((await self.send(QUESTION))["delivery"], "unknown")
        self.paste.assert_awaited_once_with("%8", QUESTION)
        self.assertEqual(self.keys(), [])

    async def test_preexisting_transcript_entry_cannot_confirm_a_new_submission(self):
        self.frames(receipt=False)
        self.messages.append(dict(role="user", text=QUESTION))
        with patch("aihub.relay_send.asyncio.sleep"):
            self.assertFalse((await self.send(QUESTION))["ok"])
        self.assertLessEqual(len(self.keys()), 1)

    async def test_drafts_and_no_visible_input_never_paste(self):
        for screen in (composer(["unfinished"]), IDLE.replace("> ", "> existing draft"),
                       IDLE.replace("> ", "> \n  another draft"), FILLED,
                       "Starting Gemini…", IDLE + "\nAllow once"):
            with self.subTest(ending=screen[-50:]):
                self.frames(before=screen)
                self.assertEqual((await self.send(QUESTION))["delivery"], "not_attempted")
                self.paste.assert_not_awaited()
                self.assertEqual(self.keys(), [])

    async def test_only_the_current_complete_composer_can_submit(self):
        for screen in (FILLED + "\n" + IDLE, FILLED + "\n" + composer(["somebody else's draft"]),
                       composer([HEADER, RELAY]), FILLED.replace("换行", "覆盖", 1),
                       FILLED.replace(MODEL, "unknown shell $"), FILLED + "\nPress Enter to confirm",
                       FILLED + "\nAllow once", FILLED + "\nesc to cancel", "Starting Gemini…"):
            with self.subTest(ending=screen[-65:]):
                self.frames(after=screen)
                self.assertEqual((await self.send(QUESTION))["delivery"], "unknown")
                self.paste.assert_awaited_once_with("%8", QUESTION)
                self.assertEqual(self.keys(), [])

    async def test_binding_and_process_checks_survive_a_matching_paste(self):
        for change in (dict(conversation="agy:other"), dict(transcript="/other/chat.jsonl"),
                       dict(conversation_alive=False), dict(native_busy=True),
                       dict(props="0 52 101 1 off"), dict(props="0 52 100 1 on"),
                       dict(props="1 52 100 1 off"), dict(props="0 52 100 0 off")):
            with self.subTest(change=change):
                self.frames(**change)
                self.assertEqual((await self.send(QUESTION))["delivery"], "unknown")
                self.paste.assert_awaited_once_with("%8", QUESTION)
                self.assertEqual(self.keys(), [])

    async def test_named_model_and_partial_render_wait_for_full_text(self):
        model = "Gemini Example (Extra High) · Agent"
        filled = FILLED.replace(MODEL, model)
        partial = filled.replace(RELAY, RELAY[:-8])
        self.frames(after=filled)
        self.screen.side_effect = [IDLE, partial, model, filled]
        with patch("aihub.relay_send.asyncio.sleep"):
            self.assertTrue((await self.send(QUESTION))["ok"])
        self.paste.assert_awaited_once()
        self.assertEqual(self.keys(), [("send-keys", "-t", "%8", "Enter")])

        for screen in (partial, filled.replace(model, "Gemini Example (Extra High) · Confirm execution"),
                       filled.replace(model, "Gemini Example (Extra High) · Allow once")):
            self.frames(after=screen)
            with patch("aihub.relay_send.asyncio.sleep"):
                self.assertFalse((await self.send(QUESTION))["ok"])
            self.assertFalse(self.keys())

    async def test_idle_redraw_with_shortcut_hint_requires_complete_echo(self):
        filled = FILLED.replace(MODEL, "? for shortcuts     " + MODEL)
        prefix = filled.replace(RELAY, RELAY[:-8])
        self.frames(after=filled)
        self.screen.side_effect = [IDLE, prefix, filled.splitlines()[-1], filled]
        with patch("aihub.relay_send.asyncio.sleep"):
            self.assertTrue((await self.send(QUESTION))["ok"])
        self.assertEqual(self.screen.await_count, 4)
        self.paste.assert_awaited_once_with("%8", QUESTION)
        self.assertEqual(self.keys(), [("send-keys", "-t", "%8", "Enter")])

        for invalid in (composer(["[Pasted text #1 +4 lines]"]), MODEL + " · Allow once", MODEL + " · 1 queued message",
                        MODEL + " · esc to cancel", prefix.replace("中文", "改写", 1)):
            with self.subTest(frame=invalid[-60:]):
                self.frames(after=filled)
                self.screen.side_effect = [IDLE, prefix, invalid, filled]
                with patch("aihub.relay_send.asyncio.sleep"):
                    self.assertFalse((await self.send(QUESTION))["ok"])
                self.paste.assert_awaited_once_with("%8", QUESTION)
                self.assertFalse(self.keys())

    def cropped(self, expanded, *, flags="1 0 0 agy 0", local=""):
        hidden = composer(["↑ 8 more lines", *FILLED.splitlines()[-5:-2]])
        self.frames(after=hidden)
        self.height = "50"
        self.resizes = []
        self.options = []

        async def window(cmd, *args):
            if cmd == "display-message" and "window_id" in args[-1]:
                mode = "manual" if self.height != "50" else local or "latest"
                return f"@9 100 200 {self.height} {mode} {flags}"
            if cmd == "show-options":
                return local
            if cmd == "resize-window":
                self.height = args[-1]
                self.resizes.append(self.height)
                return ""
            if cmd == "set-option":
                self.options.append(args)
                return ""
            return await self.props(cmd, *args)

        self.run.side_effect = window
        self.screen.side_effect = lambda *_: IDLE if not self.pasted else hidden if self.height == "50" else expanded

    async def test_clipped_draft_requires_full_match_and_restores_window_on_every_exit(self):
        for expanded, local, ok in ((FILLED, "", True), (FILLED.replace(HEADER, "Changed"), "smallest", False),
                                    (composer(["↑ 2 more lines", RELAY]), "manual", False),
                                    (composer(["[Pasted text #1 +4 lines]"]), "", False),
                                    (FILLED + "\nPress Enter to confirm", "", False)):
            with self.subTest(local=local, ok=ok):
                self.cropped(expanded, local=local)
                with patch("aihub.relay_send.asyncio.sleep"):
                    self.assertEqual((await self.send(QUESTION))["ok"], ok)
                self.assertEqual(self.resizes, ["320", "50"])
                self.assertEqual(self.options, [] if local == "manual" else [
                    ("-w", "-t", "@9", "window-size", local) if local else ("-wu", "-t", "@9", "window-size")])
                self.paste.assert_awaited_once()
                self.assertEqual(self.keys(), [("send-keys", "-t", "%8", "Enter")] if ok else [])

    async def test_clipped_draft_never_resizes_attached_shared_or_unmanaged_windows(self):
        for flags in ("1 1 0 agy 0", "2 0 0 agy 0", "1 0 1 agy 0", "1 0 0 other 0", "1 0 0 agy 1"):
            self.cropped(FILLED, flags=flags)
            self.assertFalse((await self.send(QUESTION))["ok"])
            self.assertFalse(self.resizes)
            self.assertFalse(self.keys())
