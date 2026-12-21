import json
import os
import shlex
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from aihub import tmux, local_mac, transcripts
from aihub.task_chats import _binding

ID = "00000000-0000-4000-8000-000000000002"


class MacMcp(unittest.IsolatedAsyncioTestCase):
    async def test_adapter_uses_claude_identity_and_private_config(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="test CLI ")))
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(data)}))
        binary = data / "fake client"
        binary.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        binary.chmod(0o700)
        settings = {"claude_adapter": {"executable": str(binary), "config_dir": "~/.example-client",
                                       "help_args": ["--example-help", "two words"],
                                       "isolation_flag": "--example-mode"}}
        client = local_mac.configure_claude(data, settings, "sample-token")
        config = client["claude_mcp_file"]
        self.assertEqual(client["claude_isolation_flag"], "--example-mode")
        cmd = shlex.join([str(config.with_name("claude")), "--mcp-config", str(config)])
        node = local_mac.MacNode.__new__(local_mac.MacNode)
        node.presets = {"claude": cmd}
        self.assertEqual(node._agent_of(cmd), "claude")
        self.assertEqual(node._preset_for("claude"), cmd)
        self.assertEqual(transcripts.claude_home(), data / ".example-client")
        self.assertNotIn("sample-token", cmd)
        adapter, flag, path = shlex.split(cmd)
        self.assertEqual(flag, "--mcp-config")
        self.assertEqual(Path(path).stat().st_mode & 0o777, 0o600)
        self.assertEqual(subprocess.check_output([adapter, "--help"], text=True).splitlines(), ["--example-help", "two words"])
        args = shlex.split(node._with_options(cmd, "opus", "high")) + ["--resume", ID]
        self.assertEqual(subprocess.check_output(args, text=True).splitlines(), args[1:])
        node.cfg = {**client, "mcp_token": "replacement"}
        with mock.patch.object(node, "rpc_agent_status", return_value=[]), \
                mock.patch.object(local_mac.Node, "rpc_connect_mcp") as global_connect:
            await node.rpc_connect_mcp("claude")
            global_connect.assert_not_called()
        entry = json.loads(Path(path).read_text())["mcpServers"]["aihub"]
        self.assertEqual(entry["headers"]["Authorization"], "Bearer " + node.cfg["mcp_token"])
        self.assertFalse((data / ".claude.json").exists())
        self.assertFalse((data / ".example-client").exists())

    def test_adapter_uses_native_defaults_and_requires_explicit_isolation(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(data), "PATH": str(data)}))
        self.assertEqual(local_mac.configure_claude(data, {}, "sample"), {})
        binary = data / "claude"
        binary.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        binary.chmod(0o700)
        client = local_mac.configure_claude(data, {}, "sample")
        self.assertEqual(client["claude_isolation_flag"], "")
        adapter = client["claude_mcp_file"].with_name("claude")
        self.assertEqual(subprocess.check_output([adapter, "--help"], text=True), "--help\n")
        for invalid in ({"help_args": "bad"}, {"isolation_flag": "--a --b"}, {"executable": 42}):
            with self.assertRaises(ValueError):
                local_mac.configure_claude(data, {"claude_adapter": invalid}, "sample")

    async def test_only_changed_config_marks_existing_client_panes(self):
        node = local_mac.MacNode.__new__(local_mac.MacNode)
        panes = [{"agent": "codex", "pane": "%2"}, {"agent": "agy", "pane": "%3"}]
        for agent, pane in [("codex", "%2"), ("agy", "%3")]:
            with mock.patch.object(local_mac.Node, "rpc_connect_mcp", return_value=[]), \
                    mock.patch.object(tmux, "list_panes", return_value=panes), \
                    mock.patch.object(tmux, "run") as mark, \
                    mock.patch.object(local_mac.agent_settings, "mac_mcp_server",
                                      side_effect=[{}, {"enabled": True}, {"enabled": True}, {"enabled": True}]):
                await node.rpc_connect_mcp(agent)
                await node.rpc_connect_mcp(agent)
                mark.assert_awaited_once_with("set-option", "-p", "-t", pane, "@aihub_mcp_missing", "1")


class MacLive(unittest.TestCase):
    def test_ownership(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            data = f"p12\ncagy\nf1\nau\nn{root}/presence/{ID}.lock\np14\ncbash\nn{root}/presence/{ID}.lock"
            with mock.patch.object(tmux.antigravity, "home", return_value=root), \
                    mock.patch.object(tmux.shutil, "which", return_value="/usr/sbin/lsof"), \
                    mock.patch.object(tmux.subprocess, "run", return_value=mock.Mock(stdout=data)):
                ids = tmux._open_chats({12, 14})
            self.assertEqual(ids, {12: {("agy", ID)}})
            row = {"agent": "agy", "cwd": name, "conversation": "agy:" + ID}
            with mock.patch.object(tmux.antigravity, "lookup", return_value=row):
                self.assertEqual(tmux._owned_chat("agy", name, [12], ids), row)
                self.assertIsNone(tmux._owned_chat("agy", "/", [12], ids))
                ids[12].add(("agy", "other"))
                self.assertIsNone(tmux._owned_chat("agy", name, [12], ids))
            self.assertIsNone(tmux.transcript_for({"agent": "agy", "cwd": name}))
            session = dict(row, kind="tmux", transcript=f"/app/brain/{ID}/.system_generated/logs/transcript_full.jsonl")
            self.assertEqual(_binding(session), "agy:" + ID)
            self.assertEqual(_binding(dict(session, conversation="agy:other")), "")

    def test_prompt_states(self):
        check = tmux._agy_state
        self.assertEqual(check("Do you trust this project?\n> Yes, I trust this folder\n Enter Confirm"), "attention")
        self.assertEqual(check(">\n? for shortcuts"), "idle")
        self.assertEqual(check("esc to cancel"), "busy")
        self.assertEqual(check("? for shortcuts", True), "busy")
        self.assertEqual(check(""), "starting")

    def test_persistent_login_and_single_use(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            first = local_mac.secret(root)
            self.assertEqual(first, local_mac.secret(root))
            self.assertEqual((root / 'access-token').stat().st_mode & 0o777, 0o600)
            one = local_mac.issue_ticket(root)
            self.assertTrue(local_mac.consume_ticket(root, one))
            self.assertFalse(local_mac.consume_ticket(root, one))
            self.assertFalse(local_mac.consume_ticket(root, "../access-token"))
            old = local_mac.issue_ticket(root)
            os.utime(next((root/"tickets").iterdir()), (0,0))
            self.assertFalse(local_mac.consume_ticket(root, old))
