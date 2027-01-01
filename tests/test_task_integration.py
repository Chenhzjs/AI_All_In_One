"""Local summaries, task settings, and the web to node contracts with disposable tasks."""
import asyncio
import io
import json
from pathlib import Path
import shlex
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from aihub import launch_permissions, task_status, tasks, local_mac, node
from aihub.hub import Hub
from aihub.task_chats import _record, TaskChatConflict


class LocalSummary(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project = root / "projects" / "sample"
        self.project.mkdir(parents=True)
        self.store = tasks.Store(root)
        self.t = self.store.create({"title": "Status test", "project": "sample", "status": "in_progress",
                                    "acceptance": [{"text": "Evidence", "state": "pass"}],
                                    "checklist": [{"text": "step"}]})
        self.path = self.store.locate(self.t["id"])

    def test_preserves_manual_edits_and_replaces_only_summary(self):
        raw = self.path.read_text().replace("title:", "custom: keep this\ntitle:")
        self.path.write_text(raw)
        for summary in ("第一次进展。下一步验证。", "Second summary."):
            task_status.save_local(self.project, self.t["id"], summary)
            after = self.path.read_text()
            self.assertIn("custom: keep this", after)
            self.assertEqual(after.count("## Status"), 1)
            self.assertEqual(after.partition("## Acceptance")[2], raw.partition("## Acceptance")[2])
            t = self.store.get(self.t["id"])
            self.assertEqual(t["summary"], summary)
            self.assertTrue(t["summary_at"])
            self.assertEqual(t["status"], "in_progress")

    def test_scope_input_and_symlink_refusal(self):
        tid = self.t["id"]
        raw = self.path.read_bytes()
        for task, summary in [("../T-0001", "x"), (tid, "  "), (tid, "## Acceptance"), (tid, "x"*2001)]:
            with self.assertRaises(ValueError):
                task_status.save_local(self.project, task, summary)
        self.assertEqual(self.path.read_bytes(), raw)
        original = self.path.rename(self.path.with_suffix(".bak"))
        self.path.symlink_to(original)
        with self.assertRaises(ValueError):
            task_status.save_local(self.project, tid, "x")
        self.assertEqual(original.read_bytes(), raw)

    def test_fallback_is_only_offered_for_local_projects(self):
        info = {"local_task_status": True}
        note = task_status.note(self.t, info)
        self.assertEqual(len(note.splitlines()), 1)
        self.assertIn("native aihub MCP tool update_task", note)
        self.assertIn("-I -m aihub.task_status " + self.t["id"], note)
        self.assertNotIn("aihub.task_status", task_status.note(self.t, {}))
        self.assertNotIn("aihub.task_status", task_status.note({**self.t, "project": ""}, info))

    def test_claude_status_distinguishes_a_worker_launch_from_a_save(self):
        note = task_status.note(self.t, {"local_task_status": True}, author="@claude", agent="claude")
        self.assertEqual(len(note.splitlines()), 1)
        self.assertIn('"summary":"@claude …"', note)
        self.assertIn("mcp__aihub__update_task", note)
        self.assertIn("summary_saved", note)
        self.assertIn("only have Agent", note)
        self.assertIn("do not retry", note)
        self.assertIn("delegate around a denial", note)
        self.assertNotIn("worker assignment", task_status.note(self.t, {}, agent="codex"))

    def test_probe_checks_client_filters(self):
        names = ["task_brief", "update_task", "list_linked_chats", "read_linked_chat", "search_codex_history",
                 "search_memory", "get_memory", "propose_memory", "write_memory", "track_artifact", "list_tracked_artifacts"]
        for config in ({"disabled_tools": ["update_task"]}, {"enabled_tools": ["task_brief"]}):
            server = dict(url="http://127.0.0.1:8765/mcp", http_headers={"Authorization": "Bearer test"}, **config)
            with patch.object(local_mac.agent_settings, "mac_mcp_server", return_value=server), \
                    patch("aihub.local_mac.http.client.HTTPConnection") as http:
                reply = io.BytesIO(json.dumps({"result": {"tools": [{"name": n} for n in names]}}).encode())
                reply.status = 200
                http.return_value.getresponse.return_value = reply
                self.assertEqual(local_mac.check_mcp("codex", "test"), 0)

    def test_reconnect_preserves_restrictions(self):
        path = self.project / "config.toml"
        config = '[mcp_servers.aihub]\nurl = "http://127.0.0.1:8765/mcp"\ndisabled_tools = ["update_task"]\n'
        path.write_text(config)
        with patch.object(local_mac.agent_settings, "_codex_config", return_value=path):
            local_mac.agent_settings.connect_mcp("codex", "http://127.0.0.1:8765/mcp", "example")
            self.assertEqual(local_mac.agent_settings.mac_mcp_server("codex")["disabled_tools"], ["update_task"])


class MemberOptions(unittest.IsolatedAsyncioTestCase):
    extended = "claude-example-a[1m]"
    standard = "claude-example-b"

    def setUp(self):
        workspace = self.enterContext(tempfile.TemporaryDirectory())
        self.hub = Hub({"workspace": workspace, "token": "fixture"})
        self.rpc = AsyncMock()
        self.opts = dict(agent="codex", models=["fast-capable", "other"], default_model="fast-capable",
                         model_labels={"fast-capable": "GPT", "other": "Other"},
                         fast_models=["fast-capable"], default_fast=True,
                         efforts_by_model={"fast-capable": ["high"], "other": ["low"]})
        self.claude = dict(agent="claude", models=[self.extended, self.standard], efforts=["high", "max"],
                           model_labels={self.extended: "Example A", self.standard: "Example B"},
                           efforts_by_model={"": ["high"], self.extended: ["high", "max"], self.standard: []})
        info = dict(name="mac", os="macos", tmux=True, presets=["codex", "agy", "claude"],
                    cli_reload_mcp=True, mcp_tools={"codex": 14}, local_task_status=True,
                    agent_options={"codex": self.opts, "agy": {"agent": "agy"}, "claude": self.claude})
        self.conn = self.hub.nodes["mac"] = SimpleNamespace(info=info, ws=SimpleNamespace(closed=False), call=self.rpc)
        self.hub.setup.observe_node(info)
        self.tid = self.hub.tasks.create({"title": "Demo"})["id"]
        self.pane = dict(kind="tmux", node="mac", agent="codex", id="tmux:%1", state="idle",
                         transcript="/test/rollout-date-11111111-2222-4333-8444-555555555555.jsonl")
        self.row = dict(_record(self.tid, self.pane), preset="codex", model="fast-capable", effort="high", fast=False)
        self.hub.tasks.update(self.tid, {}, task_chats=[self.row])
        self.chats = self.hub.task_chats

    def req(self, **body):
        params = dict(node="mac", preset="codex", tid=self.tid, participant=self.row["id"])
        return SimpleNamespace(match_info=params, query={}, json=AsyncMock(return_value=body))

    def resolved(self, **changes):
        data = dict(conversation=self.row["binding"], title="Demo", agent="codex", session="tmux:%9",
                    running=True, ready=True, managed_resume=True, resumable=False, state="idle")
        return {**data, **changes}

    async def test_member_recovery_routes_are_web_only(self):
        app = self.hub.app()
        path = f"/api/tasks/{self.tid}/chats/{self.row['id']}"
        for method, suffix, handler in (("GET", "history", self.hub.r_task_chat_history),
                                        ("POST", "resume", self.hub.r_task_chat_resume)):
            req = make_mocked_request(method, f"{path}/{suffix}")
            route = await app.router.resolve(req)
            self.assertEqual(route.handler, handler)
            with self.assertRaises(web.HTTPUnauthorized):
                await self.hub.auth_mw(req, handler)
        with self.assertRaises(ValueError):
            await self.hub.r_task_chat_resume(self.req(session="tmux:%99"))
        req = self.req()
        for req.query in ({"path": "/private"}, {"before": "-1"}, {"limit": "0"}, {"limit": "201"}):
            with self.assertRaises(ValueError):
                await self.hub.r_task_chat_history(req)
        self.rpc.assert_not_awaited()

    async def test_verified_read_only_member_history(self):
        self.conn.info["member_history"] = True
        self.rpc.return_value = self.resolved(session="", running=False, ready=False, managed_resume=False,
                                              resumable=True, state="absent")
        with patch.object(self.hub, "list_sessions", return_value=[]):
            member, = await self.chats.participants(self.tid)
            self.assertEqual(member["state"], "changed")
            self.assertTrue(member["history_available"] and member["resume_available"])
            self.hub.runner.phase[self.tid] = "running"
            member, = await self.chats.participants(self.tid)
            self.assertTrue(member["history_available"])
            self.assertFalse(member["resume_available"])
        self.rpc.reset_mock()
        page = dict(conversation=self.row["binding"], session=self.pane, state="changed", messages=[],
                    first=8, total=15, has_more=True, screen="do not expose")
        self.rpc.return_value = page
        req = self.req()
        req.query = {"before": "10", "limit": "2"}
        resp = await self.hub.r_task_chat_history(req)
        self.rpc.assert_awaited_once_with("conversation_history", conversation=self.row["binding"], before=10, limit=2)
        self.assertEqual(resp.headers["Cache-Control"], "no-store")
        data = json.loads(resp.body)
        self.assertEqual(data["first"], 8)
        self.assertNotIn("screen", data)
        self.assertNotIn("transcript", data["session"])
        for wrong in (dict(conversation="codex:other"), dict(session=dict(self.pane, agent="agy")), dict(state="idle")):
            self.rpc.return_value = dict(page, **wrong)
            with self.assertRaises(TaskChatConflict):
                await self.hub.r_task_chat_history(req)
        self.assertEqual(self.hub.tasks.get(self.tid)["task_chats"], [self.row])

    async def test_work_is_in_verified_gemini_history_only(self):
        self.conn.info["member_history"] = True
        uid = self.row["binding"].split(":")[1]
        gemini = dict(self.pane, agent="agy", conversation="agy:" + uid,
                      transcript=f"/brain/{uid}/.system_generated/logs/transcript_full.jsonl")
        work = [dict(at=0, count=1, actions=[dict(label="Read file")])]
        for pane in (gemini, self.pane):
            row = _record(self.tid, pane)
            self.hub.tasks.update(self.tid, {}, task_chats=[row])
            self.rpc.return_value = dict(conversation=row["binding"], session=pane, state="changed",
                                         messages=[], gemini_work=work, draft="not history", screen="private")
            saved = await self.chats.history(self.tid, row["id"])
            self.assertEqual(saved.get("gemini_work"), work if pane is gemini else None)
            self.assertNotIn("screen", saved)
            self.assertNotIn("draft", saved)

    async def test_member_recovery_requires_exact_stored_binding(self):
        for row in (self.row, dict(self.row, agent="agy"), dict(self.row, binding="pane:tmux:%1"),
                    dict(self.row, kind="gui"), dict(self.row, binding="codex:../bad"), None):
            self.conn.info["member_history"] = row is not self.row
            self.hub.tasks.update(self.tid, {}, task_chats=[row] if row else [])
            for handler in (self.hub.r_task_chat_history, self.hub.r_task_chat_resume):
                with self.assertRaises(TaskChatConflict):
                    await handler(self.req())
        self.rpc.assert_not_awaited()

    async def test_member_changes_or_reconnect_discard_delayed_results(self):
        self.conn.info["member_history"] = True
        async def delayed(operation, **kw):
            if reconnect:
                self.hub.nodes["mac"] = SimpleNamespace(**vars(self.conn))
            else:
                self.hub.tasks.update(self.tid, {}, task_chats=[])
            if operation == "resolve_conversation":
                return self.resolved()
            return dict(conversation=self.row["binding"], session=self.pane, state="changed", messages=[])
        self.rpc.side_effect = delayed
        for handler in (self.hub.r_task_chat_history, self.hub.r_task_chat_resume):
            for reconnect in (True, False):
                self.hub.nodes["mac"] = self.conn
                self.hub.tasks.update(self.tid, {}, task_chats=[self.row])
                with self.assertRaises(ValueError):
                    await handler(self.req())
                self.assertFalse(self.chats.reserves_task(self.tid))
                self.assertEqual(self.hub.tasks.get(self.tid)["task_chats"], [self.row] if reconnect else [])

    async def test_resume_rejects_busy_unmanaged_or_unverified_members(self):
        self.conn.info["member_history"] = True
        self.hub.runner.phase[self.tid] = "verifying"
        with self.assertRaises(TaskChatConflict):
            await self.hub.r_task_chat_resume(self.req())
        self.hub.runner.phase.clear()
        self.chats._sending["mac", self.row["session"]] = self.tid
        with self.assertRaises(TaskChatConflict):
            await self.hub.r_task_chat_resume(self.req())
        self.chats._sending.clear()
        self.rpc.assert_not_awaited()
        for wrong in (dict(managed_resume=False), dict(ready=False, state="attention"),
                      dict(session="", running=False, ready=False, state="absent"), dict(conversation="codex:other")):
            self.rpc.return_value = self.resolved(**wrong)
            with self.assertRaises(ValueError):
                await self.hub.r_task_chat_resume(self.req())
            self.assertFalse(self.chats.reserves_task(self.tid))
            self.assertEqual(self.hub.tasks.get(self.tid)["task_chats"], [self.row])

    async def test_resume_and_readd_preserve_member_assignee_and_history(self):
        self.conn.info["member_history"] = True
        self.row.update(id="b" * 32, previous_sessions=["tmux:%0"], briefed=True)
        task = self.hub.tasks.get(self.tid)
        task.update(assignee_conversation=self.row["binding"], assignee_node="mac",
                    assignee_session=self.row["session"], task_chats=[self.row])
        self.hub.tasks.save(task)
        self.rpc.return_value = self.resolved()
        with patch.object(self.hub, "list_sessions", return_value=[]):
            result = json.loads((await self.hub.r_task_chat_resume(self.req())).body)
        self.assertEqual(result["participant"]["session"], "tmux:%9")
        self.assertEqual(sum(c.kwargs.get("resume") is True for c in self.rpc.await_args_list), 1)
        self.rpc.return_value = self.resolved(session="tmux:%12", managed_resume=False)
        with patch.object(self.hub, "list_sessions", return_value=[dict(self.pane, id="tmux:%12")]):
            await self.chats.add(self.tid, "mac", "tmux:%12")
        task = self.hub.tasks.get(self.tid)
        self.assertEqual(task["assignee_session"], "tmux:%12")
        self.assertEqual(task["assignee_conversation"], self.row["binding"])
        self.assertEqual(task["task_chats"], [dict(self.row, session="tmux:%12",
                                                   previous_sessions=["tmux:%0", "tmux:%1", "tmux:%9"])])

    async def test_attach_resumed_member_requires_original_chat_without_sending(self):
        pane = dict(self.pane, id="tmux:%12")
        self.rpc.return_value = self.resolved(session=pane["id"])
        with patch.object(self.hub, "list_sessions", return_value=[pane]):
            with self.assertRaisesRegex(TaskChatConflict, "changed conversations"):
                await self.hub.r_task_chat_add(self.req(node="mac", session=pane["id"],
                                                      conversation=self.row["binding"].replace("11111111", "22222222")))
            self.rpc.assert_not_awaited()
            self.assertEqual(self.hub.tasks.get(self.tid)["task_chats"], [self.row])
            result = await self.hub.r_task_chat_add(self.req(node="mac", session=pane["id"],
                                                            conversation=self.row["binding"]))
        self.assertEqual(json.loads(result.body)["participant"]["session"], pane["id"])
        self.assertTrue(all(call.args[0] == "resolve_conversation" and not call.kwargs.get("resume")
                            for call in self.rpc.await_args_list))

    async def test_in_place_mcp_reload_does_not_write_member(self):
        self.rpc.return_value = dict(session=self.row["session"], conversation=self.row["binding"])
        with patch.object(self.chats, "_live", return_value=(self.conn, "idle", self.row["session"])), \
                patch.object(self.chats, "participants", return_value=[]), patch.object(self.hub.tasks, "save") as save:
            await self.hub.r_task_chat_rename(self.req(reload_mcp=True))
        save.assert_not_called()

    def claude_req(self, **body):
        req = self.req(node="mac", preset="claude", **body)
        req.match_info["preset"] = "claude"
        return req

    async def test_claude_defaults_native_model_and_per_model_effort(self):
        self.rpc.return_value = dict(self.pane, agent="claude")
        await self.hub.r_agent_defaults(self.claude_req(model=self.extended, effort="max"))
        await self.hub.r_launch(self.claude_req())
        args = self.rpc.await_args.kwargs
        self.assertEqual((args["model"], args["effort"]), (self.extended, "max"))
        self.assertNotIn("fast", args)
        await self.hub.launch("mac", "claude", model=self.standard)
        self.assertNotIn("effort", self.rpc.await_args.kwargs)
        await self.hub.r_agent_defaults(self.claude_req(model=self.standard))
        self.assertEqual(self.hub.setup.agent_defaults("mac")["claude"], {"model": self.standard, "effort": ""})
        await self.hub.r_agent_defaults(self.claude_req(model="", effort="high"))
        await self.hub.r_launch(self.claude_req())
        self.assertNotIn("model", self.rpc.await_args.kwargs)
        self.assertEqual(self.rpc.await_args.kwargs["effort"], "high")
        await self.hub.r_agent_defaults(self.claude_req(model="", effort=""))
        self.assertNotIn("claude", self.hub.setup.agent_defaults("mac"))

    async def test_claude_invalid_selection_rejected_before_save_launch_or_replacement(self):
        for settings in (dict(model="opus"), dict(model=self.standard, effort="high"),
                         dict(model="", effort="max"), dict(model=self.extended, fast=True)):
            with self.assertRaises(ValueError):
                await self.hub.r_agent_defaults(self.claude_req(**settings))
            with self.assertRaises(ValueError):
                await self.hub.r_launch(self.claude_req(**settings))
            with self.assertRaises(ValueError):
                await self.hub.r_task_member_start(self.claude_req(replace=self.row["id"], **settings))
        self.rpc.assert_not_awaited()
        self.assertNotIn("claude", self.hub.setup.agent_defaults("mac"))

    async def test_claude_member_start_and_restart_use_same_catalog(self):
        self.rpc.return_value = dict(self.pane, id="tmux:%2", agent="claude",
                                     transcript="/test/11111111-2222-4333-8444-555555555555.jsonl")
        with patch.object(self.chats, "participants", return_value=[]):
            await self.hub.r_task_member_start(self.claude_req(model=self.extended, effort="max"))
            args = self.rpc.await_args.kwargs
            self.assertEqual((args["model"], args["effort"]), (self.extended, "max"))
            member = self.hub.tasks.get(self.tid)["task_chats"][-1]
            self.assertEqual((member["model"], member["effort"]), (self.extended, "max"))
            self.rpc.reset_mock()
            self.rpc.return_value = dict(session="tmux:%3", conversation=member["binding"])
            with patch.object(self.chats, "_live", return_value=(self.conn, "idle", member["session"])):
                with self.assertRaises(ValueError):
                    await self.chats.configure(self.tid, member["id"], model=self.standard, effort="max")
                self.rpc.assert_not_awaited()
                await self.chats.configure(self.tid, member["id"], model=self.standard)
        args = self.rpc.await_args.kwargs
        self.assertEqual((args["model"], args["effort"]), (self.standard, ""))
        self.assertNotIn("fast", args)
        after = self.hub.tasks.get(self.tid)["task_chats"][-1]
        self.assertEqual((after["model"], after["effort"]), (self.standard, ""))

    async def test_claude_node_preserves_full_id_and_rechecks_before_stopping(self):
        client = node.Node.__new__(node.Node)
        client.name, client.presets = "mac", {"claude": "/fixture/claude"}
        client._options, client._conversation_open = {"claude": self.claude}, asyncio.Lock()
        chat = self.row["binding"].replace("codex:", "claude:")
        pane = dict(id="tmux:%2", pane="%2", conversation_alive=True, conversation_state="idle")
        meta = dict(conversation=chat, agent="claude", cwd=".", title="Test")
        self.enterContext(patch.object(node.transcripts, "resolve_conversation", return_value=meta))
        self.enterContext(patch.object(node.shutil, "which", return_value="/fixture/claude"))
        self.enterContext(patch.object(client, "_can_resume", return_value=True))
        self.enterContext(patch.object(client, "_conversation_pane", return_value=pane))
        self.enterContext(patch.object(node.tmux, "check_restart"))
        launch = self.enterContext(patch.object(node.tmux, "launch", return_value=pane))
        kill = self.enterContext(patch.object(node.tmux, "kill"))
        resume = self.enterContext(patch.object(client, "_open_conversation", return_value=pane))
        with self.assertRaises(ValueError):
            await client.rpc_launch("claude", cwd=".", model=self.standard, effort="max")
        with self.assertRaises(ValueError):
            await client.rpc_restart_conversation(pane["id"], chat, model=self.standard, effort="max")
        launch.assert_not_awaited()
        kill.assert_not_awaited()
        await client.rpc_launch("claude", cwd=".", model=self.extended, effort="max")
        expected = ["--model", self.extended, "--effort", "max"]
        self.assertEqual(shlex.split(launch.await_args.args[0]), ["/fixture/claude", *expected])
        await client.rpc_restart_conversation(pane["id"], chat, model=self.extended, effort="max")
        self.assertEqual(shlex.split(resume.await_args.args[1]), ["/fixture/claude", "--resume", chat[7:], *expected])

    async def test_legacy_defaults_are_preserved_without_forcing_stale_choices(self):
        self.rpc.return_value = dict(self.pane, agent="claude")
        self.conn.connected_at = 0
        self.hub.setup.set_agent_defaults("mac", "claude", "opus", "max")
        await self.hub.r_launch(self.claude_req())
        self.assertNotIn("model", self.rpc.await_args.kwargs)
        self.assertNotIn("effort", self.rpc.await_args.kwargs)
        effective = json.loads((await self.hub.r_nodes(self.req())).body)[0]["agent_options"]["claude"]
        self.assertEqual((effective["default_model"], effective["default_effort"]), ("", ""))
        self.assertNotIn("default_fast", effective)
        self.assertEqual(self.hub.setup.agent_defaults("mac")["claude"], {"model": "opus", "effort": "max"})
        # Legacy or custom presets can use aliases that aren't in a native picker.
        self.claude.pop("efforts_by_model")
        await self.hub.r_launch(self.claude_req())
        args = self.rpc.await_args.kwargs
        self.assertEqual((args["model"], args["effort"]), ("opus", "max"))
        self.conn.info["agent_options"]["agy"].update(model_labels={"gemini-custom": "Custom"}, efforts=[])
        await self.hub.r_launch(self.req(node="mac", preset="agy", model="gemini-custom-high"))
        self.assertEqual(self.rpc.await_args.kwargs["model"], "gemini-custom-high")
        self.assertNotIn("effort", self.rpc.await_args.kwargs)

    async def test_private_permission_default_and_one_launch_overrides(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.hub.start_permissions = {"codex": launch_permissions.StartPermissions(data, "codex")}
        self.conn.info["codex_start_permissions"] = True
        self.conn.connected_at = 1
        self.assertEqual(self.hub.start_permissions["codex"].value, "")
        await self.hub.r_agent_defaults(self.req(permissions="full"))
        self.assertNotIn("codex", self.hub.setup.agent_defaults("mac"))
        self.assertEqual(self.hub.start_permissions["codex"].path.stat().st_mode & 0o777, 0o600)
        self.hub.start_permissions = {"codex": launch_permissions.StartPermissions(data, "codex")}
        self.assertEqual(json.loads((await self.hub.r_nodes(None)).body)[0]["codex_default_permissions"], "full")
        saved = await self.hub.r_agent_defaults(self.req(fast=False))
        self.assertEqual(json.loads(saved.body)["defaults"]["codex"]["permissions"], "full")
        self.rpc.return_value = self.pane
        await self.hub.r_launch(self.req(node="mac", preset="codex", permissions=""))
        self.assertEqual(self.rpc.await_args.kwargs["permissions"], "")
        with patch.object(self.chats, "participants", return_value=[]):
            await self.hub.r_task_member_start(self.req(node="mac", preset="codex", permissions="ask"))
        self.assertEqual(self.rpc.await_args.kwargs["permissions"], "ask")
        await self.hub.r_launch(self.req(node="mac", preset="codex"))
        self.assertNotIn("permissions", self.rpc.await_args.kwargs)
        self.assertEqual(self.hub.start_permissions["codex"].value, "full")
        await self.hub.r_agent_defaults(self.req(permissions=""))
        self.assertEqual(launch_permissions.StartPermissions(data, "codex").value, "")
        self.assertIs(self.hub.setup.agent_defaults("mac")["codex"]["fast"], False)

    async def test_local_provider_defaults_are_independent_and_persistent(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.hub.start_permissions = {key: launch_permissions.StartPermissions(data, key)
                                      for key in ("codex", "agy", "claude")}
        self.conn.info["permission_presets"] = list(self.hub.start_permissions)
        self.conn.connected_at = 1
        for agent in ("agy", "claude"):
            req = self.req(permissions="full")
            req.match_info["preset"] = agent
            response = await self.hub.r_agent_defaults(req)
            self.assertEqual(json.loads(response.body)["defaults"][agent]["permissions"], "full")
            self.assertEqual(launch_permissions.StartPermissions(data, agent).value, "full")
            self.assertNotIn(agent, self.hub.setup.agent_defaults("mac"))
            self.rpc.return_value = dict(self.pane, agent=agent)
            await self.hub.r_launch(self.req(node="mac", preset=agent, permissions="plan"))
            self.assertEqual(self.rpc.await_args.kwargs["permissions"], "plan")
            self.assertEqual(self.hub.start_permissions[agent].value, "full")
        options = json.loads((await self.hub.r_nodes(None)).body)[0]["start_permissions"]
        self.assertEqual(options["codex"]["default"], "")
        for agent in ("agy", "claude"):
            self.assertEqual(options[agent]["default"], "full")
            self.assertTrue(next(m for m in options[agent]["modes"] if m["id"] == "full")["warn"])
        with self.assertRaises(ValueError):
            await self.hub.r_launch(self.req(node="mac", preset="agy", permissions="ask"))

    async def test_invalid_permissions_never_launch_or_change_default(self):
        with self.assertRaises(ValueError):
            await self.hub.r_agent_defaults(self.req(permissions="full"))
        self.hub.start_permissions = {"codex": launch_permissions.StartPermissions(
            Path(self.enterContext(tempfile.TemporaryDirectory())), "codex")}
        self.conn.info["codex_start_permissions"] = True
        for value in ("unsupported", "auto -c example", False, None, []):
            with self.assertRaises(ValueError):
                await self.hub.r_agent_defaults(self.req(permissions=value))
            with self.assertRaises(ValueError):
                await self.hub.r_launch(self.req(node="mac", preset="codex", permissions=value))
        with self.assertRaises(ValueError):
            await self.hub.r_launch(self.req(node="mac", preset="agy", permissions="full"))
        self.rpc.assert_not_awaited()
        self.assertFalse(self.hub.start_permissions["codex"].path.exists())

    async def test_default_off_launch_override_and_reset(self):
        await self.hub.r_agent_defaults(self.req(fast=False))
        self.assertIs(self.hub.setup.agent_defaults("mac")["codex"]["fast"], False)
        self.rpc.return_value = self.pane
        await self.hub.r_launch(self.req(node="mac", preset="codex"))
        self.assertIs(self.rpc.await_args.kwargs["fast"], False)
        await self.hub.r_launch(self.req(node="mac", preset="codex", fast=True))
        self.assertIs(self.rpc.await_args.kwargs["fast"], True)
        await self.hub.r_agent_defaults(self.req(fast=None))
        self.assertNotIn("codex", self.hub.setup.agent_defaults("mac"))
        await self.hub.r_launch(self.req(node="mac", preset="codex"))
        self.assertNotIn("fast", self.rpc.await_args.kwargs)
        for params in (dict(preset="codex", model="other", fast=True), dict(preset="agy", fast=False),
                       dict(preset="codex", fast="false")):
            with self.assertRaises(ValueError):
                await self.hub.r_launch(self.req(node="mac", **params))

    async def test_start_with_first_message_and_requested_override(self):
        self.rpc.return_value = self.pane
        with patch.object(self.chats, "participants", return_value=[]):
            await self.hub.r_task_member_start(self.req(node="mac", preset="codex", text="Hello", fast=False))
        self.assertIs(self.rpc.await_args.kwargs["fast"], False)
        launch = self.rpc.await_args.kwargs
        self.assertRegex(launch["name"], r"^t-\d+-codex-[a-f0-9]{16}$")
        self.assertTrue(launch["prompt"].startswith(f"[AIHub task {self.tid}] [{launch['name']}]"))
        self.assertIn("[AIHub task status]", self.rpc.await_args.kwargs["prompt"])
        self.assertIs(self.hub.tasks.get(self.tid)["task_chats"][0]["fast"], False)

    async def test_session_picker_requires_matching_node_pane_and_thread(self):
        request = SimpleNamespace(query={})
        for pane in (dict(self.pane, transcript=None), dict(self.pane, node="other"), dict(self.pane, id="tmux:%4"),
                     dict(self.pane, transcript=self.pane["transcript"].replace("11111111", "33333333")), self.pane):
            with patch.object(self.hub, "list_sessions", return_value=[pane, {"node": "other", "error": "offline"}]):
                result = await self.hub.r_sessions(request)
            actual, offline = json.loads(result.body)
            self.assertEqual(actual.get("task_ids", []), [self.tid] if pane is self.pane else [])
            self.assertEqual(list(actual.get("task_identities", {})), actual.get("task_ids", []))
            if pane is self.pane:
                self.assertEqual(actual["task_identities"][self.tid],
                                 dict(handle="@" + self.row["label"].lower(), label=self.row["label"], lead=False, role=""))
            self.assertNotIn("task_ids", offline)
            self.assertNotIn("binding", actual)

    async def test_session_picker_uses_task_handles_including_offline_name_collisions(self):
        other = self.hub.tasks.create({"title": "Second"})["id"]
        self.hub.tasks.update(other, {}, task_chats=[_record(other, self.pane, "Writer")])
        offline = _record(self.tid, dict(self.pane, node="other"), "Code Review")
        self.hub.tasks.update(self.tid, {}, task_chats=[dict(self.row, lead=True), offline],
                              task_chat_labels={self.row["id"]: "Code Review"},
                              task_chat_roles={self.row["id"]: "复核"})
        with patch.object(self.hub, "list_sessions", return_value=[dict(self.pane)]) as sessions:
            actual, = json.loads((await self.hub.r_sessions(self.req())).body)
            sessions.assert_awaited_once_with(None)
            self.rpc.assert_not_awaited()
            with patch.object(self.hub, "resolve_conversation", return_value=self.resolved(session=self.pane["id"])):
                member, inactive = await self.chats.participants(self.tid)
        self.assertEqual(inactive["state"], "offline")
        self.assertEqual((member["handle"], inactive["handle"]), ("@code-review-mac", "@code-review"))
        self.assertEqual(actual["task_identities"], {
            self.tid: dict(handle=member["handle"], label="Code Review", lead=True, role="复核"),
            other: dict(handle="@writer", label="Writer", lead=False, role=""),
        })

    async def test_implicit_assignee_affects_handles_without_creating_a_stored_link(self):
        implicit = dict(self.pane, id="tmux:%2", title="Writer",
                        transcript=self.pane["transcript"].replace("11111111", "33333333"))
        task = self.hub.tasks.get(self.tid)
        task.update(assignee_node="mac", assignee_session=implicit["id"],
                    assignee_conversation=_record(self.tid, implicit)["binding"],
                    task_chats=[dict(self.row, label="Writer Mac"), _record(self.tid, dict(self.pane, node="other"), "Writer")])
        self.hub.tasks.save(task)
        with patch.object(self.hub, "list_sessions", return_value=[dict(self.pane), implicit]):
            actual, assigned = json.loads((await self.hub.r_sessions(self.req())).body)
            with patch.object(self.hub, "resolve_conversation", return_value=self.resolved(session=self.pane["id"])):
                members = await self.chats.participants(self.tid)
        self.assertEqual([m["handle"] for m in members], ["@writer-mac", "@writer-mac-mac", "@writer"])
        self.assertEqual(actual["task_identities"][self.tid]["handle"], members[1]["handle"])
        self.assertNotIn("task_ids", assigned)
        self.assertNotIn("task_identities", assigned)

    async def test_resume_same_assigned_chat_and_reset_speed(self):
        task = self.hub.tasks.get(self.tid)
        task.update(assignee_conversation=self.row["binding"], assignee_node="mac", assignee_session=self.row["session"])
        self.hub.tasks.save(task)
        async def restart(operation, **args):
            self.assertEqual(operation, "restart_conversation")
            self.assertTrue(self.chats.reserves("mac", self.row["session"]))
            self.assertIs(args["fast"], True)  # explicit override removed, CLI default restored on resume
            self.assertEqual(args["effort"], "high")
            return dict(session="tmux:%9", conversation=self.row["binding"])
        self.rpc.side_effect = restart
        with patch.object(self.chats, "_live", return_value=(self.conn, "idle", self.row["session"])), \
                patch.object(self.chats, "participants", return_value=[]):
            await self.hub.r_task_chat_rename(self.req(fast=None))
        t = self.hub.tasks.get(self.tid)
        self.assertNotIn("fast", t["task_chats"][0])
        self.assertFalse(self.chats.reserves_task(self.tid))
        self.assertEqual(t["assignee_session"], "tmux:%9")
        self.assertEqual(t["assignee_conversation"], self.row["binding"])

    async def test_permissions_key_only_opens_a_verified_local_codex_picker(self):
        self.conn.info["codex_command_requests"] = True
        req = self.req(codex_permissions=True)
        req.query = dict(task_id=self.tid, participant=self.row["id"])
        req.match_info.update(session=self.row["session"])
        self.rpc.return_value = {"ok": True}
        with patch.object(self.chats, "_live", return_value=(self.conn, "idle", self.row["session"])):
            await self.hub.r_keys(req)
            self.rpc.assert_awaited_once_with("codex_permissions", session=self.row["session"],
                                             conversation=self.row["binding"])
            self.assertFalse(self.chats.reserves_task(self.tid))
            req.json.return_value.update(keys=["Enter"])
            with self.assertRaises(ValueError):
                await self.hub.r_keys(req)
            self.assertEqual(self.rpc.await_count, 1)

    async def test_command_requests_only_for_one_idle_local_codex(self):
        self.rpc.return_value = dict(session="tmux:%2", conversation=self.row["binding"])
        with patch.object(self.chats, "_live", return_value=(self.conn, "idle", self.row["session"])) as live, \
                patch.object(self.chats, "participants", return_value=[]):
            with self.assertRaises(ValueError):
                await self.hub.r_task_chat_rename(self.req(command_requests=True))
            self.conn.info["codex_command_requests"] = True
            for extra in ({"command_requests": "true"}, {"command_requests": True, "fast": True},
                          {"command_requests": True, "reload_mcp": True}):
                with self.assertRaises(ValueError):
                    await self.hub.r_task_chat_rename(self.req(**extra))
            live.return_value = self.conn, "busy", self.row["session"]
            with self.assertRaises(TaskChatConflict):
                await self.hub.r_task_chat_rename(self.req(command_requests=True))
            self.rpc.assert_not_called()
            live.return_value = self.conn, "idle", self.row["session"]
            await self.hub.r_task_chat_rename(self.req(command_requests=True))
        self.rpc.assert_awaited_once_with("restart_conversation", session="tmux:%1", timeout=60,
                                         conversation=self.row["binding"], command_requests=True, reload_mcp=False)
        current = self.hub.tasks.get(self.tid)["task_chats"][0]
        self.assertTrue(self.chats._public(current, "idle", {})["command_requests"])
        self.assertEqual(current["session"], "tmux:%2")
        self.assertEqual(current["binding"], self.row["binding"])
        self.assertEqual(current["model"], self.row["model"])
        self.assertEqual(current["fast"], self.row["fast"])

    async def test_reload_does_not_change_settings_or_restart_busy_members(self):
        self.rpc.return_value = dict(session="tmux:%2", conversation=self.row["binding"])
        with patch.object(self.chats, "_live", return_value=(self.conn, "busy", self.row["session"])) as live, \
                patch.object(self.chats, "participants", return_value=[]):
            with self.assertRaises(TaskChatConflict):
                await self.hub.r_task_chat_rename(self.req(reload_mcp=True))
            live.return_value = self.conn, "idle", self.row["session"]
            with self.assertRaises(ValueError):
                await self.hub.r_task_chat_rename(self.req(model="other", fast=True, effort="low"))
            with self.assertRaises(ValueError):
                await self.hub.r_task_chat_rename(self.req(reload_mcp=True, fast=False))
            self.rpc.assert_not_called()
            await self.hub.r_task_chat_rename(self.req(reload_mcp=True))
        self.assertTrue(self.rpc.await_args.kwargs["reload_mcp"])
        row, = self.hub.tasks.get(self.tid)["task_chats"]
        self.assertEqual(row, dict(self.row, session="tmux:%2", previous_sessions=["tmux:%1"]))
        self.assertEqual(self.chats._public(row, "idle", {})["previous_sessions"], ["tmux:%1"])

    async def test_reload_only_offered_for_terminals_missing_verified_configuration(self):
        with patch.object(self.chats, "_live", return_value=(self.conn, "idle", self.row["session"])), \
                patch.object(self.hub, "list_sessions", return_value=[self.pane]):
            for missing, count in [(False, 14), (True, 0), (True, 14), (False, 14)]:
                self.pane["mcp_missing"] = missing
                self.conn.info["mcp_tools"]["codex"] = count
                member, = await self.chats.participants(self.tid)
                self.assertEqual(member.get("mcp_reload_needed", False), missing and count > 0)

    async def test_only_recover_a_lost_reply_for_the_same_managed_chat(self):
        self.rpc.side_effect = TimeoutError("lost restart reply")
        target = dict(session="tmux:%3", conversation=self.row["binding"], ready=True, managed_resume=True)
        with patch.object(self.chats, "_live", return_value=(self.conn, "idle", self.row["session"])), \
                patch.object(self.chats, "participants", return_value=[]), \
                patch.object(self.hub, "resolve_conversation") as lookup:
            for wrong in (dict(managed_resume=False), dict(ready=False), dict(session=self.row["session"]),
                          dict(conversation="codex:other")):
                lookup.return_value = dict(target, **wrong)
                with self.assertRaises((TimeoutError, TaskChatConflict)):
                    await self.chats.configure(self.tid, self.row["id"], reload_mcp=True)
                self.assertEqual(self.hub.tasks.get(self.tid)["task_chats"], [self.row])
            lookup.return_value = target
            await self.chats.configure(self.tid, self.row["id"], reload_mcp=True)
            lookup.assert_awaited_with("mac", self.row["binding"])
        row, = self.hub.tasks.get(self.tid)["task_chats"]
        self.assertEqual(row, dict(self.row, session="tmux:%3", previous_sessions=["tmux:%1"]))
        self.assertFalse(self.chats.reserves_task(self.tid))

    async def test_delayed_restart_cannot_restore_a_removed_member(self):
        async def restart(*args, **kwargs):
            self.hub.tasks.update(self.tid, {}, task_chats=[])
            return dict(session="tmux:%3", conversation=self.row["binding"])
        self.rpc.side_effect = restart
        with patch.object(self.chats, "_live", return_value=(self.conn, "idle", self.row["session"])):
            with self.assertRaises(TaskChatConflict):
                await self.chats.configure(self.tid, self.row["id"], reload_mcp=True)
        self.assertFalse(self.hub.tasks.get(self.tid)["task_chats"])
