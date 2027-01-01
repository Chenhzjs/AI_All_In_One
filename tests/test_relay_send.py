"""Automatic delivery uses synthetic pane metadata, log excerpts and screen frames only."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from aihub import followups, node, tmux, transcripts
from aihub.local_mac import MacNode

SID = "tmux:%8"
UID = "01234567-89ab-cdef-0123-456789abcdef"
BODY = "[AIHub reply r-123456] @test\n这里是核对结果"
HISTORY = "The previous message for this specific conversation."
FRAME = HISTORY + "\n─────\n» Ask Codex to do anything\n─────\n? for shortcuts"
ECHO = FRAME.replace("Ask Codex to do anything", BODY)


class RelaySend(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for module, name in ((transcripts, "codex_home"), (transcripts, "claude_home"),
                             (followups.antigravity, "home")):
            self.enterContext(patch.object(module, name, return_value=self.home))
        self.client = MacNode.__new__(MacNode)
        self.client._conversation_open = asyncio.Lock()
        self.panes = self.enterContext(patch.object(tmux, "list_panes"))
        self.log = Mock()
        self.log.page.return_value = {"messages": [dict(role="assistant", text=HISTORY)]}
        self.enterContext(patch.object(tmux, "transcript_for", return_value=self.log))
        self.resolve = self.enterContext(patch.object(transcripts, "resolve_conversation"))
        self.run = self.enterContext(patch.object(tmux, "run", side_effect=self.props))
        self.screen = self.enterContext(patch.object(tmux, "capture", side_effect=[FRAME, ECHO]))
        self.paste = self.enterContext(patch.object(tmux, "paste"))
        self.configure("codex")

    def configure(self, agent):
        self.chat = f"{agent}:{UID}"
        self.meta = dict(agent=agent, conversation=self.chat, path="/fixture/chat.jsonl", cwd=".")
        self.resolve.return_value = self.meta
        self.pane = dict(id=SID, agent=agent, pane="%8", conversation_state="idle", conversation_alive=True,
                         transcript=self.meta["path"], conversation=self.chat)
        self.panes.return_value = [self.pane]

    async def props(self, *args):
        if args[0] == "send-keys":
            messages = self.log.page.return_value["messages"]
            event = dict(role="user", text=self.paste.await_args.args[1])
            self.log.page.return_value = transcripts.page(messages + [event])
            return ""
        return "0 2 100 1 off" if "pane_pid" in args[-1] else "0 2"

    async def send(self, text=BODY):
        return await self.client.rpc_relay_send(SID, self.chat, text)

    def keys(self):
        return [c.args for c in self.run.await_args_list if c.args[0] == "send-keys"]

    async def test_mac_verifies_each_agent_and_submits_once(self):
        for agent, prompt, echo in (("codex", "» Ask Codex to do anything", "» " + BODY),
                                    ("claude", "❯", "❯ [Pasted text #1 +18 lines]"),
                                    ("agy", "│ > Ask anything… │", "│ > [Pasted Content 908 chars] │")):
            with self.subTest(agent=agent):
                self.configure(agent)
                frame = FRAME.replace("» Ask Codex to do anything", prompt)
                self.screen.side_effect = [frame] * (2 if agent == "claude" else 1) + [frame.replace(prompt, echo)]
                self.run.reset_mock()
                self.paste.reset_mock()
                self.panes.reset_mock()
                self.assertEqual((await self.send())["delivery"], "delivered")
                self.assertEqual(self.panes.await_count, 2)
                self.paste.assert_awaited_once_with("%8", BODY)
                self.assertEqual(self.keys(), [("send-keys", "-t", "%8", "Enter")])

    async def test_drafts_busy_and_prompts_rejected_before_paste(self):
        for frame in (FRAME.replace("Ask Codex to do anything", "unfinished"),
                      FRAME.replace("Ask Codex to do anything", "\n  second draft line"),
                      FRAME + "\nQueued follow-up inputs", FRAME + "\nPress Enter to confirm",
                      FRAME + "\n› 1. Yes", "Working (esc to interrupt)\n" + FRAME, "shell $"):
            self.screen.side_effect = [frame]
            self.assertEqual((await self.send())["delivery"], "not_attempted")
        for props in ("1 2 100 1 off", "0 29 100 1 off", "0 2 100 0 off", "0 2 100 1 on"):
            self.run.side_effect = [props]
            self.screen.side_effect = [FRAME]
            self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()
        self.assertEqual(self.keys(), [])

    async def test_unsafe_targets_and_inputs_never_paste(self):
        for text in ("", "/new", " !ls", "hello\x1b[A", "line\rbreak"):
            self.assertEqual((await self.send(text))["delivery"], "not_attempted")
        for panes in ([], [dict(self.pane, pane="%9")], [dict(self.pane, pane="%9", id="tmux:%9")],
                      [self.pane, dict(self.pane, pane="%9", id="tmux:%9")],
                      [dict(self.pane, conversation="codex:other")], [dict(self.pane, transcript="/wrong")],
                      [dict(self.pane, conversation_state="attention")], [dict(self.pane, conversation_state="busy")],
                      [dict(self.pane, native_busy=True)], [dict(self.pane, pin_only=True)]):
            self.panes.return_value = panes
            self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()

    async def test_cli_can_wrap_between_characters(self):
        self.screen.side_effect = [FRAME, ECHO.replace("核对结果", "核对\n  结果")]
        self.assertEqual((await self.send())["delivery"], "delivered")

    async def test_no_enter_if_prompt_or_draft_changes_while_pasting(self):
        for after in ("Press Enter to confirm", ECHO + "\n❯ 1. Yes", ECHO + "\nesc to interrupt",
                      ECHO.replace("核对结果", "其他人的草稿"),
                      ECHO.replace(BODY, "[Pasted text #1]user draft"),
                      "shell $", FRAME):
            self.screen.side_effect = [FRAME] + [after] * 7
            self.assertEqual((await self.send())["delivery"], "unknown")
        self.assertEqual(self.keys(), [])

    async def test_uncertain_delivery_does_not_retry(self):
        self.panes.side_effect = [[self.pane], []]
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.paste.assert_awaited_once()
        self.assertEqual(self.keys(), [])
        self.panes.side_effect = None
        self.run.side_effect = ["0 2 100 1 off", "0 2 101 1 off"]
        self.screen.side_effect = [FRAME, ECHO]
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.assertEqual(self.keys(), [])

    async def test_no_restart_and_no_enter_on_changed_keymap(self):
        self.assertIs(MacNode.rpc_relay_send, node.Node.rpc_relay_send)

        def change(*args):
            (self.home / "config.toml").write_text("[tui]\nvim_mode = true\n")
        self.paste.side_effect = change
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_awaited_once()
        self.assertEqual(self.keys(), [])

    async def test_static_pin_requires_visible_history(self):
        self.pane.update(pin_only=True, resume_thread=self.chat, cwd=".")
        self.screen.side_effect = [FRAME.replace(HISTORY, "Unrelated conversation")]
        self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()
        self.screen.side_effect = [FRAME, FRAME, ECHO]
        self.assertEqual((await self.send())["delivery"], "delivered")

    def registered_claude(self):
        self.configure("claude")
        self.enterContext(patch.object(tmux.sys, "platform", "darwin"))
        target = "agent:@3.%8"
        started = "Mon Jan  5 10:30:00 2026"
        self.entry = dict(pid=103, pidDomain="darwin", kind="interactive", entrypoint="cli",
                          procStart=started, tmux=target, cwd=".", sessionId=UID)
        self.registration = self.home / "sessions" / "103.json"
        self.registration.parent.mkdir()
        self.registration.write_text(json.dumps(self.entry))
        rows = "".join(f"{pid} {parent} {started}\n" for pid, parent in ((100, 1), (102, 100), (103, 102), (104, 100)))
        self.ps = self.enterContext(patch.object(tmux.subprocess, "run", return_value=Mock(stdout=rows)))

        async def props(*args):
            if "window_id" in args[-1]:
                return f"100\t{target}\n"
            return await self.props(*args)
        self.run.side_effect = props
        return FRAME.replace("» Ask Codex to do anything", "❯")

    async def test_registered_claude_long_answer_without_visible_tail(self):
        frame = self.registered_claude()
        self.log.page.return_value["messages"][-1]["text"] = HISTORY + "later section " * 60
        self.screen.side_effect = [frame, frame, frame, frame.replace("❯", "❯ " + BODY)]
        with self.assertRaisesRegex(ValueError, "recent chat history"):
            await tmux.check_restart(dict(self.pane, pin_only=True))
        self.assertEqual((await self.send())["delivery"], "delivered")
        self.paste.assert_awaited_once_with("%8", BODY)
        self.assertEqual(self.keys(), [("send-keys", "-t", "%8", "Enter")])
        self.assertEqual(self.ps.call_count, 2)
        self.assertEqual(self.ps.call_args.kwargs["env"]["TZ"], "UTC")

    async def test_registered_claude_mismatch_blocks_even_with_visible_history(self):
        frame = self.registered_claude()
        for change in (dict(sessionId="other"), dict(pid=104), dict(pidDomain="other"),
                       dict(procStart="previous"), dict(tmux="agent:@4.%8"), dict(kind="background"),
                       dict(entrypoint="other"), dict(cwd=str(self.home))):
            with self.subTest(change=change):
                self.registration.write_text(json.dumps({**self.entry, **change}))
                self.screen.side_effect = [frame, frame]
                self.assertIn("live session", (await self.send())["error"])
        self.registration.write_text(json.dumps(self.entry))
        self.registration.with_name("104.json").write_text(json.dumps(dict(self.entry, pid=104)))
        self.assertIn("live session", (await self.send())["error"])
        self.paste.assert_not_awaited()
        self.assertEqual(self.keys(), [])

    async def test_registered_claude_does_not_bypass_drafts_or_approvals(self):
        frame = self.registered_claude()
        for bad in (frame.replace("❯", "❯ draft"), frame.replace("❯", "❯\n  more"),
                    frame + "\nPress Enter to confirm", frame + "\nQueued follow-up inputs"):
            self.screen.side_effect = [bad, bad]
            self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()

    async def test_claude_registration_lost_during_paste_prevents_enter(self):
        frame = self.registered_claude()
        self.screen.side_effect = [frame, frame, frame.replace("❯", "❯ " + BODY)]
        self.paste.side_effect = lambda *_: self.registration.unlink()
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.paste.assert_awaited_once()
        self.assertEqual(self.keys(), [])

    async def test_unregistered_claude_still_requires_visible_history(self):
        self.configure("claude")
        frame = FRAME.replace("» Ask Codex to do anything", "❯").replace(HISTORY, "Other chat")
        self.screen.side_effect = [frame]
        self.assertIn("recent chat history", (await self.send())["error"])
        self.paste.assert_not_awaited()


class ApprovalKeys(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = MacNode.__new__(MacNode)
        self.client._conversation_open = asyncio.Lock()
        self.client._answered = {}
        self.chat = "codex:" + UID
        self.hash = "a0b1c2d3e4f5"
        self.pane = dict(id=SID, agent="codex", pane="%8", conversation_state="attention",
                         conversation_alive=True, transcript="/fixture/chat.jsonl", conversation=self.chat)
        self.page = dict(session=self.pane, screen_hash=self.hash, state="attention",
                         screen="Would you like to run this command?\n❯ 1. Yes\n  2. No")
        self.panes = self.enterContext(patch.object(tmux, "list_panes", return_value=[self.pane]))
        self.resolve = self.enterContext(patch.object(transcripts, "resolve_conversation",
            return_value=dict(agent="codex", conversation=self.chat, path=self.pane["transcript"])))
        self.run = self.enterContext(patch.object(tmux, "run", return_value="0 off"))
        self.read = self.enterContext(patch.object(tmux, "read", return_value=self.page))
        self.press = self.enterContext(patch.object(tmux, "keys"))

    async def choose(self, *keys):
        return await self.client.rpc_keys(SID, list(keys), screen_hash=self.hash, conversation=self.chat)

    async def test_codex_tool_permission_sends_one_number_without_enter(self):
        menu = ('Field 1/1\nAllow the probe MCP server to run tool "check_doc"?\n\n'
                '  message: inspect synthetic input\n\n'
                '  › 1. Allow                   Run the tool and continue\n'
                '    2. Allow for this session  Run the tool and remember this choice for this session\n'
                '    3. Always allow            Run the tool and remember this choice for future tool calls\n'
                '    4. Cancel                  Cancel this tool call\n'
                '  enter to submit | esc to cancel')
        for key in "1234":
            with self.subTest(key=key):
                self.hash = key * 12
                screen = menu.replace("› 1.", "  1.").replace(f"    {key}.", f"  › {key}.")
                self.assertEqual(tmux.screen_state(screen), "attention")
                self.assertEqual(tmux.conversation_terminal_state("codex", screen), "attention")
                self.page.update(screen=screen, screen_hash=self.hash)
                self.press.reset_mock()
                self.assertTrue((await self.choose(key))["ok"])
                with self.assertRaises(ValueError):
                    await self.choose(key)
                self.press.assert_awaited_once_with("%8", [key])

    async def test_codex_current_menu_excludes_choices_in_scrollback(self):
        self.page.update(screen='    3. Always allow\n    4. Cancel\n\n  Field 1/1\n'
                         '  Allow the probe MCP server to run tool "check_doc"?\n\n'
                         '  › 1. Allow   Run the tool and continue\n    2. Cancel  Cancel this tool call\n'
                         '  enter to submit | esc to cancel')
        for key in ("3", "4", "5"):
            with self.assertRaisesRegex(ValueError, "not visible"):
                await self.choose(key)
        self.press.assert_not_awaited()
        await self.choose("2")
        self.press.assert_awaited_once_with("%8", ["2"])

    async def test_unchanged_terminal_keyboard(self):
        self.assertTrue((await self.client.rpc_keys(SID, ["C-c", "Escape"]))["ok"])
        self.press.assert_awaited_once_with("%8", ["C-c", "Escape"])
        self.panes.assert_not_awaited()
        self.read.assert_not_awaited()

    async def test_validation_never_sends_invalid_keys(self):
        for keys in ([], ["1", "Enter"], ["C-c"], ["Right"], ["3"], ["y"], ["n"]):
            with self.assertRaises(ValueError):
                await self.choose(*keys)
        for invalid in ("", "abc", "z" * 12, 123456789000):
            self.hash = invalid
            with self.assertRaises(ValueError):
                await self.choose("Enter")
        self.press.assert_not_awaited()

    async def test_changed_screen_state_or_binding_never_sends(self):
        for page in (dict(self.page, state="idle"), dict(self.page, state="busy"),
                     dict(self.page, session=dict(self.pane, transcript="/fixture/other.jsonl")),
                     dict(self.page, screen_hash="0" * 12)):
            self.read.return_value = page
            with self.assertRaises(ValueError):
                await self.choose("1")
        self.read.return_value = self.page
        self.panes.return_value = []
        with self.assertRaises(ValueError):
            await self.choose("Escape")
        self.press.assert_not_awaited()

    async def test_only_one_response_to_same_screen(self):
        outcomes = await asyncio.gather(self.choose("1"), self.choose("2"), return_exceptions=True)
        self.assertEqual(outcomes[0], {"ok": True})
        self.assertIsInstance(outcomes[1], ValueError)
        self.press.assert_awaited_once_with("%8", ["1"])
        self.read.assert_awaited_once_with("%8", limit=1)
        self.page.update(screen="Would you like to run the command? [y/N]", screen_hash="abc000abc000")
        self.hash = self.page["screen_hash"]
        self.assertTrue((await self.choose("n"))["ok"])

    async def test_uncertain_key_is_not_resent(self):
        self.press.side_effect = RuntimeError("connection lost")
        with self.assertRaises(RuntimeError):
            await self.choose("Enter")
        with self.assertRaises(ValueError):
            await self.choose("Enter")
        self.press.assert_awaited_once()

    async def test_codex_requires_live_owner_on_pinned_pane(self):
        self.pane["pin_only"] = True
        with patch.object(tmux, "codex_server_owner", side_effect=[None, (1, 2)]):
            with self.assertRaises(ValueError):
                await self.choose("Down")
            self.assertTrue((await self.choose("Down"))["ok"])
        self.press.assert_awaited_once_with("%8", ["Down"])
