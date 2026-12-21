"""Size and behavior of the one-line task footer sent to native agents."""
import json
import unittest
from unittest.mock import patch

from aihub import task_status


class ShortStatus(unittest.TestCase):
    task = {"id": "T-0002", "project": "sample"}

    def test_shared_footer_keeps_example_and_receipt_within_budget(self):
        for agent in ("codex", "gemini", "claude"):
            with self.subTest(agent=agent):
                text = task_status.note(self.task, {}, author="@" + agent, agent=agent)
                self.assertTrue(text.startswith("[AIHub task status] "))
                self.assertEqual(len(text.splitlines()), 1)
                self.assertLessEqual(len(text), 550 if agent == "claude" else 370)
                args, _ = json.JSONDecoder().raw_decode(text[text.index("{"):])
                self.assertEqual(args, {"id": "T-0002", "summary": f"@{agent} …"})
                for guard in ("summary_saved=true", "summary match", "team progress", "No HTTP",
                              "tokens", "permission changes", "denials", "actual error"):
                    self.assertIn(guard, text)
                self.assertEqual("return the receipt" in text, agent == "claude")

    def test_fallback_requires_local_capability_and_quotes_python(self):
        with patch.object(task_status.sys, "executable", "/app support/python"):
            text = task_status.note(self.task, {"local_task_status": True})
            self.assertLessEqual(len(text), 490)
            self.assertIn("missing or disconnected", text)
            self.assertIn("'/app support/python' -I -m aihub.task_status T-0002", text)
            self.assertIn("summary only on stdin", text)
            self.assertIn("Verify Saved", text)
            for value in (False, "true", 1):
                self.assertNotIn("aihub.task_status", task_status.note(self.task, {"local_task_status": value}))

    def test_malformed_values_cannot_add_instructions(self):
        with patch.object(task_status.sys, "executable", "/app\nother"):
            text = task_status.note(self.task, {"local_task_status": True}, author="@dev\nextra")
            self.assertNotIn("aihub.task_status", text)
            self.assertNotIn("extra", text)
            self.assertNotIn("prefix", text)
