"""Old Gemini sessions may still invoke the retired hook until they reload."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from aihub import lead_guard


class LeadGuard(unittest.TestCase):
    def test_cached_hook_leaves_native_decision_unchanged(self):
        event = {"hookEventName": "PreToolUse", "toolCall": {"name": "invoke_subagent"},
                 "conversationId": "01234567-1234-1234-1234-012345678901"}
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run([sys.executable, "-I", "-B", lead_guard.__file__, folder],
                                    input=json.dumps(event), text=True, capture_output=True,
                                    check=True, timeout=5)
            self.assertEqual(json.loads(result.stdout), {})
            self.assertEqual(result.stderr, "")
            self.assertEqual(list(Path(folder).iterdir()), [])
