"""Offline Codex catalog and launch tests. No CLI, user credentials or tmux sessions."""
import asyncio
import json
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aihub import agent_settings, codex_models, node
from aihub.task_chats import TaskChats

MODEL_A, MODEL_B = "gpt-0.1-example", "gpt-0-sample"
THREAD = "00000000-0000-4000-8000-000000000001"
OPTIONS = {
    "agent": "codex", "models": [MODEL_A, MODEL_B], "model_labels": {MODEL_A: "GPT-0.1 Example", MODEL_B: "GPT-0 Sample"},
    "efforts_by_model": {MODEL_A: ["high", "ultra"], MODEL_B: ["high", "max"]},
    "recommended_efforts": {MODEL_A: "high", MODEL_B: "high"}, "default_model": MODEL_A, "default_effort": "ultra",
}


class CodexCatalog(unittest.TestCase):
    def setUp(self):
        codex_models.catalog.cache_clear()
        self.addCleanup(codex_models.catalog.cache_clear)

    def test_picker_uses_visible_models_and_configured_default(self):
        rows = [{"model": model, "displayName": name, "isDefault": model == MODEL_B,
                 "supportedReasoningEfforts": [{"reasoningEffort": e} for e in OPTIONS["efforts_by_model"][model]],
                 "defaultReasoningEffort": "high"} for model, name in OPTIONS["model_labels"].items()]
        rows.extend([{"model": "internal", "hidden": True}, {"model": "--invalid"}])
        config = {"model": MODEL_A, "model_reasoning_effort": "ultra", "unrelated": "private"}
        with patch.object(codex_models, "_query", return_value=(rows, config)) as query:
            found = agent_settings.choices("codex", "codex")
            self.assertEqual(found, agent_settings.choices("codex", "codex"))
        query.assert_awaited_once_with("codex")
        self.assertEqual({k: found[k] for k in OPTIONS}, OPTIONS)
        self.assertNotIn("private", json.dumps(found))

    def test_timeout_reads_visible_cache_only(self):
        models = [{"slug": MODEL_A, "visibility": "list", "display_name": "GPT-0.1 Example",
                   "supported_reasoning_levels": [{"effort": "high"}, {"effort": "ultra"}],
                   "default_reasoning_level": "high"}, {"slug": MODEL_B, "visibility": "hide"}]
        with tempfile.TemporaryDirectory() as tmp, patch.object(codex_models, "codex_home", return_value=Path(tmp)), \
                patch.object(codex_models, "_query", side_effect=TimeoutError):
            Path(tmp, "models_cache.json").write_text(json.dumps({"models": models}))
            Path(tmp, "config.toml").write_text(f'model = "{MODEL_A}"\nmodel_reasoning_effort = "ultra"\n')
            found = codex_models.choices("codex", {})
        self.assertEqual(found["models"], [MODEL_A])
        self.assertEqual(found["efforts_by_model"], {MODEL_A: ["high", "ultra"]})
        self.assertEqual((found["default_model"], found["default_effort"]), (MODEL_A, "ultra"))

    def test_switch_model_drops_incompatible_inherited_effort(self):
        defaults = {"model": MODEL_A, "effort": "ultra"}
        self.assertEqual(codex_models.resolve(OPTIONS, "", "", defaults), (MODEL_A, "ultra"))
        self.assertEqual(codex_models.resolve(OPTIONS, MODEL_B, ""), (MODEL_B, "high"))
        self.assertEqual(codex_models.resolve(OPTIONS, MODEL_B, "", defaults), (MODEL_B, "high"))
        self.assertEqual(codex_models.resolve(OPTIONS, MODEL_B, "max", defaults), (MODEL_B, "max"))
        self.assertEqual(codex_models.resolve(OPTIONS, "", "", {"model": MODEL_B}), (MODEL_B, "high"))
        launch = codex_models.with_defaults(OPTIONS, {"model": MODEL_B, "effort": "max"})
        self.assertEqual((launch["default_model"], launch["default_effort"]), (MODEL_B, "max"))
        self.assertEqual((launch["cli_default_model"], launch["cli_default_effort"]), (MODEL_A, "ultra"))
        with self.assertRaises(ValueError):
            codex_models.resolve(OPTIONS, MODEL_B, "ultra")

    def test_removed_model_is_rejected_only_when_explicit(self):
        with self.assertRaises(ValueError):
            codex_models.resolve(OPTIONS, "removed", "")
        launch = codex_models.with_defaults(OPTIONS, {"model": "removed"})
        self.assertEqual(launch["default_model"], MODEL_A)


class CodexNode(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.node = node.Node.__new__(node.Node)
        self.node.name, self.node.cfg, self.node.presets = "test", {}, {"codex": "codex"}
        self.node._options = {"codex": OPTIONS}
        self.node._scan_lock = asyncio.Lock()

    async def test_periodic_refresh_only_pushes_changes(self):
        ws = Mock(closed=False, send_json=AsyncMock())
        changed = {**OPTIONS, "default_effort": "high"}
        with patch.object(node, "MODEL_REFRESH_SECONDS", 0), patch.object(codex_models, "signature", return_value=()), \
                patch.object(agent_settings, "choices", side_effect=[OPTIONS, changed, changed]) as probe, \
                patch.object(asyncio, "sleep", side_effect=[None, None, None, asyncio.CancelledError]):
            with self.assertRaises(asyncio.CancelledError):
                await self.node._watch_models(ws)
        self.assertEqual(probe.call_count, 3)
        ws.send_json.assert_awaited_once_with({"type": "agent_options", "agent_options": {"codex": changed}})

    async def test_invalid_effort_does_not_stop_member(self):
        conn = Mock(info={"agent_options": self.node._options}, call=AsyncMock())
        chats = TaskChats(Mock())
        chats.hub.setup.agent_defaults.return_value = {}
        row = {"node": "test", "kind": "tmux", "agent": "codex", "preset": "codex",
               "session": "tmux:%8", "binding": "codex:" + THREAD}
        with patch.object(chats, "_member", return_value=row), patch.object(chats, "_busy", return_value=False), \
                patch.object(chats, "_live", return_value=(conn, "idle", row["session"])):
            with self.assertRaises(ValueError):
                await chats.configure("T-0001", "member", model=MODEL_B, effort="ultra")
        conn.call.assert_not_called()

    async def test_launch_and_resume_pass_id_and_effort(self):
        meta = {"agent": "codex", "conversation": "codex:" + THREAD, "path": "/test/log", "cwd": "."}
        live = {"conversation_alive": True, "id": "tmux:%8", "conversation_state": "idle"}
        with patch.object(self.node, "_conversation_pane", side_effect=[None, live]), \
                patch.object(self.node, "_can_resume", return_value=True), patch.object(node.tmux, "launch") as launch:
            launch.return_value = {"id": "tmux:%8"}
            await self.node.rpc_launch("codex", cwd=".", model=MODEL_A, effort="ultra")
            await self.node._resolve_tmux_conversation(meta, True, model=MODEL_A, effort="ultra")
        flags = ["-m", MODEL_A, "-c", "model_reasoning_effort=ultra"]
        self.assertEqual([shlex.split(call.args[0]) for call in launch.await_args_list],
                         [["codex", *flags], ["codex", "resume", THREAD, *flags]])
