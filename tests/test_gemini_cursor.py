"""Synthetic physical terminal snapshots, including wrapped text and dynamic panels."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aihub import followups, side_question, tmux

if __package__:
    from . import test_gemini_steer as steer
else:
    import test_gemini_steer as steer


def snapshot(draft="", *, width=80, panels=(), status="Gemini Example · compact · /extra",
             above=(), focus=None, x=None, flags="1 0 0 0 1", pid="101"):
    rule = "─" * width
    body = ("> " + draft).split("\n")
    rows = [*above, rule, *body, rule, *panels, status, ""]
    y = len(above) + len(body) if focus is None else focus
    x = (2 if not draft else 9) if x is None else x
    return f"%8 {pid} {x} {y} {width} {len(rows)} {flags}\n" + "\n".join(rows) + "\n"


class PhysicalEditor(unittest.IsolatedAsyncioTestCase):
    async def check(self, capture, draft="", **kw):
        with patch.object(tmux, "run", side_effect=["0 2 101 1 off", capture]) as run:
            result = await followups.check_composer("%8", "agy", draft, "idle", **kw)
        args = run.await_args_list[-1].args
        self.assertIn("capture-pane", args)
        self.assertIn("#{cursor_y}", " ".join(args))
        self.assertNotIn("-J", args)
        self.assertNotIn("-S", args)
        self.assertEqual(result, "101")

    async def test_location_ignores_status_layout_and_history_wraps(self):
        for width in (48, 80, 201):
            for size in (0, 1, 4, 20):
                panels = ["progress in another language", "─" * width, "Worker 7   +1"] * size
                history = ["old output", "─" * width, "> old prompt", "─" * width, "", "wrapped"]
                await self.check(snapshot(width=width, above=history, panels=panels))
                await self.check(snapshot("复核\n  程序", width=width, above=history, panels=panels),
                                 "复核程序", require_full=True, finishing=True)

    async def test_focus_and_geometry_are_mandatory_even_on_a_familiar_screen(self):
        for params in (dict(focus=0), dict(focus=2), dict(focus=3), dict(focus=9), dict(x=4),
                       dict(pid="102"), dict(flags="0 0 0 0 1"), dict(flags="1 1 0 0 1"),
                       dict(flags="1 0 1 0 1"), dict(flags="1 0 0 1 1"), dict(flags="1 0 0 0 0")):
            with self.subTest(params=params), self.assertRaises(followups.NotReady):
                await self.check(snapshot(status="? for shortcuts   Gemini 0", **params))
        original = snapshot()
        for changed in (original[:-1], original.replace("─" * 80, "─" * 70),
                        original.replace("> ", "some output"), snapshot("draft", x=2),
                        snapshot("\ncontinued", x=2), snapshot(above=["Queued messages"])):
            with self.assertRaises(followups.NotReady):
                await self.check(changed)

    async def test_interactive_overlays_below_or_above_the_editor_block_enter(self):
        for panel in ("1. Allow", "❯ Allow once", "> new prompt", "Enter to confirm", "Question 1/1: Ready?",
                      "Type to search workspace files...", "2. Always allow", "Enter to submit", "Choose a session",
                      "↑↓ Navigate · enter Select", "Esc to dismiss", "Requires your approval"):
            with self.subTest(panel=panel), self.assertRaises(followups.NotReady):
                await self.check(snapshot("verify", panels=[panel] + ["Working"] * 20), "verify")
        with self.assertRaises(followups.NotReady):
            await self.check(snapshot(above=["/btw Example", "Press Enter/Esc to dismiss"], panels=["Work"] * 20))
        await self.check(snapshot("Enter to confirm"), "Enter to confirm")

    async def test_hidden_cursor_keeps_native_card_readable_but_not_editable(self):
        header = ["/btw Example", "Answer", "Press Enter/Esc to dismiss"]
        screen = snapshot(above=header, flags="0 0 0 0 1")
        with patch.object(tmux, "run", side_effect=["%8 101 2 0 0 0", screen]):
            current = await side_question._frame(dict(pane="%8", agent="agy"))
        self.assertEqual(current.card.question, "Example")
        self.assertIsNone(tmux.agy_frame(current.screen, current.position))
        with self.assertRaises(followups.NotReady):
            current.check()

    async def test_folded_draft_still_requires_the_exact_number_of_lines(self):
        for count in (3, 4):
            frame = snapshot(f"[Pasted text #1 +{count} lines]", panels=["Working", "─" * 80])
            with patch.object(tmux, "run", side_effect=["0 2 101 1 off agy", frame]):
                check = followups.check_composer("%8", "agy", "a\nb\nc", "busy", native_busy=True)
                if count == 3:
                    self.assertEqual(await check, "101")
                else:
                    with self.assertRaises(followups.NotReady):
                        await check

    async def test_side_question_rechecks_editor_instead_of_timer(self):
        node = SimpleNamespace(_private_cwd=lambda _: False)
        pane = dict(pane="%8", agent="agy", native_busy=True)
        cmd = "/btw Example"
        async def live(*_):
            return await side_question._frame(pane)

        for last, ok in [(snapshot(cmd, panels=["Changed again"]), True),
                         (snapshot(cmd, panels=["1. Approve"]), False), (snapshot(cmd + " edited"), False)]:
            frames = iter([snapshot(), snapshot(cmd, panels=["Working"]), last])
            keys = []

            async def run(command, *args):
                if command == "send-keys":
                    keys.append(args[-1])
                    return ""
                return next(frames) if "capture-pane" in args else "%8 101 2 0 0 0"

            with patch.object(side_question, "_live", side_effect=live), patch.object(tmux, "type_text"), \
                    patch.object(tmux, "run", side_effect=run), patch.object(asyncio, "sleep", new=AsyncMock()):
                result = await side_question.write(node, "tmux:%8", "binding", question="Example")
            self.assertEqual(result["ok"], ok)
            self.assertEqual(keys, ["Enter"] if ok else [])


class MovingEditor(unittest.IsolatedAsyncioTestCase):
    configure = steer.GeminiSteer.configure
    keys = steer.GeminiSteer.keys
    send = steer.GeminiSteer.send

    def setUp(self):
        capture = tmux.capture
        steer.GeminiSteer.setUp(self)
        self.screen.side_effect = capture

    def props(self, command, *args):
        if "capture-pane" in args:
            return next(self.snapshots)
        return steer.GeminiSteer.props(self, command, *args)

    async def test_steer_and_queue_across_panel_height_changes(self):
        for mode, key in (("steer", "M-m"), ("queue", "Enter")):
            self.run.reset_mock()
            self.paste.reset_mock()
            self.snapshots = iter([snapshot(panels=["Workers", "Preparing"]),
                                   snapshot(steer.TEXT, width=93, above=["new row"], panels=["1 active"]),
                                   snapshot(panels=["Finishing", "─" * 80]), snapshot()])
            self.assertEqual((await self.send(mode))["delivery"], "accepted")
            self.paste.assert_awaited_once()
            self.assertEqual(self.keys(), [key])

    async def test_changing_focus_during_paste_never_submits(self):
        self.snapshots = iter([snapshot(), snapshot(steer.TEXT, focus=3)])
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.paste.assert_awaited_once()
        self.assertFalse(self.keys())

    async def test_lost_submit_repairs_the_visible_draft_once_without_repasting(self):
        for mode, key in (("steer", "M-m"), ("queue", "Enter")):
            with self.subTest(mode=mode):
                self.run.reset_mock()
                self.paste.reset_mock()
                draft = snapshot(steer.TEXT)
                self.snapshots = iter([snapshot()] + [draft] * 9)

                def accept_second_key():
                    if len(self.keys()) == 2:
                        self.messages.append(dict(role="user", text=steer.TEXT))

                self.on_key = accept_second_key
                self.assertEqual((await self.send(mode))["delivery"], "recorded")
                self.assertEqual(self.keys(), [key, key])
                self.paste.assert_awaited_once()

    async def test_no_third_press_when_the_draft_is_still_visible(self):
        self.snapshots = iter([snapshot()] + [snapshot(steer.TEXT)] * 15)
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.assertEqual(self.keys(), ["M-m", "M-m"])
        self.paste.assert_awaited_once()

    async def test_interrupted_evidence_never_authorizes_repair(self):
        draft = snapshot(steer.TEXT)
        for change in (snapshot(), snapshot(steer.TEXT+" changed"), snapshot(steer.TEXT, x=5),
                       snapshot(steer.TEXT, panels=["1. Allow"]), snapshot(steer.TEXT, above=["Queued messages"]),
                       snapshot(steer.TEXT, above=["  ⎿  Sending to agent..."]),
                       snapshot(steer.TEXT, status="Gemini Example · ⎿ Sending to agent…"),
                       snapshot(steer.TEXT, flags="0 0 0 0 1"), snapshot(steer.TEXT, pid="202"),
                       snapshot("[Pasted text #1 +1 lines]")):
            with self.subTest(change=change):
                self.run.reset_mock()
                self.paste.reset_mock()
                self.snapshots = iter([snapshot(), draft, draft, change] + [draft] * 4)
                self.assertEqual((await self.send())["delivery"], "unknown")
                self.assertEqual(self.keys(), ["M-m"])
                self.paste.assert_awaited_once()

    async def test_final_recheck_refuses_changed_text_queue_and_settings(self):
        draft = snapshot(steer.TEXT)
        for final in (snapshot("new text"), snapshot(steer.TEXT, panels=["Enter to confirm"]),
                      snapshot(steer.TEXT, above=["1 queued message"]), snapshot(steer.TEXT, pid="202")):
            self.run.reset_mock()
            self.snapshots = iter([snapshot()] + [draft] * 8 + [final])
            self.assertEqual((await self.send())["delivery"], "unknown")
            self.assertEqual(self.keys(), ["M-m"])
        self.run.reset_mock()
        self.snapshots = iter([snapshot()] + [draft] * 7)
        with patch.object(followups, "submit_key", side_effect=["M-m", "M-m", "Enter"]):
            self.assertEqual((await self.send())["delivery"], "unknown")
        self.assertEqual(self.keys(), ["M-m"])

    async def test_late_receipt_prevents_another_key(self):
        def frames():
            yield snapshot()
            for _ in range(7):
                yield snapshot(steer.TEXT)
            self.messages.append(dict(role="user", text=steer.TEXT))
            yield snapshot(steer.TEXT)
        self.snapshots = frames()
        self.assertEqual((await self.send())["delivery"], "recorded")
        self.assertEqual(self.keys(), ["M-m"])

    async def test_multiline_cursor_movement_and_expired_repair_are_not_authority(self):
        text = "Review the screenshot\n\nOpen the attached image.\n  sample.png"
        draft = snapshot(text)
        moved = snapshot(text, focus=3)
        self.snapshots = iter([snapshot(), draft, draft, moved] + [draft] * 4)
        result = await self.node.rpc_followup(self.pane["id"], self.chat, text, "steer")
        self.assertEqual(result["delivery"], "unknown")
        self.assertEqual(self.keys(), ["M-m"])
        self.run.reset_mock()
        self.snapshots = iter([snapshot()] + [snapshot(steer.TEXT)] * 9)
        with patch.object(followups, "GEMINI_DRAFT_WINDOW", 0):
            self.assertEqual((await self.send())["delivery"], "unknown")
        self.assertEqual(self.keys(), ["M-m"])

    async def test_finish_during_paste_with_a_new_user_never_submits(self):
        def finish(*_):
            self.pane.update(native_busy=False, conversation_state="idle")
            self.messages.append(dict(role="user", text="different request"))
        self.paste.side_effect = finish
        self.snapshots = iter([snapshot()])
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.assertEqual(self.keys(), [])

    async def test_queue_side_transfer_and_folded_text_do_not_get_repair_keys(self):
        for queued, side, draft in ((True, False, steer.TEXT), (False, True, steer.TEXT),
                                    (False, False, "[Pasted text #1 +1 lines]")):
            self.run.reset_mock()
            above = ["1 queued message"] if queued else []
            self.snapshots = iter([snapshot(above=above)] + [snapshot(draft, above=above)] * 7)
            ref = self.pane["id"]
            result = await self.node.rpc_followup(ref, self.chat, steer.TEXT, "steer",
                                                 side_scope=[ref, "task", "member"] if side else None)
            self.assertEqual(result["delivery"], "unknown")
            self.assertEqual(self.keys(), ["M-m"])

    async def test_gemini_finishing_during_paste_or_after_lost_alt_m_accepts_enter(self):
        draft = snapshot(steer.TEXT)
        for during in (True, False):
            self.run.reset_mock()
            self.paste.reset_mock()
            self.pane.update(native_busy=True, conversation_state="busy")
            self.snapshots = iter([snapshot()] + [draft] * (2 if during else 9))

            def finish(*_):
                self.pane.update(native_busy=False, conversation_state="starting")

            def key():
                if self.keys()[-1] == "M-m":
                    finish()
                else:
                    self.messages.append(dict(role="user", text=steer.TEXT))

            self.paste.side_effect = finish if during else None
            self.on_key = key
            self.assertEqual((await self.send())["delivery"], "recorded")
            self.assertEqual(self.keys(), ["Enter"] if during else ["M-m", "Enter"])
            self.paste.assert_awaited_once()
