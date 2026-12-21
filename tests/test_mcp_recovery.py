"""Managed Codex refresh and closed member histories using synthetic local data."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aihub import codex_mcp, local_mac, node, tmux, transcripts

THREAD = "00000000-0000-4000-8000-000000000001"
CHAT = "codex:" + THREAD
META = {"agent": "codex", "conversation": CHAT, "path": "/fixture/log", "cwd": ".", "title": ""}
PANE = {"id": "tmux:%1", "agent": "codex", "pane": "%1", "conversation_alive": True,
        "conversation_state": "idle", "mcp_missing": True, "pin_only": True, "resume_verified": True}


def inventory(i, delegation):
    tools = dict.fromkeys(codex_mcp.required_tools(delegation), {})
    return {"id": i, "result": {"data": [{"name": "aihub", "tools": tools}]}}


class ManagedReload(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.n = local_mac.MacNode.__new__(local_mac.MacNode)
        self.n.name, self.n.presets, self.n._options = "mac", {"codex": "codex"}, {}
        self.n.cfg = {"agent_delegation": True}
        self.n._conversation_open = asyncio.Lock()
        self.enterContext(patch.object(transcripts, "resolve_conversation", return_value=META))
        self.enterContext(patch.object(self.n, "_can_resume", return_value=True))
        self.enterContext(patch.object(node.shutil, "which", return_value="/fixture/codex"))
        self.pane = self.enterContext(patch.object(self.n, "_conversation_pane", return_value=PANE))
        self.kill = self.enterContext(patch.object(tmux, "kill"))
        self.launch = self.enterContext(patch.object(tmux, "launch"))
        self.enterContext(patch.object(tmux, "check_restart"))

    async def test_permissions_menu_never_selects_or_confirms_a_profile(self):
        with patch.object(local_mac.followups, "check_composer", return_value="123"), \
                patch.object(tmux, "capture", return_value="» /permissions"), \
                patch.object(tmux, "run", side_effect=["", "123 off", ""]) as send, patch.object(asyncio, "sleep"):
            await self.n.rpc_codex_permissions(PANE["id"], CHAT)
            self.assertEqual([c.args[3:] for c in send.await_args_list if c.args[0] == "send-keys"],
                             [("-l", "/permissions"), ("Enter",)])
            with self.assertRaises(ValueError):
                await self.n.rpc_codex_permissions("tmux:%55", CHAT)
            self.assertEqual(send.await_count, 3)
        self.kill.assert_not_called()

    async def test_permissions_switch_or_unverified_input_no_enter(self):
        with patch.object(local_mac.followups, "check_composer", return_value="123"), \
                patch.object(tmux, "capture", return_value="» /permissions"), \
                patch.object(tmux, "run", side_effect=["", "987 off"]) as send, patch.object(asyncio, "sleep"):
            with self.assertRaises(ValueError):
                await self.n.rpc_codex_permissions(PANE["id"], CHAT)
            self.assertEqual(send.await_count, 2)
            self.assertFalse(any("Enter" in c.args for c in send.await_args_list))
        self.kill.assert_not_called()

    async def test_reload_only_when_needed_and_verify_thread(self):
        ws = AsyncMock()
        ws.receive_json.side_effect = [{"id": 1, "result": {}}, {"method": "some/event"}, inventory(2, False),
                                       {"id": 3, "result": {}}, inventory(4, True)]
        with patch.object(asyncio, "sleep"):
            self.assertTrue(await codex_mcp._refresh(ws, THREAD, codex_mcp.required_tools(True), reload=True))
        sent = [c.args[0] for c in ws.send_json.await_args_list]
        self.assertEqual([c["method"] for c in sent], ["initialize", "initialized", "mcpServerStatus/list",
                                                       "config/mcpServer/reload", "mcpServerStatus/list"])
        for call in (sent[2], sent[4]):
            self.assertEqual(call["params"]["threadId"], THREAD)
            self.assertEqual(call["params"]["serverName"], "aihub")
        for reload in (False, True):
            ws = AsyncMock()
            ws.receive_json.side_effect = [{"id": 1, "result": {}}, inventory(2, reload)]
            self.assertEqual(await codex_mcp._refresh(ws, THREAD, codex_mcp.required_tools(True), reload=reload),
                             reload)
            self.assertEqual(ws.send_json.await_count, 3)

    async def test_failed_queued_and_successful_reload_all_leave_pane_intact(self):
        for ready in (False, True, ValueError("unverified")):
            with patch.object(codex_mcp, "refresh", side_effect=[ready]) as refresh:
                if ready is True:
                    result = await self.n.rpc_restart_conversation(PANE["id"], CHAT, reload_mcp=True)
                    self.assertEqual(result["session"], PANE["id"])
                else:
                    with self.assertRaises(ValueError):
                        await self.n.rpc_restart_conversation(PANE["id"], CHAT, reload_mcp=True)
                refresh.assert_awaited_once_with(PANE, META, True)
        self.kill.assert_not_awaited()
        self.launch.assert_not_awaited()

    async def test_no_owner_no_control_socket_or_flag_change(self):
        with patch.object(tmux, "codex_server_owner", return_value=None), patch.object(tmux, "run") as run, \
                patch.object(codex_mcp, "_control_socket") as sock:
            with self.assertRaisesRegex(ValueError, "still open"):
                await self.n.rpc_restart_conversation(PANE["id"], CHAT, reload_mcp=True)
            sock.assert_not_called()
            run.assert_not_awaited()
        self.kill.assert_not_awaited()

    async def test_polling_checks_only_marked_changed_logs_without_reload(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        log = folder / "fixture"
        log.write_text("first")
        item = dict(PANE, transcript=str(log))
        with patch.object(node.Node, "rpc_list_sessions", return_value=[item]), \
                patch.object(transcripts, "conversation_from_path", return_value=META), \
                patch.object(codex_mcp, "refresh", side_effect=[False, True]) as check:
            await self.n.rpc_list_sessions()
            await self.n.rpc_list_sessions()
            check.assert_awaited_once_with(PANE, META, True, reload=False)
            self.n._mcp_checked[PANE["id"]] = (str(log), 0)
            await self.n.rpc_list_sessions()
            self.assertNotIn("mcp_missing", item)
            self.assertEqual(check.await_count, 2)

    async def test_read_closed_chat_without_launch_and_refuse_second_writer(self):
        with patch.object(self.n, "rpc_history_read", return_value={"messages": [], "total": 41}) as read:
            page = await self.n.rpc_conversation_history(CHAT, before=24, limit=12)
            read.assert_awaited_once_with(META["path"], before=24, limit=12)
            self.assertEqual(page["session"], {"kind": "tmux", "cwd": ".", "agent": "codex"})
            self.assertEqual((page["state"], page["conversation"], page["total"]), ("changed", CHAT, 41))
        self.pane.assert_not_awaited()
        self.pane.return_value = None
        with patch.object(node, "_codex_writer_closed", return_value=False):
            with self.assertRaisesRegex(ValueError, "still has this chat open"):
                await self.n.rpc_resolve_conversation(CHAT, resume=True)
        self.launch.assert_not_awaited()
