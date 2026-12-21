"""MCP delegation on a disposable Mac hub. Agent terminals are simulated."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aihub import tmux
from aihub.local_mac import MacHub, local_mcp


class Delegation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cfg = {"workspace": str(root / "workspace"), "token": "web",
               "mcp": local_mcp("cli", {"agent_delegation": True})}
        self.hub = MacHub(cfg, root)
        self.hub.nodes["mac"] = SimpleNamespace(info={"workspace": str(self.hub.root)})
        self.ctx = {"policy": self.hub.calls.policies["cli"]}
        self.hub.read = AsyncMock(return_value={"state": "idle", "session": {"agent": "codex"}})
        self.hub.send = AsyncMock(return_value={"ok": True})
        self.hub.launch = AsyncMock(return_value={"id": "new", "agent": "claude"})

    async def invoke(self, name, **args):
        request = {"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
        return (await self.hub.mcp_one(request, self.ctx))["result"]

    async def test_permissions_are_local_and_explicit(self):
        for settings in ({}, {"agent_delegation": False}, {"agent_delegation": "false"}):
            self.assertEqual(local_mcp("cli", settings)["tokens"][0]["allow"], ["read", "tasks"])
        result = await self.hub.mcp_one({"id": 1, "method": "tools/list"}, self.ctx)
        names = {t["name"] for t in result["result"]["tools"]}
        self.assertLessEqual({"ask_agent", "start_agent", "assign_task", "verify_task", "handoff"}, names)
        denied = await self.invoke("handoff", src_node="mac", src_session="leader", dst_node="remote",
                                   preset="claude")
        self.assertTrue(denied["isError"])
        self.hub.read.assert_not_awaited()
        sent = await self.invoke("ask_agent", node="mac", session="worker", text="notify", wait=False)
        self.assertFalse(sent.get("isError"))
        self.hub.send.assert_awaited_once_with("mac", "worker", "notify")

    async def test_compact_call_preserves_user_requirements_and_routing(self):
        text = "核对这份说明。\n" + "必须保留的用户要求。\n" * 60 + "不要写文件或联网。"
        with patch.object(self.hub.calls, "wait", AsyncMock(return_value={"status": "done", "reply": "done"})):
            result = await self.invoke("ask_agent", node="mac", session="worker", text=text)
        cid = json.loads(result["content"][0]["text"])["call_id"]
        header, body = self.hub.send.await_args.args[2].split("\n\n", 1)
        self.assertEqual(text, body)
        self.assertTrue(header.startswith(f"[AIHub call {cid} "))
        self.assertIn(f'call_id="{cid}"', header)
        self.assertIn("最终答复自动回传", header)
        self.assertLess(len(header), 120)

    async def test_nested_call_and_loop_protection(self):
        async def wait(node, session, marker, timeout, **kw):
            cid = marker.split()[2]
            if session == "new":
                child = await self.invoke("ask_agent", node="mac", session="worker", text="check", call_id=cid)
                self.assertEqual(json.loads(child["content"][0]["text"])["reply"], "checked")
            else:
                back = await self.invoke("ask_agent", node="mac", session="new", text="loop", call_id=cid)
                self.assertIn("loop", back["content"][0]["text"])
            return {"status": "done", "reply": "checked"}

        with patch.object(self.hub.calls, "wait", wait):
            result = await self.invoke("ask_agent", node="mac", preset="claude", text="review")
        self.assertEqual(json.loads(result["content"][0]["text"])["status"], "done")
        self.assertIn("depth 2/3", self.hub.send.await_args.args[2])
        self.assertFalse(self.hub.calls.active)

    async def test_same_second_handoffs_and_terminal_names(self):
        with patch("time.strftime", return_value="20261217-010203"):
            for note in ("first", "second"):
                result = await self.invoke("handoff", src_node="mac", src_session="leader", dst_node="mac",
                                           preset="claude", note=note)
                self.assertFalse(result.get("isError"), result)
            self.assertEqual({h["note"] for h in self.hub.handoff_list()}, {"first", "second"})
            with patch.object(tmux, "run", return_value="%7") as run, patch.object(tmux, "pane_info"):
                for _ in range(2):
                    await tmux.launch("claude", str(self.hub.root))
                names = [c.args[c.args.index("-s") + 1] for c in run.await_args_list if c.args[0] == "new-session"]
                self.assertEqual(len(set(names)), 2)
