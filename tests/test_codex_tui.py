"""Codex CLI 0.178 uses a cli/codex-tui rollout and a double-chevron prompt."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aihub import tmux, transcripts, transcript_export
from aihub.task_chats import TaskChats, TaskChatConflict, _binding

THREAD = "01a00000-0000-7000-8000-000000000001"
OTHER = "01a00000-0000-7000-8000-000000000002"


class CodexTui(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.folder = self.home / "sessions/2026/12/16"
        self.folder.mkdir(parents=True)
        self.enterContext(patch.object(transcripts, "codex_home", return_value=self.home))

    def rollout(self, ident=THREAD, source="cli", originator="codex-tui"):
        file = self.folder / f"rollout-2026-12-16T10-00-00-{ident}.jsonl"
        rows = [
            ("session_meta", dict(id=ident, source=source, originator=originator, cwd=str(self.home))),
            ("response_item", dict(type="message", role="developer", content=[dict(type="input_text", text="private")])),
            ("response_item", dict(type="message", role="user", content=[dict(type="input_text", text="Hello")])),
            ("event_msg", dict(type="user_message", message="Hello")),
            ("response_item", dict(type="message", role="assistant", content=[dict(type="output_text", text="Ready")])),
            ("event_msg", dict(type="task_complete")),
        ]
        file.write_text("".join(json.dumps(dict(type=t, payload=p)) + "\n" for t, p in rows))
        return str(file)

    def test_cli_is_readable_and_resumable(self):
        for source, ident in (("cli", THREAD), ("vscode", OTHER)):
            path = self.rollout(ident, source)
            meta = transcripts.conversation_from_path(path)
            self.assertEqual(meta["conversation"], "codex:" + ident)
            self.assertEqual(meta["prompt"], "Hello")
            self.assertEqual(_binding(dict(kind="tmux", agent="codex", transcript=path)), meta["conversation"])
            messages = transcripts.read(Path(path), "codex").messages
            self.assertEqual([m["text"] for m in messages], ["Hello", "Ready"])
            self.assertEqual(transcript_export.history_export(path)["messages"], messages)

    def test_only_one_main_cli_in_the_pane_can_match(self):
        primary = self.rollout()
        child = self.rollout(OTHER, {"subagent": {"thread_spawn": {}}})
        files = {42: {("codex", primary), ("codex", child)}}
        self.assertEqual(tmux._owned_chat("codex", self.home, [42], files)["path"], primary)
        self.assertIsNone(tmux._owned_chat("codex", self.folder, [42], files))
        self.rollout(OTHER)
        self.assertIsNone(tmux._owned_chat("codex", self.home, [42], files))

    def test_empty_mac_pane_never_displays_neighbor(self):
        self.rollout()
        with patch.object(tmux.sys, "platform", "darwin"):
            self.assertIsNone(tmux.transcript_for(dict(agent="codex", cwd=str(self.home))))

    def test_terminal_prompt(self):
        state = tmux.conversation_terminal_state
        for marker in ("»", "›"):
            screen = f"─────\n{marker} Ask Codex to do anything\n─────\nGPT-0.1-Example ultra\n? for shortcuts"
            self.assertEqual(state("codex", screen), "idle")
            self.assertEqual(state("codex", "Working (esc to interrupt)\n" + screen), "busy")
            self.assertEqual(state("codex", "Press Enter to confirm\n" + screen), "attention")
        self.assertEqual(state("codex", "Loading"), "starting")


class MemberLaunch(unittest.IsolatedAsyncioTestCase):
    async def test_only_bind_the_original_pane(self):
        hub = Mock()
        hub.nodes = {"mac": Mock(info={"presets": ["codex"]})}
        hub.nodes["mac"].ws.closed = False
        hub.tasks.get.return_value = dict(id="T-0002", status="todo", project="", task_chats=[])
        hub.setup.agent_defaults.return_value = {}
        chats = TaskChats(hub)
        chats.brief = Mock(return_value="Task brief")
        chats.participants = AsyncMock(return_value=[])
        pane = dict(kind="tmux", id="tmux:%1", node="mac", name="t-0002-codex-1234:0.0", agent="codex")
        hub.launch = AsyncMock(return_value=pane)
        live = dict(pane, transcript=f"/logs/rollout-date-{THREAD}.jsonl")
        hub.list_sessions = AsyncMock(return_value=[dict(live, name="another-terminal")])
        with patch("aihub.task_chats.asyncio.sleep", new_callable=AsyncMock):
            with self.assertRaises(TaskChatConflict):
                await chats.start("T-0002", "mac", "codex")
            hub.tasks.update.assert_not_called()
            hub.list_sessions.return_value = [live]
            await chats.start("T-0002", "mac", "codex")
        saved = hub.tasks.update.call_args.kwargs["task_chats"][0]
        self.assertEqual(saved["binding"], "codex:" + THREAD)
        self.assertTrue(saved["briefed"])
