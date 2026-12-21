"""Offline checks for Gemini via Antigravity CLI. Do not start a real provider."""
import json
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aihub import agent_settings as settings, node

THREAD = "00000000-0000-4000-8000-000000000001"
MODEL = "gemini-0-example-medium"
CLI = "/tmp/Agent Tools/agy"


class AgyOptions(unittest.TestCase):
    def setUp(self):
        settings._agy_models.cache_clear()
        self.addCleanup(settings._agy_models.cache_clear)

    def test_cli_models_and_cache(self):
        rows = [f"{MODEL}\tGemini 0 Example (Medium)", "", "unrelated\tOther vendor", "gemini-bad;cmd",
                "--model gemini-x", "gemini-0-sample-high    Other", MODEL]
        cmd = shlex.join([CLI, "--sandbox"])
        with patch.object(subprocess, "run") as run:
            run.return_value.stdout = "\n".join(rows)
            for _ in range(2):
                self.assertEqual(settings.choices("agy", cmd),
                                 {"agent": "agy", "models": [MODEL, "gemini-0-sample-high"], "efforts": [],
                                  "model_labels": {MODEL: "Gemini 0 Example (Medium)", "gemini-0-sample-high": "Other"}})
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], [CLI, "models"])
        self.assertGreater(run.call_args.kwargs["timeout"], 0)

    def test_configured_and_offline(self):
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("agy", 6)) as run:
            opts = {"models": ["gemini-special", "--unsafe"], "efforts": ["high"]}
            self.assertEqual(settings.choices("agy", "agy", opts),
                             {"agent": "agy", "models": ["gemini-special"], "efforts": []})
            run.assert_not_called()
            self.assertEqual(settings.choices("agy", "agy")["models"], [])
            previous = {"agent": "agy", "models": [MODEL], "efforts": []}
            self.assertEqual(settings.choices("agy", "agy", previous=previous), previous)

    def test_login_uses_only_exit_status(self):
        with patch.object(subprocess, "run") as run:
            for code, expected in ((0, True), (1, False), (2, None)):
                run.return_value.returncode = code
                self.assertIs(settings.signed_in("agy"), expected)
            self.assertEqual(run.call_args.args[0], ["agy", "login", "--status"])
            self.assertEqual(run.call_args.kwargs["stdout"], subprocess.DEVNULL)
            self.assertEqual(run.call_args.kwargs["stderr"], subprocess.DEVNULL)
            run.side_effect = subprocess.TimeoutExpired("agy", 6)
            self.assertIsNone(settings.signed_in("agy"))

    def test_active_model_from_latest_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "transcript_full.jsonl"
            entry = {"type": "PLANNER_RESPONSE", "created_at": "2026-12-16T06:50:53Z", "source": "MODEL",
                     "model": MODEL}
            rows = [dict(entry, model="gemini-other"), entry, dict(entry, type="USER_INPUT", model="gemini-wrong")]
            file.write_text("".join(json.dumps(row) + "\n" for row in rows))
            got = settings.current(str(file), "agy")
            self.assertEqual(got["model"], MODEL)
            self.assertGreater(got["settings_seen_at"], 0)


class AgySession(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.node = node.Node.__new__(node.Node)
        self.node.name = "test"
        self.node.cfg = {}
        self.node.presets = {"agy": shlex.quote(CLI)}

    def test_model_flag(self):
        cmd = self.node._with_options(self.node.presets["agy"], MODEL)
        self.assertEqual(shlex.split(cmd), [CLI, "--model", MODEL])
        for model in ("--bad", "other-model", "gemini-x;bad"):
            with self.assertRaises(ValueError):
                self.node._with_options("agy", model)
        with self.assertRaises(ValueError):
            self.node._with_options("agy", MODEL, "high")

    def test_reject_preset_with_existing_session_or_headless_mode(self):
        for arg in ("--conversation=foo", "--resume foo", "-r foo", "--continue", "-p foo", "acp"):
            self.node.presets = {"agy": "agy " + arg}
            self.assertIsNone(self.node._preset_for("agy"))

    async def test_live_projection_only_for_busy_recent_page(self):
        from unittest.mock import Mock
        tr = Mock(path="/test/log", title="Demo", draft="partial", activity="2 tool calls")
        tr.page.return_value = dict(messages=[], total=2, first=2, messages_revision="new")
        pane = dict(agent="agy", native_busy=True, conversation="agy:" + THREAD)
        with patch.object(node.tmux, "pane_info", return_value=pane), \
                patch.object(node.tmux, "transcript_for", return_value=tr), \
                patch.object(node.tmux, "capture", return_value=">\n? for shortcuts"):
            page = await node.tmux.read("%6", since=2, screen=False)
            self.assertEqual((page["draft"], page["activity"]), ("partial", "2 tool calls"))
            self.assertIsNone(page["screen"])
            self.assertEqual(page["messages"], [])
            history = await node.tmux.read("%6", before=2)
            pane.update(native_busy=False)
            idle = await node.tmux.read("%6")
            for result in (history, idle):
                self.assertEqual((result["draft"], result["activity"]), ("", ""))

    async def test_resume_uses_native_id(self):
        meta = {"agent": "agy", "conversation": "agy:" + THREAD, "path": "/test/log", "cwd": "/test"}
        live = {"conversation_alive": True, "id": "tmux:%8", "conversation_state": "idle"}
        with patch.object(self.node, "_conversation_pane", side_effect=[None, live]), \
                patch.object(self.node, "_can_resume", return_value=True), patch.object(node.tmux, "launch") as launch:
            launch.return_value = {"id": "tmux:%8"}
            result = await self.node._resolve_tmux_conversation(meta, True, model=MODEL)
        self.assertEqual(result, (live, False))
        launch.assert_awaited_once()
        self.assertEqual(shlex.split(launch.await_args.args[0]), [CLI, "--conversation", THREAD, "--model", MODEL])
        self.assertEqual(launch.await_args.kwargs["transcript"], meta["path"])


if __name__ == "__main__":
    unittest.main()
