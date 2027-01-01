"""Disposable MacHub with stub terminals and no user data or live model requests."""
import json
from pathlib import Path
import shlex
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from aihub import tasks, tmux, transcripts
from aihub.collaboration import Collaboration
from aihub.isolation import Isolation, check_message, organize
from aihub.local_mac import MacHub, MacNode, local_mcp


class IsolationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = dict(workspace=str(self.data / "workspace"), token="web", mcp=local_mcp("regular", {}))
        self.hub = MacHub(self.cfg, self.data)
        self.app = self.hub.app()
        self.iso = self.hub.isolation
        tasks.create_project(self.hub.root, "demo")
        self.project = self.hub.root / "projects/demo"
        self.file = self.project / "sample.py"
        self.file.write_text("private = 1\nresult = 2\n")
        self.tid = self.hub.tasks.create(dict(title="Unreleased overview", project="demo"))["id"]
        self.sent, self.launched, self.live = [], [], []
        self.node = self.hub.nodes["mac"] = SimpleNamespace(
            info=dict(workspace=str(self.hub.root), tmux=True, presets=["claude"], member_history=True,
                      claude_isolation=True, agent_options={"claude": {"agent": "claude"}}),
            ws=SimpleNamespace(closed=False), call=self.rpc)

    async def rpc(self, method, **kw):
        if method == "launch":
            self.launched.append(kw)
            pane = dict(id=f"tmux:%{len(self.launched)}", agent="claude", kind="tmux", is_agent=True,
                        state="idle", name="demo", transcript=f"/mock/{uuid4()}.jsonl", cwd=kw["cwd"])
            self.live.append(pane)
            return dict(pane)
        if method == "list_sessions":
            return [dict(pane) for pane in self.live]
        if method == "resolve_conversation":
            return dict(ready=True, running=True, state="idle", session=self.live[0]["id"], title="", resumable=False,
                        conversation=kw["conversation"], agent="claude")
        if method == "read":
            return {"session": dict(self.live[0]), "messages": []}
        if method in ("send", "relay_send"):
            self.sent.append(kw)
            return {"ok": True}
        self.fail(method)

    async def http(self, path, body=None, key="web"):
        req = make_mocked_request("POST" if body is not None else "GET", path, app=self.app, headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + key})
        req._read_bytes = json.dumps(body).encode()
        req._match_info = await self.app.router.resolve(req)
        response = await self.hub.auth_mw(req, req.match_info.handler)
        return json.loads(response.body)

    def token(self, sid):
        config = json.loads((self.iso.base / sid / "mcp.json").read_text())
        self.assertEqual(list(config["mcpServers"]), ["isolated"])
        return config["mcpServers"]["isolated"]["headers"]["Authorization"].split()[1]

    async def start(self, standalone=False):
        body = dict(node="mac", preset="claude", isolated=True)
        if standalone:
            res = await self.http("/api/launch", dict(body, project="demo", prompt="Review the file"))
            sid = res["isolation_id"]
        else:
            await self.hub.task_chats.start(self.tid, **body, text="Review the file")
            self.member = self.hub.tasks.get(self.tid)["task_chats"][0]
            sid = self.member["isolation_id"]
        self.sid = sid
        self.path = "/api/isolation/" + sid
        self.mcp = "/isolated-mcp/" + sid
        self.secret = self.token(sid)
        return sid

    async def tool(self, name, error=False, **args):
        res = await self.http(self.mcp, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                        "params": {"name": name, "arguments": args}}, self.secret)
        self.assertEqual(bool(res["result"].get("isError")), error, res)
        if not error:
            return json.loads(res["result"]["content"][0]["text"])

    async def test_project_approval_and_integrate(self):
        await self.start()
        self.assertNotIn("Unreleased", str(self.launched))
        self.assertNotIn("projects/demo", str(self.launched))
        self.assertNotIn(self.secret, str(self.launched))
        self.assertNotIn("read_member", str(self.launched))
        self.assertIn("Review the file", self.launched[0]["prompt"])
        await self.tool("read_file", True, path="sample.py")
        res = await self.tool("request_files", paths=["sample.py"])
        await self.tool("read_file", True, path="sample.py")
        self.assertNotIn("private", str(res))
        self.assertEqual((await self.hub.list_sessions())[0]["isolation_pending"], 1)
        member = (await self.hub.task_chats.participants(self.tid))[0]
        self.assertEqual(member["isolation_pending"], 1)
        self.assertEqual((await self.hub.read("mac", "tmux:%1"))["session"]["isolation_id"], self.sid)
        route = self.path + "/reviews/" + res["reviews"][0]["id"]
        review = await self.http(route)
        self.assertEqual(review["original"], self.file.read_text())
        with self.assertRaises(ValueError):
            await self.http(route, dict(action="approve", revision="stale"))
        with patch("aihub.isolation.organize", new=AsyncMock(return_value={"content": "result = 2\n"})):
            draft = await self.http(route + "/prepare", dict(revision=review["revision"]))
        await self.tool("read_file", True, path="sample.py")
        await self.http(route, dict(action="approve", revision=review["revision"], content=draft["content"]))
        self.assertEqual((await self.tool("read_file", path="sample.py"))["content"], "result = 2\n")
        await self.tool("write_file", path="sample.py", content="result = 3\n")
        submitted = await self.tool("submit_files", paths=["sample.py"])
        self.assertEqual(self.file.read_text(), "private = 1\nresult = 2\n")
        route = self.path + "/reviews/" + submitted["reviews"][-1]["id"]
        review = await self.http(route)
        self.assertIn("result = 3", review["diff"])
        await self.http(route, dict(action="approve", revision=review["revision"]))
        self.assertEqual(self.file.read_text(), "private = 1\nresult = 3\n")

    async def test_auth_and_conversation_boundaries(self):
        await self.start(True)
        for key in ("web", "regular", "wrong"):
            with self.assertRaises(web.HTTPUnauthorized):
                await self.http(self.mcp, {}, key=key)
        for path in (self.path, "/api/tasks", "/mcp"):
            with self.assertRaises(web.HTTPUnauthorized):
                await self.http(path, {} if path == "/mcp" else None, self.secret)
        res = await self.http(self.mcp, {"method": "tools/list", "id": 1}, self.secret)
        self.assertEqual({t["name"] for t in res["result"]["tools"]},
                         {"request_files", "list_files", "read_file", "write_file", "submit_files", "run_checks",
                          "search_memory", "get_memory"})
        for name in ("ask_agent", "read_member", "handoff", "Bash", "update_task", "propose_memory"):
            await self.tool(name, True)
        await self.tool("write_file", path="created.txt", content="new text")
        previous = self.secret
        await self.start(True)
        with self.assertRaises(web.HTTPUnauthorized):
            await self.http(self.mcp, {}, previous)
        await self.tool("read_file", True, path="created.txt")
        self.live[1]["transcript"] = f"/mock/{uuid4()}.jsonl"
        await self.tool("list_files", True)

    async def test_memory_requires_user_grant_and_matching_project(self):
        store = self.hub.memories
        shared = store.create("Always review the summary", isolated=True)
        local = store.create("Keep ExampleBuffer small", "demo", kind="constraint", isolated=True)
        other = store.create("Other project", "another", isolated=True)
        code = store.create("def sample(): pass", "demo", isolated=True)
        pending = store.create("Not approved yet", "demo", source="agent", pending=True)
        private = [store.create("Not shared " + str(i), "demo") for i in range(10)]
        before = store.path.read_bytes()
        await self.start()
        self.assertNotIn("ExampleBuffer", str(self.launched))
        hits = (await self.tool("search_memory", query=""))["items"]
        self.assertEqual({x["id"] for x in hits}, {shared["id"], local["id"]})
        self.assertEqual(await self.tool("get_memory", id=shared["id"]),
                         dict(id=shared["id"], kind="preference", text=shared["text"], scope="global"))
        project = await self.tool("get_memory", id=local["id"])
        self.assertEqual(set(project), {"id", "kind", "scope", "text"})
        self.assertEqual((project["kind"], project["scope"]), ("constraint", "project"))
        self.assertRegex(project["text"], "^Keep AihX[0-9a-f]{16}Z small$")
        alias = project["text"].split()[1]
        self.assertEqual(await self.tool("search_memory", query=alias), {"items": [project]})
        for query in ("ExampleBuffer", "another", "approved", "shared"):
            self.assertEqual(await self.tool("search_memory", query=query), {"items": []})
        for item in (other, pending, private[0], code):
            await self.tool("get_memory", True, id=item["id"])
        await self.tool("get_memory", True, id=other["id"], project="another")
        await self.tool("search_memory", True, query="", isolated=False)
        for invalid in (None, 12, "AihX" + "0" * 16 + "Z", "x" * 2001, "bad\nquery"):
            await self.tool("search_memory", True, query=invalid)
        self.assertEqual(store.path.read_bytes(), before)

    async def test_memory_scope_and_revocation_are_checked_on_every_read(self):
        store = self.hub.memories
        item = store.create("Use the project checklist", "demo", isolated=True)
        await self.start()
        await self.tool("get_memory", id=item["id"])
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        await self.tool("search_memory", True, query="")
        await self.tool("get_memory", True, id=item["id"])
        self.hub.tasks.update(self.tid, {"context_sharing": "on"})
        self.assertEqual(len((await self.tool("search_memory", query=""))["items"]), 1)
        store.update(item["id"], isolated=False)
        self.assertEqual(await self.tool("search_memory", query=""), {"items": []})
        await self.tool("get_memory", True, id=item["id"])
        store.update(item["id"], isolated=True)
        self.live[0]["transcript"] = f"/mock/{uuid4()}.jsonl"
        await self.tool("get_memory", True, id=item["id"])

    async def test_memory_cannot_follow_a_replaced_project_directory(self):
        item = self.hub.memories.create("Keep the checklist short", "demo", isolated=True)
        await self.start(True)
        self.project.rename(self.project.with_name("previous"))
        self.project.mkdir()
        await self.tool("search_memory", True, query="")
        await self.tool("get_memory", True, id=item["id"])

    async def test_memory_aliases_are_scoped_to_their_isolated_session(self):
        item = self.hub.memories.create("Keep ExampleBuffer small", "demo", isolated=True)
        await self.start(True)
        first = await self.tool("get_memory", id=item["id"])
        alias = first["text"].split()[1]
        await self.start(True)
        await self.tool("search_memory", True, query=alias)
        self.assertEqual(await self.tool("get_memory", id=item["id"]), first)
        self.assertEqual(await self.tool("search_memory", query=alias), {"items": [first]})

    async def test_reload_notify_and_revocation(self):
        await self.start()
        res = await self.tool("request_files", paths=["sample.py", "unknown.file"])
        first, last = (self.path + "/reviews/" + r["id"] for r in res["reviews"])
        await self.http(first, {"action": "deny"})
        await self.iso._notify(self.iso.sessions[self.sid])
        self.assertFalse(self.sent)
        await self.http(last, {"action": "deny"})
        restored = Isolation(self.hub, self.data, self.iso.url)
        state = restored.sessions[self.sid]
        self.live[0]["state"] = "busy"
        await restored._notify(state)
        self.assertFalse(self.sent)
        self.live[0]["state"] = "idle"
        await restored._notify(state)
        self.assertEqual(self.sent[0]["conversation"], self.member["binding"])
        self.assertEqual(state["delivery"], "sent")
        self.assertNotIn("sample", self.sent[0]["text"])
        self.assertNotIn("notify", state)
        self.assertEqual(restored.badge(self.sid)["isolation_pending"], 0)
        await self.hub.task_chats.remove(self.tid, self.member["id"])
        with self.assertRaises(web.HTTPUnauthorized):
            await self.http(self.mcp, {}, self.secret)

    async def test_no_standard_context_restart_or_attachment(self):
        await self.start()
        chats = self.hub.task_chats
        member = self.member["id"]
        await chats.send(self.tid, member, "Continue")
        self.assertEqual(self.sent[0]["text"], "Continue")
        for action in (chats.configure(self.tid, member, reload_mcp=True), chats.resume(self.tid, member),
                       chats.start(self.tid, "mac", "claude", replace=member),
                       chats.send(self.tid, member, "Review", context="chat"),
                       self.hub.send("mac", "tmux:%1", "test", files=[{"rel": "leak"}]),
                       self.hub.handoff("mac", "tmux:%1", "mac", "tmux:%9"),
                       self.hub.assign(self.tid, "mac", "tmux:%1"),
                       self.hub.launch("mac", "claude", project="../demo", isolated=True),
                       self.hub.launch("mac", "codex", project="demo", isolated=True),
                       self.hub.launch("mac", "claude", project="demo", isolated="yes")):
            with self.assertRaises(ValueError):
                await action
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.launched), 1)
        for message in ("!/bin/sh", "@../../text", "/resume", "~~~js\nhello\n~~~", "def hello():\n    pass"):
            with self.assertRaises(ValueError):
                check_message(message)

    async def test_file_reservation_and_stale_decision(self):
        await self.start()
        self.hub.collaboration = Collaboration(self.hub, self.data)
        task = self.hub.tasks.get(self.tid)
        owner = {"id": "other", "handle": "@other"}
        claims = self.hub.collaboration.claims
        await self.tool("write_file", path="new.py", content="value = 1\n")
        res = await self.tool("submit_files", paths=["new.py"])
        route = self.path + "/reviews/" + res["reviews"][0]["id"]
        review = await self.http(route)
        approval = dict(action="approve", revision=review["revision"])
        claims.change(task, owner, "claim", ["new.py"])
        with self.assertRaisesRegex(ValueError, "reserved"):
            await self.http(route, approval)
        self.assertFalse((self.project / "new.py").exists())
        claims.change(task, owner, "release", ["new.py"])
        (self.project / "new.py").write_text("other = True\n")
        with self.assertRaisesRegex(ValueError, "conflicts"):
            await self.http(route, approval)
        self.assertEqual((self.project / "new.py").read_text(), "other = True\n")
        self.assertEqual((await self.http(self.path))["notification"], "waiting")

    async def test_blank_start_uses_only_its_launch_pin(self):
        await self.hub.task_chats.start(self.tid, "mac", "claude", isolated=True)
        self.assertEqual(self.launched[0]["prompt"], "")
        node = object.__new__(MacNode)
        node.cfg = self.cfg
        pane = dict(self.live[0], conversation_alive=True, conversation_state="idle")
        thread = Path(pane["transcript"]).stem
        pane["transcript"] = str(self.data / (thread + ".jsonl"))
        with patch.object(transcripts, "resolve_conversation", side_effect=ValueError("no log")), \
                patch.object(transcripts, "claude_project_dir", return_value=self.data), \
                patch.object(tmux, "list_panes", new=AsyncMock(return_value=[pane])):
            res = await node.rpc_resolve_conversation("claude:" + thread)
            self.assertTrue(res["ready"])
            self.assertFalse(res["resumable"])
            with self.assertRaises(ValueError):
                await node.rpc_resolve_conversation("claude:" + str(uuid4()))
            pane["conversation_alive"] = False
            with self.assertRaises(ValueError):
                await node.rpc_resolve_conversation("claude:" + thread)
        self.iso.decorate("mac", dict(self.live[0], cwd=str(self.project)))
        self.assertIsNone(self.iso.identify("mac", pane["id"]))

    async def test_native_preset(self):
        sid = await self.start(True)
        node = object.__new__(MacNode)
        node.name, node._options = "mac", {"claude": {"agent": "claude"}}
        node.cfg = dict(self.cfg, claude_binary="fixture", claude_mcp_file=self.data / "adapter/mcp.json",
                        claude_isolation_flag="--example-mode")
        node.presets = {"claude": "claude --mcp-config /unused"}
        node.start_permissions = self.hub.start_permissions
        node.start_permissions["claude"].save("full")
        cwd = self.launched[0]["cwd"]
        with patch.object(tmux, "launch", new=AsyncMock(return_value={})) as launch:
            with self.assertRaises(ValueError):
                await node.rpc_launch("claude", cwd, isolation_id=sid, permissions="full")
            with self.assertRaises(ValueError):
                await self.hub.launch("mac", "claude", isolated=True, project="demo", permissions="full")
            launch.assert_not_awaited()
            await node.rpc_launch("claude", cwd, isolation_id=sid, model="sonnet", effort="high")
            args = shlex.split(launch.await_args.args[0])
            self.assertNotIn("--permission-mode", args)
            self.assertNotIn("bypassPermissions", args)
            self.assertEqual(args[args.index("--tools") + 1], "")
            self.assertEqual(args[args.index("--mcp-config") + 1], str(self.iso.base / sid / "mcp.json"))
            self.assertNotIn("/unused", args)
            self.assertNotIn(self.secret, str(args))
            self.assertIn("--example-mode", args)
            self.assertIn("--strict-mcp-config", args)
            self.assertIn("--disable-slash-commands", args)
            self.assertFalse(node._can_resume({"cwd": cwd}, "claude"))
            with self.assertRaises(ValueError):
                await node.rpc_launch("claude", cwd)
            with self.assertRaises(ValueError):
                await node.rpc_launch("claude", str(self.project), isolation_id=sid)
            await node.rpc_launch("claude", str(self.project))
            self.assertEqual(launch.await_args.args[0], node.presets["claude"] + " --permission-mode bypassPermissions")
            launch.reset_mock()
            node.cfg.pop("claude_isolation_flag")
            with self.assertRaises(ValueError):
                await node.rpc_launch("claude", cwd, isolation_id=sid)
            launch.assert_not_awaited()

    async def test_organizer_model_has_no_project_cwd_or_persistent_session(self):
        async def stub(*args, **kwargs):
            self.assertNotIn("private", str(args))
            self.assertIn("--ephemeral", args)
            self.assertIn("--ignore-user-config", args)
            self.assertNotIn("AIHUB_TOKEN", kwargs["env"])
            self.assertFalse(Path(kwargs["cwd"]).is_relative_to(self.hub.root))
            output = Path(args[args.index("--output-last-message") + 1])
            output.write_text(json.dumps({"content": "result = 2\n", "note": "Only one line"}))
            return SimpleNamespace(returncode=0, communicate=AsyncMock())

        review = dict(original=self.file.read_text(), path="sample.py", kind="request", revision="first")
        with patch("aihub.isolation.shutil.which", return_value="/mock/codex"), \
                patch("aihub.isolation.asyncio.create_subprocess_exec", new=stub):
            self.assertEqual((await organize(review, "one line"))["revision"], "first")
