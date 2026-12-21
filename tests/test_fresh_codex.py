"""Fresh task panes whose first response finishes between two lsof snapshots."""
from datetime import datetime
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

from aihub import tmux, transcripts
from aihub.node import Node


class FreshLaunch(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.born = int(time.time())
        self.day = self.home / "sessions" / datetime.fromtimestamp(self.born).strftime("%Y/%m/%d")
        self.day.mkdir(parents=True)
        self.name = "t-0003-codex-0123456789abcdef"
        self.marker = f"[AIHub task T-0003] [{self.name}]"
        self.command = f"/bin/codex -m demo {self.marker} Example"
        self.enterContext(patch.object(transcripts, "codex_home", return_value=self.home))
        self.enterContext(patch.object(tmux.sys, "platform", "darwin"))
        self.enterContext(patch.object(tmux, "available", return_value=True))
        self.enterContext(patch.object(tmux, "capture", return_value="» Ask Codex to do anything"))
        self.process = self.enterContext(patch.object(tmux, "_process_table", return_value={42: (1, self.command)}))
        self.files = self.enterContext(patch.object(tmux, "_open_chats", return_value={}))
        self.run = self.enterContext(patch.object(tmux, "run", side_effect=self.command_tmux))
        self.pin = ""
        self.pid = "42"

    async def command_tmux(self, cmd, *args):
        if cmd == "list-panes":
            return f"%3\t{self.name}\t0\t0\t42\t{self.home}\tcodex\t0\t0\tcodex\t{self.pin}\t0\t\t{self.born}"
        if cmd == "display-message":
            return f"{self.pid}\t{self.pin}\n"
        self.assertEqual(cmd, "set-option")
        self.assertEqual(args[:-1], ("-p", "-t", "%3", "@aihub_transcript"))
        self.pin = args[-1]
        return ""

    def log(self, prompt=None, cwd=None, origin="codex-tui", source="vscode"):
        thread = str(uuid.uuid4())
        path = self.day / f"rollout-2026-12-17T10-00-00-{thread}.jsonl"
        rows = [
            ("session_meta", dict(id=thread, source=source, originator=origin, cwd=str(cwd or self.home))),
            ("response_item", dict(type="message", role="user", content=[
                dict(type="input_text", text=prompt or self.marker + " Example")])),
            ("response_item", dict(type="message", role="assistant", content=[
                dict(type="output_text", text="Ready")]))]
        path.write_text("".join(json.dumps(dict(type=k, payload=v)) + "\n" for k, v in rows))
        return str(path)

    async def test_quick_ready_is_pinned_and_survives_later_reads(self):
        pane, = await tmux.list_panes()
        self.assertFalse(pane["transcript"])
        original = self.log()
        self.log(prompt=self.marker.replace("0123456789abcdef", "fedcba9876543210"))
        pane, = await tmux.list_panes()
        self.assertEqual(pane["transcript"], original)
        self.assertEqual(self.pin, original)
        client = Node.__new__(Node)
        with patch.object(transcripts, "codex_task_launch", side_effect=AssertionError("already pinned")):
            matched = await client._conversation_pane(transcripts.conversation_from_path(original))
        self.assertTrue(matched["resume_verified"])
        self.assertTrue(matched["pin_only"])
        self.assertEqual(tmux.transcript_for(matched).page()["messages"][-1]["text"], "Ready")

    async def test_never_guess_or_override_conflicts(self):
        self.log(cwd=self.day)
        self.log(origin="codex-desktop")
        self.log(source={"subagent": {"thread_spawn": {}}})
        self.log(prompt="Quoted later " + self.marker)
        pane, = await tmux.list_panes()
        self.assertFalse(pane["transcript"])
        self.log()
        self.log()
        pane, = await tmux.list_panes()
        self.assertFalse(pane["transcript"])
        self.assertFalse(self.pin)

    async def test_ignore_wrong_process_and_conflicting_writer(self):
        self.log()
        self.pid = "88"
        pane, = await tmux.list_panes()
        self.assertFalse(pane["transcript"])
        self.pid = "42"
        self.process.return_value = {42: (1, "bash -c " + self.command)}
        pane, = await tmux.list_panes()
        self.assertFalse(pane["transcript"])
        self.process.return_value = {42: (1, self.command)}
        self.files.return_value = {42: {("codex", self.log(prompt="Other task"))}}
        pane, = await tmux.list_panes()
        self.assertFalse(pane["transcript"])
        self.assertFalse(self.pin)

    async def test_live_writer_is_also_pinned_and_not_lost_on_close(self):
        path = self.log()
        self.files.return_value = {42: {("codex", path)}}
        pane, = await tmux.list_panes(verify_conversations=True)
        self.assertEqual(self.pin, path)
        self.assertFalse(pane.get("pin_only"))
        self.files.return_value = {}
        pane, = await tmux.list_panes()
        self.assertEqual(pane["transcript"], path)

    def test_legacy_prefix_never_discovers_an_unbound_log(self):
        brief = "[AIHub task T-0003] " + "Example\n" * 44
        path = self.log(prompt=brief)
        old = "t-0003-codex-abcd"
        cmd = "codex " + brief.replace("\n", r"\012")
        self.assertFalse(tmux._task_marker(cmd, old))
        self.assertFalse(tmux._task_marker(cmd.replace("Example", "Different"), old, path))
        self.assertEqual(tmux._task_marker(cmd, old, path), "[AIHub task T-0003]")
