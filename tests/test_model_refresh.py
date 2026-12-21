"""Explicit model-picker refreshes without external clients."""
import asyncio
import json
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aihub import local_mac, tmux
from aihub.hub import Hub

MODEL = "claude-example-b[1m]"
CHOICES = {"agent": "claude", "models": [MODEL], "model_labels": {MODEL: "Example B"},
           "efforts_by_model": {"": ["high"], MODEL: ["low", "high", "max"]},
           "efforts": ["low", "high", "max"]}


class Picker(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.n = local_mac.MacNode.__new__(local_mac.MacNode)
        self.n.presets = {"claude": "'/adapter folder/claude' --mcp-config /private", "agy": "agy", "codex": "codex"}
        self.n.cfg = {"claude_binary": "/bin/example-client", "workspace": "."}
        self.n._options = {}
        self.n._scan_lock = asyncio.Lock()

    async def test_concurrent_open_coalesces_and_next_open_requeries(self):
        def query(*args):
            time.sleep(0.03)
            return CHOICES
        with patch.object(local_mac.claude_models, "choices", side_effect=query) as read:
            left, right = await asyncio.gather(self.n.rpc_refresh_options("claude"), self.n.rpc_refresh_options("claude"))
            self.assertEqual(left, right)
            self.assertFalse(left["stale"])
            read.assert_called_once_with("/adapter folder/claude", {})
            self.assertEqual(await self.n.rpc_refresh_options("claude"), left)
            self.assertEqual(read.call_count, 2)
        with patch.object(local_mac.claude_models, "choices", return_value=None):
            self.assertEqual(await self.n.rpc_refresh_options("claude"), {"options": CHOICES, "stale": True})
        with self.assertRaises(ValueError):
            await self.n.rpc_refresh_options("/arbitrary")

    async def test_refresh_bypasses_previous_cli_probe_and_keeps_last_success(self):
        agy = local_mac.agent_settings
        self.addCleanup(agy._agy_models.cache_clear)
        with patch.object(agy.subprocess, "run") as cli:
            for suffix in ("high", "xhigh"):
                model = "gemini-test-" + suffix
                cli.return_value.stdout = model + "   Example " + suffix
                result = await self.n.rpc_refresh_options("agy")
                self.assertEqual(result["options"]["models"], [model])
                self.assertEqual(result["options"]["model_labels"][model], "Example " + suffix)
            cli.return_value.stdout = ""
            stale = await self.n.rpc_refresh_options("agy")
            self.assertTrue(stale["stale"])
            self.assertEqual(stale["options"], result["options"])
            self.assertEqual(cli.call_count, 3)
        with patch.object(local_mac.codex_models, "choices", return_value={"catalog_cached": True}):
            self.assertTrue((await self.n.rpc_refresh_options("codex"))["stale"])

    async def test_invalid_claude_pair_rejected_before_kill_or_launch(self):
        self.n._options = {"claude": CHOICES}
        self.n._conversation_open = asyncio.Lock()
        chat = "claude:00000000-0000-4000-8000-000000000001"
        meta = {"agent": "claude", "conversation": chat, "cwd": "."}
        with patch.object(local_mac.transcripts, "resolve_conversation", return_value=meta), \
                patch.object(self.n, "_can_resume", return_value=True), patch.object(local_mac.shutil, "which", return_value="ok"), \
                patch.object(tmux, "kill") as kill, patch.object(tmux, "launch") as launch:
            with self.assertRaisesRegex(ValueError, "effort"):
                await self.n.rpc_restart_conversation("tmux:%1", chat, MODEL, "xhigh")
            with self.assertRaisesRegex(ValueError, "effort"):
                await self.n.rpc_launch("claude", cwd=".", model=MODEL, effort="xhigh")
            kill.assert_not_called()
            launch.assert_not_called()

    async def test_web_options_defaults_and_untrusted_targets(self):
        workspace = self.enterContext(tempfile.TemporaryDirectory())
        hub = Hub({"token": "test", "workspace": workspace})
        conn = hub.nodes["mac"] = SimpleNamespace(ws=SimpleNamespace(closed=False),
            info={"presets": ["claude"], "model_refresh": True}, call=AsyncMock(return_value={"options": CHOICES, "stale": False}))
        req = SimpleNamespace(match_info={"node": "mac", "preset": "claude"}, json=AsyncMock(return_value={}))
        with patch.object(hub.setup, "agent_defaults", return_value={"claude": {"model": MODEL, "effort": "low"}}):
            result = json.loads((await hub.r_refresh_options(req)).body)
            self.assertEqual(result["raw_options"], CHOICES)
            self.assertEqual(result["options"]["default_model"], MODEL)
            self.assertEqual(result["options"]["default_effort"], "low")
            self.assertEqual(conn.info["agent_options"]["claude"], CHOICES)
        req.json.return_value = {"command": "deny"}
        with self.assertRaises(ValueError):
            await hub.r_refresh_options(req)
        req.json.return_value = {}
        req.match_info["preset"] = "unknown"
        with self.assertRaises(ValueError):
            await hub.r_refresh_options(req)
        conn.call.assert_awaited_once()
