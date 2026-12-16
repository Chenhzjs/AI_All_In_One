"""Unit tests for task members: handles, the context note, and model/effort discovery."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aihub import agent_settings
from aihub.task_chats import _binding, context_note, handle

HELP = """  --effort <level>   Effort level for the current session
                     (low, medium, high, xhigh, max)
  --model <model>    Model for the current session. Provide
                     an alias for the latest model (e.g.
                     'fable', 'opus', or 'sonnet') or a
                     model's full name."""


class Members(unittest.TestCase):
    def test_handles_and_note(self):
        self.assertEqual(handle("Code Reviewer!"), "@code-reviewer")
        note = context_note({"id": "T-0007"}, {"handle": "@a"}, [{"handle": "@b"}, {"handle": "@c"}])
        self.assertEqual(len(note.splitlines()), 2)
        self.assertIn("other agents on this task: @b, @c", note)
        self.assertIn('{"id":"T-0007"}', note)

    def test_binding_kinds(self):
        claude = {"kind": "tmux", "agent": "claude", "id": "tmux:%1",
                  "transcript": "/h/.claude/projects/x/0f8fad5b-d9cb-469f-a165-70867728950e.jsonl"}
        self.assertEqual(_binding(claude), "claude:0f8fad5b-d9cb-469f-a165-70867728950e")
        self.assertEqual(_binding({**claude, "transcript": None}), "")  # Claude without its log yet
        gemini = {"kind": "tmux", "agent": "gemini", "id": "tmux:%2", "is_agent": True}
        self.assertEqual(_binding(gemini), "pane:tmux:%2")


class Settings(unittest.TestCase):
    def test_choices_from_help(self):
        agent_settings._help_text.cache_clear()
        with mock.patch.object(agent_settings, "_help_text", return_value=HELP), \
                mock.patch.object(agent_settings, "_recent_models", return_value=["claude-opus-5-5"]):
            got = agent_settings.choices("claude", "claude")
        self.assertEqual(got["models"], ["fable", "opus", "sonnet", "claude-opus-5-5"])
        self.assertEqual(got["efforts"], ["low", "medium", "high", "xhigh", "max"])
        with mock.patch.object(agent_settings, "_help_text", return_value=""):
            self.assertEqual(agent_settings.choices("claude", "claude", {"models": ["opus"]})["models"], ["opus"])

    def test_current_from_log(self):
        log = Path(tempfile.mkdtemp()) / "s.jsonl"
        rows = [{"type": "assistant", "timestamp": "2026-01-01T00:00:00Z", "effort": "low",
                 "message": {"model": "claude-sonnet-5-5"}},
                {"type": "user", "timestamp": "2026-01-01T00:01:00Z", "effort": "high", "message": {}}]
        log.write_text("".join(json.dumps(r) + "\n" for r in rows))
        got = agent_settings.current(str(log), "claude")
        self.assertEqual((got["model"], got["effort"]), ("claude-sonnet-5-5", "high"))
        self.assertGreater(got["settings_seen_at"], 0)


if __name__ == "__main__":
    unittest.main()
