"""A plain Codex launch on a shared daemon needs more evidence than a path or a timestamp."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

from aihub import tmux, transcripts
from aihub.node import Node


class ExplicitCodexPin(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.node = Node.__new__(Node)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(transcripts, "codex_home", return_value=self.root))
        self.born = int(time.time())
        self.day = self.root / "sessions" / time.strftime("%Y/%m/%d", time.localtime(self.born))
        self.day.mkdir(parents=True)
        self.name = "codex-1218-154105-aa00bb11"
        self.prompt = "Phase 2\n" + "Review this specific change and run the tests. " * 10 + "Finish."
        self.meta = self.log(self.prompt)
        self.pin = self.meta["path"]
        self.cwd = self.root
        self.pid = "42"
        self.enterContext(patch.object(tmux, "available", return_value=True))
        self.enterContext(patch.object(tmux.sys, "platform", "darwin"))
        self.enterContext(patch.object(tmux, "run", side_effect=self.props))
        self.screen = self.enterContext(patch.object(tmux, "capture", return_value="› Ask Codex to do anything"))
        self.table = {42: (1, "/bin/codex " + self.prompt.replace("\n", r"\012")),
                      25: (1, "codex app-server --managed-daemon --listen unix:///app")}
        self.enterContext(patch.object(tmux, "_process_table", return_value=self.table))
        self.files = self.enterContext(patch.object(tmux, "_open_chats", return_value={}))
        self.writer = self.enterContext(patch.object(tmux, "_server_writer", return_value=25))

    async def props(self, cmd, *args):
        if cmd == "list-panes":
            return f"%7\t{self.name}\t0\t0\t42\t{self.cwd}\tcodex\t0\t0\tcodex\t{self.pin}\t0\t\t{self.born}"
        self.assertEqual(cmd, "display-message")  # no discovery, pin changes or terminal writes
        self.assertEqual(args[2], "%7")
        return f"{self.pid}\t{self.name}\t{self.born}\tcodex\t{self.pin}\n"

    def log(self, prompt):
        thread = str(uuid.uuid4())
        path = self.day / f"rollout-test-{thread}.jsonl"
        rows = [
            ("session_meta", dict(id=thread, source="cli", originator="codex-tui", cwd=str(self.root))),
            ("response_item", dict(type="message", role="user", content=[dict(type="input_text", text=prompt)])),
        ]
        path.write_text("".join(json.dumps(dict(type=k, payload=v)) + "\n" for k, v in rows))
        return transcripts.conversation_from_path(str(path))

    async def test_explicit_pin_only_and_live_owner(self):
        self.log(self.prompt.replace("Phase 2", "Phase 3"))
        self.pin = ""
        self.assertIsNone(await self.node._conversation_pane(self.meta))
        self.writer.assert_not_called()
        self.pin = self.meta["path"]
        pane = await self.node._conversation_pane(self.meta)
        self.assertTrue(pane["pin_only"] and pane["resume_verified"] and pane["conversation_alive"])
        self.assertNotIn("Phase 2", str(pane))
        lock = self.root / "thread-writer-locks" / (self.meta["id"] + ".lock")
        self.writer.assert_called_once_with(42, {25}, self.pin, str(lock))
        self.screen.return_value = "• Working (esc to interrupt)\n› Ask Codex to do anything"
        busy = await self.node._conversation_pane(self.meta)
        self.assertTrue(busy["conversation_alive"])
        self.assertFalse(busy.get("resume_verified"))
        self.writer.return_value = None
        self.assertIsNone(await tmux.codex_server_owner(busy, self.meta))
        self.assertFalse((await self.node._conversation_pane(self.meta))["conversation_alive"])

    async def test_permissions_keep_the_exact_prompt_and_writer_check(self):
        command = self.table[42][1].replace("codex ", "codex --sandbox danger-full-access --ask-for-approval never "
                                            "-m demo[1] -c model_reasoning_effort=high -c service_tier=default ")
        self.table[42] = (1, command)
        self.assertTrue((await self.node._conversation_pane(self.meta))["conversation_alive"])
        for other in (command.replace("Finish.", "Changed."), command.replace("never", "invalid")):
            self.table[42] = (1, other)
            self.assertFalse((await self.node._conversation_pane(self.meta))["conversation_alive"])

    async def test_never_accept_a_preview_match_or_ambiguous_launch(self):
        command = self.table[42][1]
        for other in (command.replace("Finish.", "Changed."), "sh -c " + command, command.replace("Phase 2", "Phase 3")):
            self.table[42] = (1, other)
            self.assertFalse((await self.node._conversation_pane(self.meta))["conversation_alive"])
        self.table[42] = (1, command)
        self.table[43] = self.table[42]
        self.assertFalse((await self.node._conversation_pane(self.meta))["conversation_alive"])
        del self.table[43]
        self.log(self.prompt.replace("Finish.", "Different."))
        self.assertFalse((await self.node._conversation_pane(self.meta))["conversation_alive"])
        self.writer.assert_not_called()

    async def test_changed_pid_directory_window_or_conflicting_native_files(self):
        self.pid = "99"
        self.assertFalse((await self.node._conversation_pane(self.meta))["conversation_alive"])
        self.pid = "42"
        self.cwd = self.day
        self.assertFalse((await self.node._conversation_pane(self.meta))["conversation_alive"])
        self.cwd = self.root
        self.born += 300
        self.assertFalse((await self.node._conversation_pane(self.meta))["conversation_alive"])
        self.born -= 300
        self.files.return_value = {42: {("codex", "unverified.jsonl")}}
        self.assertFalse((await self.node._conversation_pane(self.meta))["conversation_alive"])
        self.writer.assert_not_called()

    async def test_no_short_prompt_or_unmanaged_name(self):
        self.name = "other"
        self.assertFalse((await self.node._conversation_pane(self.meta)).get("resume_verified"))
        self.name = "codex-1218-154105-aa00bb11"
        short = self.log("hello")
        self.pin = short["path"]
        self.table[42] = (1, "codex hello")
        self.assertFalse((await self.node._conversation_pane(short))["conversation_alive"])
        self.writer.assert_not_called()
