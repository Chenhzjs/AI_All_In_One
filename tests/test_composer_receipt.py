"""Synthetic tmux input fields only, with no live sessions or subprocesses."""
import unittest
from unittest.mock import patch

from aihub import followups, tmux


RULE = "─" * 95
ROWS = ["[AIHub question q-123]"] + [f"第{i}段，check the function 页面" for i in range(20)]
TEXT = "\n".join(ROWS)
WRAPPED = "\n   ".join(s.replace("function", "funct\n   ion") for s in ROWS)


def frame(marker, draft, status="? for shortcuts"):
    return f"› previous task\n{RULE}\n  {marker} {draft}\n{RULE}\n{status}"


class ComposerReceipt(unittest.IsolatedAsyncioTestCase):
    async def check(self, screen, agent, text, *, full=True, props="0 15 291 1 off"):
        with patch.object(tmux, "run", return_value=props), patch.object(tmux, "capture", return_value=screen):
            return await followups.check_composer("%2", agent, text, "idle", require_full=full)

    async def test_long_visible_wrapped_fields_do_not_make_empty_composer_checks_more_permissive(self):
        for agent, marker in (("codex", "›"), ("codex", "»"), ("claude", "❯"), ("agy", ">")):
            with self.subTest(marker=marker):
                screen = frame(marker, WRAPPED, "Gemini 0 Sample" if agent == "agy" else "? for shortcuts")
                self.assertEqual(tmux.conversation_terminal_state(agent, screen), "starting")
                self.assertEqual(followups.composer_state(screen, agent, TEXT), "full")
                self.assertEqual(await self.check(screen, agent, TEXT), "291")
                with self.assertRaises(followups.NotReady):
                    await self.check(screen, agent, "", full=False, props="0 2 291 1 off")
                for changed in (screen.replace("第9段", "第8段"), screen.replace("check the", "checkthe"),
                                screen.replace("check the", "check  the"), screen.replace(ROWS[0], "")):
                    self.assertEqual(followups.composer_state(changed, agent, TEXT), "unknown")

    async def test_long_codex_without_rules_requires_a_visible_native_footer(self):
        body = f"  » earlier message\n\n  › {WRAPPED}"
        footer = "\n\nGPT-0.1-Example ultra fast · ~/fixture\n← for agents · ? for shortcuts"
        self.assertEqual(await self.check(body + footer, "codex", TEXT), "291")
        for screen in (body, body + "\n$ ", body + footer + "\n$ ", body + footer + "\n› different message",
                       body + footer + "\nPress Enter to confirm", "Working (esc to interrupt)\n" + body + footer):
            with self.subTest(ending=screen[-30:]):
                with self.assertRaises(followups.NotReady):
                    await self.check(screen, "codex", TEXT)

    async def test_collapsed_pastes_only_support_initial_submission(self):
        for agent, marker, placeholder in (("claude", "❯", "[Pasted text #1 +24 lines]"),
                                           ("codex", "»", "[Pasted Content 2,103 chars]"),
                                           ("agy", ">", "[Pasted Content 908 chars]")):
            with self.subTest(agent=agent):
                screen = frame(marker, placeholder)
                self.assertEqual(followups.composer_state(screen, agent, TEXT), "folded")
                self.assertEqual(await self.check(screen, agent, TEXT, full=False), "291")
                with self.assertRaises(followups.NotReady):
                    await self.check(screen, agent, TEXT)
                for extra in (" user draft", "\n   remainder", "\nPress Enter to confirm"):
                    with self.assertRaises(followups.NotReady):
                        await self.check(frame(marker, placeholder + extra), agent, TEXT, full=False)

    async def test_empty_or_ambiguous_fields_do_not_authorize_another_key(self):
        screen = frame("»", "Ask Codex to do anything")
        self.assertEqual(followups.composer_state(screen, "codex", "review"), "empty")
        self.assertEqual(followups.composer_state(screen, "codex", "review", cursor=28), "unknown")
        for draft in ("", "│", "Ask Codex to do anything", "Review", "[Pasted text user draft]",
                      "review\n continued", "re view", "review\n  › 1. Allow"):
            with self.subTest(draft=draft):
                with self.assertRaises(followups.NotReady):
                    await self.check(frame("»", draft), "codex", "review")
        for props in ("1 15 291 1 off", "0 15 291 0 off", "0 15 291 1 on"):
            with self.assertRaises(followups.NotReady):
                await self.check(frame("»", "review"), "codex", "review", props=props)
        for tail in ("$ ", "Select an option", "Enter to submit | esc to cancel"):
            stale = frame("»", "review") + "\n" + tail
            self.assertEqual(followups.composer_state(stale, "codex", "review"), "unknown")
            with self.assertRaises(followups.NotReady):
                await self.check(stale, "codex", "review")

    async def test_only_a_verified_empty_postpaste_screen_can_wait_for_rendering(self):
        for agent, marker, empty in (("codex", "›", "Ask Codex to do anything"), ("claude", "❯", ""),
                                     ("agy", ">", "")):
            screen = frame(marker, empty)
            props = "0 2 291 1 off"
            with self.subTest(agent=agent):
                with self.assertRaises(followups.WaitingForPaste):
                    await self.check(screen, agent, TEXT, full=False, props=props)
                self.assertEqual(await self.check(screen, agent, "", full=False, props=props), "291")
                for frame_text, settings in ((screen, "1 2 291 1 off"), (screen, "0 2 291 0 off"),
                                             (screen, "0 2 291 1 on"), (screen, "0 30 291 1 off"),
                                             (screen + "\nPress Enter to confirm", props),
                                             (frame(marker, "partial paste"), props)):
                    with self.assertRaises(followups.NotReady) as refused:
                        await self.check(frame_text, agent, TEXT, full=False, props=settings)
                    self.assertNotIsInstance(refused.exception, followups.WaitingForPaste)

    def test_latest_rendered_composer_takes_priority_over_old_messages(self):
        old = frame("»", WRAPPED)
        for draft, state in (("Ask Codex to do anything", "empty"), ("unfinished", "unknown")):
            self.assertEqual(followups.composer_state(old + "\n" + frame("»", draft), "codex", TEXT), state)
