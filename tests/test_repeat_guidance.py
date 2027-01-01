"""Use the real node follow-up route with synthetic terminal frames and transcripts."""
import asyncio
import unittest

from aihub import followups

if __package__:
    from . import test_gemini_steer as gemini
else:
    import test_gemini_steer as gemini


class RepeatGuidance(unittest.IsolatedAsyncioTestCase):
    setUp = gemini.GeminiSteer.setUp
    configure = gemini.GeminiSteer.configure
    keys = gemini.GeminiSteer.keys
    props = gemini.GeminiSteer.props

    def queued(self, n):
        return self.frame.replace("esc to cancel", f"{n} queued message" + ("s" if n > 1 else ""))

    def frames(self, before, text, after):
        return [before, before.replace("> ", "> " + text), after, after]

    async def send(self, text, mode="steer", anchor=""):
        return await self.node.rpc_followup(self.pane["id"], self.chat, text, mode, anchor)

    async def test_three_sends_one_turn_serialized_once_each(self):
        one, two, three = map(self.queued, (1, 2, 3))
        self.screen.side_effect = [*self.frames(self.frame, "first", one),
                                   *self.frames(one, "second", two), *self.frames(two, "second", three)]
        results = await asyncio.gather(self.send("first"), self.send("second", "queue"), self.send("second"))
        self.assertEqual([r["delivery"] for r in results], ["queued"] * 3)
        self.assertEqual([c.args[1] for c in self.paste.await_args_list], ["first", "second", "second"])
        self.assertEqual(self.keys(), ["M-m", "Enter", "M-m"])

    async def test_previous_label_is_not_a_new_queue_receipt(self):
        label = "Queued messages\n" + self.frame
        self.screen.side_effect = [*self.frames(self.frame, "one", label), label, label,
                                   *self.frames(label, "two", label)[1:]]
        self.assertEqual((await self.send("one"))["delivery"], "queued")
        self.assertEqual((await self.send("two"))["delivery"], "accepted")
        self.assertEqual(self.keys(), ["M-m", "M-m"])
        self.assertEqual(self.paste.await_count, 2)
        self.assertEqual(followups.composer_state(label, "agy", "", "busy"), "unknown")

    async def test_native_queue_rows_with_constant_edit_hint_and_sending_indicator(self):
        box = self.frame.replace("esc to cancel", "Press up to edit queued messages")
        one = "▸ one (alt+m to send immediately)\n" + box
        two = "▸ one\n▸ two (alt+m to send immediately)\n" + box
        three = "▸ one\n▸ two\n▸ three\n  ⎿  Sending to agent...\n" + box
        self.screen.side_effect = [*self.frames(one, "two", two), *self.frames(two, "three", three)]
        self.assertEqual((await self.send("two", "queue"))["delivery"], "queued")
        self.assertEqual((await self.send("three"))["delivery"], "accepted")
        self.assertEqual(self.keys(), ["Enter", "M-m"])
        self.assertEqual(followups.composer_state(one, "agy", "", "busy", native_busy=True), "unknown")

    async def test_numbered_native_queue_after_reload_and_stuck_second_draft(self):
        one = self.queued(1)
        self.screen.side_effect = self.frames(one, "two", one)
        self.assertEqual((await self.send("two"))["delivery"], "accepted")
        self.screen.side_effect = [one] + [one.replace("> ", "> third")] * 7
        self.assertEqual((await self.send("third"))["delivery"], "unknown")
        self.assertEqual(self.keys(), ["M-m", "M-m"])
        self.assertEqual(self.paste.await_count, 2)

    async def test_recorded_first_message_with_queue_still_on_screen(self):
        label = "Queued messages\n" + self.frame
        self.screen.side_effect = [*self.frames(self.frame, "one", label)[:2], *self.frames(label, "two", label)]
        self.on_key = lambda: self.messages.append(dict(role="user", text="one"))
        self.assertEqual((await self.send("one"))["delivery"], "recorded")
        self.on_key = None
        self.assertEqual((await self.send("two"))["delivery"], "accepted")
        self.assertEqual(self.keys(), ["M-m", "M-m"])

    async def test_new_item_or_approval_while_pasting_never_gets_a_key(self):
        for changed in (self.queued(2), self.queued(1) + " · Enter to confirm"):
            self.screen.side_effect = [self.queued(1), changed.replace("> ", "> extra")]
            self.assertEqual((await self.send("extra"))["delivery"], "unknown")
        self.assertEqual(self.paste.await_count, 2)
        self.assertFalse(self.keys())

    async def test_queue_never_authorizes_draft_approval_or_changed_turn(self):
        one = self.queued(1)
        self.screen.side_effect = self.frames(self.frame, "one", one)
        self.assertEqual((await self.send("one"))["delivery"], "queued")
        for frame in [one.replace("> ", "> unsent"), one + " · Enter to confirm", one.replace("> ", "> \n  draft")]:
            self.screen.side_effect = [frame]
            self.assertEqual((await self.send("two"))["delivery"], "not_attempted")
        self.screen.side_effect = self.frames(one, "two", self.queued(2))
        self.paste.side_effect = lambda *_: self.messages.append(dict(role="user", text="other"))
        self.assertEqual((await self.send("two"))["delivery"], "unknown")
        self.assertEqual(self.keys(), ["M-m"])
        self.assertEqual(self.paste.await_count, 2)

    async def test_label_does_not_follow_a_new_process_or_another_request(self):
        label = "Queued messages\n" + self.frame
        self.screen.side_effect = [*self.frames(self.frame, "one", label), label, label]
        self.assertEqual((await self.send("one"))["delivery"], "queued")
        original = self.props_value
        self.props_value = original.replace("101", "202")
        self.assertEqual((await self.send("two"))["delivery"], "not_attempted")
        self.props_value = original
        self.messages.append(dict(role="user", text="another request"))
        self.assertEqual((await self.send("two"))["delivery"], "not_attempted")
        self.paste.assert_awaited_once()
        self.assertEqual(self.keys(), ["M-m"])

    async def test_runner_only_accepts_latest_pending_marker_on_same_request(self):
        start = "[AIHub call c1-example "
        self.messages[0]["text"] = start + "run]"
        first, second = ("[AIHub guidance " + c * 20 + "]" for c in "ab")
        one, two = self.queued(1), self.queued(2)
        self.screen.side_effect = [*self.frames(self.frame, first + " check", one),
                                   *self.frames(one, second + " next", two), two, two, two]
        self.assertTrue((await self.send(first + " check", anchor=start))["ok"])
        self.assertTrue((await self.send(second + " next", anchor=first))["ok"])
        self.assertEqual((await self.send("stale", anchor=first))["delivery"], "not_attempted")
        self.messages.append(dict(role="assistant", phase="final_answer", text="done"))
        self.assertEqual((await self.send("late", anchor=second))["delivery"], "not_attempted")
        self.messages.append(dict(role="user", text="unrelated"))
        self.assertEqual((await self.send("other", anchor=second))["delivery"], "not_attempted")
        self.assertEqual(self.keys(), ["M-m", "M-m"])

    async def test_claude_and_codex_followups_with_pending_messages(self):
        for agent, prompt in [("claude", "❯ "), ("codex", "» ")]:
            self.configure(agent)
            queued = "Queued messages\n" + self.frame
            self.screen.side_effect = [self.frame, self.frame.replace(prompt, prompt + "one"),
                                       queued, queued.replace(prompt, prompt + "two"),
                                       queued.replace(prompt, prompt + "draft")]
            self.assertTrue((await self.send("one"))["ok"])
            self.assertTrue((await self.send("two"))["ok"])
            self.assertEqual((await self.send("three"))["delivery"], "not_attempted")
            self.assertEqual(self.keys(), ["Enter", "Enter"])
            self.assertEqual(self.paste.await_count, 2)
