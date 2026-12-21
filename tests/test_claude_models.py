"""Synthetic Claude adapter controls only. No provider, user projects or MCP configuration."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from aihub import claude_models as picker


ROWS = [
    {"value": "default", "displayName": "Default (recommended)",
     "supportsEffort": True, "supportedEffortLevels": ["high"]},
    {"value": "claude-example-a[1m]", "displayName": "Example A", "supportsEffort": True,
     "supportedEffortLevels": ["high"], "supportsFastMode": True},
    {"value": "claude-example-b[1m]", "displayName": "Example B", "supportsEffort": True,
     "supportedEffortLevels": ["low", "high", "max"]},
]


def response(models, request_id="1", subtype="success"):
    payload = {"account": {"email": "private@example.test"}, "models": models, "fast_mode_state": "on"}
    return json.dumps({"type": "control_response", "response": {
        "request_id": request_id, "subtype": subtype, "response": payload}})


@unittest.skipUnless(os.name == "posix", "Mac adapter uses POSIX process groups")
class ClaudeModels(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="fake adapter ")
        self.addCleanup(directory.cleanup)
        self.binary = Path(directory.name) / "claude"

    def adapter(self, code):
        self.binary.write_text(f"#!{sys.executable}\nimport json, os, sys, time\n" + code)
        self.binary.chmod(0o700)
        return str(self.binary)

    def test_initialize_only_with_no_project_or_mcp_credentials(self):
        log = self.binary.parent / "calls.json"
        binary = self.adapter(f"""
message = json.loads(sys.stdin.readline())
print('unrelated notice')
print({response([{"value": "wrong-id"}], "2")!r})
print({response(ROWS)!r}, flush=True)
with open({str(log)!r}, 'w') as f:
    json.dump([sys.argv[1:], os.getcwd(), message, sys.stdin.read()], f)
""")
        opts = picker.choices(binary, {})
        self.assertEqual(opts, {
            "agent": "claude", "models": ["claude-example-a[1m]", "claude-example-b[1m]"],
            "model_labels": {"claude-example-a[1m]": "Example A", "claude-example-b[1m]": "Example B"},
            "efforts": ["high", "low", "max"],
            "efforts_by_model": {"": ["high"], "claude-example-a[1m]": ["high"],
                                 "claude-example-b[1m]": ["low", "high", "max"]},
        })
        args, cwd, message, rest = json.loads(log.read_text())
        self.assertEqual(args, ["--strict-mcp-config", "--no-session-persistence", "--print",
                                "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"])
        self.assertFalse(Path(cwd).exists())
        self.assertEqual(message, {"type": "control_request", "request_id": "1", "request": {"subtype": "initialize"}})
        self.assertEqual(rest, "")

    def test_refresh_and_configured_subset(self):
        with patch.object(picker, "_query", side_effect=[ROWS, ROWS[:2]]) as query:
            opts = picker.choices(str(self.binary), {"models": ["claude-example-b[1m]", "hidden"],
                                                     "efforts": ["max", "unsupported"]})
            self.assertEqual(opts["models"], ["claude-example-b[1m]"])
            self.assertEqual(opts["efforts_by_model"], {"": [], "claude-example-b[1m]": ["max"]})
            self.assertEqual(opts["efforts"], ["max"])
            self.assertEqual(picker.choices(str(self.binary), {})["models"], ["claude-example-a[1m]"])
            self.assertEqual(query.call_count, 2)

    def test_invalid_values_and_no_default(self):
        rows = [None, {}, {"value": "--print"}, {"value": "x;bad"}, {"value": []},
                {"value": "x", "displayName": "bad\nname", "supportedEffortLevels": ["high", [], "high", "x;bad"]},
                {"value": "x", "displayName": "duplicate"},
                {"value": "y", "supportsEffort": False, "supportedEffortLevels": ["high"]}]
        with patch.object(picker, "_query", return_value=rows):
            opts = picker.choices(str(self.binary), {})
        self.assertEqual(opts["models"], ["x", "y"])
        self.assertEqual(opts["model_labels"], {"x": "x", "y": "y"})
        self.assertEqual(opts["efforts_by_model"], {"": [], "x": ["high"], "y": []})

    def test_no_overlapping_probes_or_path_search(self):
        with patch.object(picker, "_query") as query:
            self.assertIsNone(picker.choices("claude", {}))
            with picker._PROBING:
                self.assertIsNone(picker.choices(str(self.binary), {}))
            query.assert_not_called()
        self.assertIsNone(picker.choices(str(self.binary), {}))

    def test_invalid_protocol_and_bounded_reads(self):
        for value in (response(ROWS, subtype="error"), response(ROWS, "2"), response({}), response([]),
                      '{"type":"control_response","response":[]}', '{"models":[{"value":"x"}]}'):
            with self.subTest(value=value):
                self.assertIsNone(picker.choices(self.adapter(f"print({value!r})"), {}))
        with patch.object(picker, "_MAX_BYTES", 8):
            self.assertIsNone(picker.choices(self.adapter(f"print({response(ROWS)!r})"), {}))

    def test_partial_line_timeout_reaps_process(self):
        pid_file = self.binary.parent / "pid"
        binary = self.adapter(f"""
with open({str(pid_file)!r}, 'w') as f:
    f.write(str(os.getpid()))
print('{{', end='', flush=True)
time.sleep(15)
""")
        started = time.monotonic()
        with patch.object(picker, "_TIMEOUT", 0.4):
            self.assertIsNone(picker.choices(binary, {}))
        self.assertLess(time.monotonic() - started, 4)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pid_file.read_text()), 0)


if __name__ == "__main__":
    unittest.main()
