"""macOS Codex TUI with a shared app-server. Never send to a real terminal."""
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from aihub import followups, tmux, transcripts


THREAD = "01a00000-0000-7000-8000-000000000010"
CHAT = "codex:" + THREAD
NAME = "codex-resume-" + THREAD
USER = "Please check the integration tests on this specific turn"
BUSY = "› " + USER + "\n• Working (esc to interrupt)\n› Ask Codex to do anything\n─────"
PASTED = BUSY.replace("Ask Codex to do anything", "注意目录")
SERVER = "codex app-server --listen unix:///test --managed-daemon"


class SharedWriter(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(transcripts, "codex_home", return_value=home))
        self.enterContext(patch.object(tmux.sys, "platform", "darwin"))
        folder = home / "sessions/2026/12/17"
        folder.mkdir(parents=True)
        self.path = folder / f"rollout-date-{THREAD}.jsonl"
        self.record("session_meta", id=THREAD, source="vscode", originator="codex-tui", cwd=str(home))
        self.record("event_msg", type="task_started", turn_id="one")
        self.record("response_item", type="message", role="user", content=[dict(type="input_text", text=USER)])
        self.pane = dict(id="tmux:%2", pane="%2", agent="codex", conversation_alive=True, pin_only=True,
                         name=NAME + ":0.0", conversation_state="busy", resume_thread=CHAT,
                         cwd=str(home), transcript=str(self.path))
        self.node = SimpleNamespace(_conversation_pane=AsyncMock(return_value=self.pane))
        self.table = {20: (1, SERVER), 21: (1, SERVER), 10: (2, "codex resume " + THREAD)}
        self.enterContext(patch.object(tmux, "_process_table", return_value=self.table))
        self.run = self.enterContext(patch.object(tmux, "run", side_effect=self.props))
        self.screen = self.enterContext(patch.object(tmux, "capture", side_effect=[BUSY, PASTED]))
        self.paste = self.enterContext(patch.object(tmux, "paste"))
        self.files = (f"p10\nccodex\nf38\nau\ntunix\nd0x123\nn->0x456\n"
                      f"p20\nccodex\nf29\nau\ntunix\nd0x456\nn/socket\n"
                      f"f30\nau\ntREG\nn{self.path}\n"
                      f"f31\nau\ntREG\nn{home}/thread-writer-locks/{THREAD}.lock\n"
                      f"f32\nau\ntREG\nn{folder}/rollout-unrelated.jsonl\n")
        self.lsof = self.enterContext(patch.object(tmux.subprocess, "run"))
        self.lsof.return_value.stdout = self.files

    def record(self, kind, **payload):
        with self.path.open("a") as stream:
            stream.write(json.dumps(dict(type=kind, payload=payload)) + "\n")

    async def props(self, *args):
        if "pane_pid" in args[-1]:
            return "10\t" + NAME
        return "0 2 codex"

    async def send(self, mode="steer"):
        return await followups.deliver(self.node, self.pane["id"], CHAT, "注意目录", mode)

    def sent(self):
        return [c.args for c in self.run.await_args_list if c.args[0] == "send-keys"]

    async def test_resumed_tui_connected_to_shared_writer(self):
        self.assertTrue((await self.send())["ok"])
        self.assertEqual(self.sent(), [("send-keys", "-t", "%2", "Enter")])
        self.assertEqual(self.lsof.call_count, 2)

    async def test_current_assistant_text_can_witness_scrolled_user_message(self):
        progress = "Checking the current task's test results with its original context"
        self.record("response_item", type="message", role="assistant",
                    content=[dict(type="output_text", text=progress)])
        self.screen.side_effect = [frame.replace(USER, progress) for frame in (BUSY, PASTED)]
        self.assertTrue((await self.send("queue"))["ok"])
        self.assertEqual(self.sent(), [("send-keys", "-t", "%2", "Tab")])

    async def test_reject_missing_connection_lock_or_writer(self):
        for before, after in [("n->0x456", "n->0xabc"), ("tREG", "tDIR"), ("au", "ar"),
                              (THREAD + ".lock", "another.lock"), (str(self.path), "/other.jsonl"),
                              ("f31", "p21\nccodex\nf31")]:
            self.lsof.return_value.stdout = self.files.replace(before, after)
            self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()

    async def test_pin_without_launch_identity_is_not_a_target(self):
        self.pane.pop("resume_thread")
        self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()

    async def test_prior_turn_or_context_alone_is_not_a_witness(self):
        self.record("event_msg", type="task_complete", turn_id="one")
        self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.record("event_msg", type="task_started", turn_id="two")
        self.record("response_item", type="message", role="user", content=[
            dict(type="input_text", text="different\n[AIHub task status] " + USER)])
        self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()

    async def test_changed_turn_after_paste_never_presses_enter(self):
        async def switch(*args):
            self.record("event_msg", type="turn_aborted", turn_id="one")
            self.record("event_msg", type="task_started", turn_id="two")
            self.record("response_item", type="message", role="user", content=[dict(type="input_text", text=USER)])
        self.paste.side_effect = switch
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.paste.assert_awaited_once()
        self.assertFalse(self.sent())

    async def test_changed_socket_after_paste_never_presses_tab(self):
        async def detach(*args):
            self.lsof.return_value.stdout = self.files.replace("n->0x456", "n->0x000")
        self.paste.side_effect = detach
        self.assertEqual((await self.send("queue"))["delivery"], "unknown")
        self.assertFalse(self.sent())
