"""Offline checks for model selection when a provider has no known default."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aihub import local_mac, tmux, translation


class ModelDefaults(unittest.IsolatedAsyncioTestCase):
    async def test_gemini_launch_uses_cli_unless_configured_or_overridden(self):
        node = local_mac.MacNode.__new__(local_mac.MacNode)
        node.name = "test"
        node.presets = {"agy": "agy"}
        with tempfile.TemporaryDirectory() as cwd, patch.object(tmux, "launch") as launch:
            node.cfg = {"workspace": cwd}
            await node.rpc_launch("agy", cwd)
            self.assertEqual(launch.await_args.args[0], "agy")
            node.cfg["gemini_model"] = "gemini-example-a"
            await node.rpc_launch("agy", cwd)
            self.assertEqual(launch.await_args.args[0], "agy --model gemini-example-a")
            await node.rpc_launch("agy", cwd, model="gemini-example-b")
            self.assertEqual(launch.await_args.args[0], "agy --model gemini-example-b")

    def test_compatible_endpoint_requires_and_retains_its_own_model(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "translation.json"
            service = translation.Translation(path)
            with self.assertRaisesRegex(ValueError, "model ID"):
                service.update({"provider": "openai", "model": ""})
            self.assertFalse(path.exists())
            service.update({"provider": "openai", "model": "example-translator"})
            restored = translation.Translation(path)
            self.assertEqual(restored.update({"enabled": False})["model"], "example-translator")
            self.assertEqual(restored.update({"provider": "qwen"})["model"], "qwen-mt-flash")
