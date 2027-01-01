"""User, task and MCP boundaries tested on a temporary hub with synthetic CLI panes."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from aihub import tasks
from aihub.chat_context import shared_screen, strip_task_notes
from aihub.memory_context import user_turn

if __package__:
    from . import test_isolation as fixtures
else:
    import test_isolation as fixtures


class MemoryIntegration(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.IsolationTest.setUp

    async def rpc(self, method, **kw):
        if method == "resolve_conversation":
            pane = next(p for p in self.live if kw["conversation"].split(":")[1] in p["transcript"])
            return dict(ready=True, running=True, state="idle", session=pane["id"], title="",
                        resumable=False, conversation=kw["conversation"], agent="claude")
        return await fixtures.IsolationTest.rpc(self, method, **kw)

    async def memory(self, method="GET", item="", key="web", **args):
        path = "/api/memories" + ("/" + item if item else "")
        req = make_mocked_request(method, path, app=self.app, headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + key})
        req._read_bytes = json.dumps(args).encode()
        req._match_info = await self.app.router.resolve(req)
        res = await self.hub.auth_mw(req, req.match_info.handler)
        self.assertTrue(200 <= res.status < 300)
        self.assertEqual(res.headers["Cache-Control"], "no-store")
        return json.loads(res.body)

    async def send(self, member, text, **kw):
        req = SimpleNamespace(method="POST", match_info=dict(node="mac", session=member["session"]),
                              query=dict(task_id=self.tid, participant=member["id"]),
                              content_type="application/json", json=AsyncMock(return_value=dict(text=text, **kw)))
        return json.loads((await self.hub.r_send(req)).body)

    async def start(self, **kw):
        return (await self.hub.task_chats.start(self.tid, "mac", "claude", **kw))["participant"]

    async def propose(self, memory, summary="Preview ready"):
        ctx = {"policy": self.hub.calls.policies["regular"]}
        args = dict(id=self.tid, summary=summary, memory=memory)
        reply = await self.hub.mcp_one(dict(id=1, method="tools/call",
                                            params=dict(name="update_task", arguments=args)), ctx)
        result = reply["result"]
        self.assertFalse(result.get("isError"), result)
        saved = json.loads(result["content"][0]["text"])
        self.assertTrue(saved["summary_saved"])
        self.assertEqual(self.hub.tasks.get(self.tid)["summary"], summary)
        self.assertNotIn(memory, self.hub.tasks.locate(self.tid).read_text())
        return saved["memory_proposed"]

    async def test_web_memory_management_is_private_and_separate_from_shared_files(self):
        with self.assertRaises(web.HTTPUnauthorized):
            await self.memory(key="regular")
        with self.assertRaises(ValueError):
            await self.memory("POST", text="Test", project="missing")
        with self.assertRaises(ValueError):
            await self.memory("POST", text="Test", source="agent")
        await self.memory("POST", text="Use short titles", project="demo")
        item, = (await self.memory())["items"]
        self.assertEqual((item["source"], item["status"], item["project"]), ("manual", "active", "demo"))
        await self.memory("PATCH", item["id"], text="Use sentence case", project="")
        edited, = (await self.memory())["items"]
        self.assertEqual((edited["text"], edited["project"]), ("Use sentence case", ""))
        self.assertTrue((await self.memory("DELETE", item["id"]))["ok"])
        self.assertEqual((await self.memory())["items"], [])
        self.assertFalse(list((self.hub.root / "memory").iterdir()))

    async def test_memory_permissions_and_updates_require_web_review(self):
        entry = await self.memory("POST", text="Build assets locally", project="demo",
                                  kind="decision", isolated=True)
        self.assertTrue(entry["isolated"])
        with self.assertRaises(ValueError):
            await self.memory("POST", text="Unknown", isolated="true")
        draft = self.hub.memories.propose("Build in CI", "demo", task=self.tid, replaces=entry["id"])
        with self.assertRaises(web.HTTPUnauthorized):
            await self.memory("PATCH", draft["id"], key="regular", status="active")
        self.assertEqual(self.hub.memories.search("", "demo")[0]["text"], entry["text"])
        changed = await self.memory("PATCH", draft["id"], status="active")
        self.assertEqual((changed["id"], changed["text"], changed["isolated"]),
                         (entry["id"], "Build in CI", False))
        retire = self.hub.memories.propose("", "demo", task=self.tid, replaces=entry["id"], retire=True)
        await self.memory("PATCH", retire["id"], status="active")
        self.assertEqual((await self.memory())["items"], [])

    async def test_artifact_routes_select_and_refresh_without_touching_files(self):
        route = "/api/project-artifacts"
        http = fixtures.IsolationTest.http
        with self.assertRaises(web.HTTPUnauthorized):
            await http(self, route + "/review", {}, key="regular")
        files = [self.project / name for name in ("report-20250103.pdf", "ideas.md", "raw-20251803.pdf")]
        for f in files:
            f.write_text("Example")
        with patch("aihub.artifact_review._classify", AsyncMock(return_value=[1])) as classify:
            self.assertEqual((await http(self, route))["status"], "unreviewed")
            classify.assert_not_awaited()
            self.assertIsNone(self.hub.artifact_review._worker)
            self.assertEqual((await http(self, route + "/review", {}))["status"], "reviewing")
            await self.hub.artifact_review._worker
            result = await http(self, route)
            self.assertEqual(result["total"], 2)
            self.assertEqual(len(result["items"]), 1)
            self.assertIn("report-2025-01-03.pdf", [r["name"] for r in classify.await_args.args[0]])
            classify.return_value = []
            self.assertEqual((await http(self, route + "/review", {}))["status"], "ready")
            self.hub.artifact_review._retry_after = 0  # Simulate the manual review cooldown expiring.
            self.assertEqual((await http(self, route + "/review", {}))["status"], "reviewing")
            await self.hub.artifact_review._worker
            self.assertEqual((await http(self, route))["items"], [])
            self.assertEqual(classify.await_count, 2)
        self.assertTrue(all(f.read_text() == "Example" for f in files))

    async def test_terminal_fallback_drops_wrapped_memory_before_truncation(self):
        screen = "hello\n[AIHub me\n mory] preference\nsecond line"
        self.assertEqual(shared_screen({"screen": screen}, 8), "")
        self.assertEqual(shared_screen({"screen": "normal terminal"}, 8), "terminal")

    async def test_agent_page_respects_task_binding_and_sharing(self):
        member = await self.start()
        turn = await user_turn(self.hub, "mac", "test", session=member["session"])
        self.assertEqual(turn.task["id"], self.tid)
        result = await self.send(member, "记住：今天先提交")
        self.assertEqual(result["memory_status"], "skipped")
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        self.assertIsNone(await user_turn(self.hub, "mac", "test", session=member["session"]))

    async def test_only_the_local_cli_gets_the_memory_proposal_schema(self):
        ctx = {"policy": self.hub.calls.policies["regular"]}
        for caller, enabled in ((ctx, True), (dict(ctx, node="node"), False)):
            result = await self.hub.mcp_one(dict(id=1, method="tools/list"), caller)
            schema = next(x["inputSchema"] for x in result["result"]["tools"] if x["name"] == "update_task")
            self.assertEqual("memory" in schema["properties"], enabled)
            self.assertNotIn("memory", schema.get("required", []))

    async def test_legacy_tool_writes_immediately_without_copying_preferences_to_tasks(self):
        idea = "Review local diagrams before release"
        self.assertTrue(await self.propose(idea))
        proposal, = (await self.memory())["items"]
        self.assertEqual((proposal["status"], proposal["source"], proposal["project"]),
                         ("active", "agent", "demo"))
        member = await self.start()
        await self.send(member, "Review diagrams")
        self.assertNotIn(idea, self.sent[-1]["text"])
        self.assertEqual(self.hub.memories.search("diagrams", "demo")[0]["text"], idea)
        self.assertNotIn(idea, self.hub.tasks.locate(self.tid).read_text())

    async def test_refused_suggestions_do_not_break_task_progress(self):
        self.assertFalse(await self.propose("password" + "=" + "z" * 10))
        idea = "Prefer numbered lists"
        self.assertTrue(await self.propose(idea))
        item, = (await self.memory())["items"]
        await self.memory("DELETE", item["id"])
        self.assertFalse(await self.propose(idea))
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        self.assertFalse(await self.propose("Prefer short diagrams", "Checked the diagram"))
        self.assertEqual((await self.memory())["items"], [])

    async def test_delivered_message_is_remembered_but_never_appended_to_a_chat(self):
        first = await self.start()
        preference = "用中文回复"
        result = await self.send(first, "记住本项目：" + preference)
        self.assertTrue(result["ok"])
        item, = (await self.memory())["items"]
        self.assertEqual((item["text"], item["status"], item["project"]), (preference, "active", "demo"))
        self.assertNotIn(preference, self.hub.tasks.locate(self.tid).read_text())
        tasks.create_project(self.hub.root, "other")
        await self.memory("POST", text="Different workspace language", project="other")
        second = await self.start()
        await self.send(second, "Check the report")
        prompt = self.sent[-1]["text"]
        self.assertNotIn("[AIHub memory]", prompt)
        self.assertNotIn(preference, prompt)
        self.assertNotIn("Different workspace language", prompt)
        self.assertEqual(strip_task_notes(prompt), "Check the report")
        await self.send(second, "Continue")
        self.assertNotIn(preference, self.sent[-1]["text"])
        await self.memory("DELETE", item["id"])
        await self.send(first, "Check the report")
        self.assertNotIn(preference, self.sent[-1]["text"])

    async def test_one_broadcast_saves_only_one_preference(self):
        first, second = await self.start(), await self.start()
        text = "我偏好简洁的中文回答"
        for agent, event, status in ((first, "a", "active"), (second, "a", "active"), (second, "b", "active")):
            req = SimpleNamespace(match_info={"tid": self.tid}, query={},
                                  json=AsyncMock(return_value=dict(participant=agent["id"], text=text,
                                                                   request_id=event * 32)))
            result = json.loads((await self.hub.r_task_chat_message(req)).body)
            self.assertTrue(result["ok"])
            item, = (await self.memory())["items"]
            self.assertEqual(item["status"], status)
        self.assertEqual(len(self.hub.memories.list()), 1)

    async def test_start_with_a_prompt_includes_no_memory(self):
        await self.memory("POST", text="Prefer compact tables", project="demo")
        self.assertTrue(await self.propose("More screenshots"))
        req = SimpleNamespace(match_info={"tid": self.tid},
                              json=AsyncMock(return_value=dict(node="mac", preset="claude", text="Review the report")))
        member = json.loads((await self.hub.r_task_member_start(req)).body)["participant"]
        self.assertNotIn("Prefer compact tables", self.launched[0]["prompt"])
        self.assertNotIn("More screenshots", self.launched[0]["prompt"])
        self.assertNotIn("Prefer compact tables", self.hub.tasks.locate(self.tid).read_text())
        await self.send(member, "Continue")
        self.assertNotIn("Prefer compact tables", self.sent[-1]["text"])

    async def test_unsent_and_unconfirmed_messages_are_not_evidence(self):
        member = await self.start()
        await self.send(member, "记住：默认中文", submit=False)
        self.assertEqual((await self.memory())["items"], [])
        with patch.object(self.hub.task_chats, "dispatch", AsyncMock(return_value={"ok": False})):
            self.assertFalse((await self.send(member, "记住：默认中文"))["ok"])
        self.assertEqual((await self.memory())["items"], [])

    async def test_isolated_and_unshared_chats_neither_receive_nor_contribute_memories(self):
        preference = "Prefer a one-line summary"
        await self.memory("POST", text=preference, project="")
        isolated = await self.start(isolated=True, text="Review")
        await self.send(isolated, "记住：隔离说明")
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        regular = await self.start(text="Review")
        await self.send(regular, "记住：个人草稿")
        self.assertNotIn(preference, str(self.sent))
        self.assertNotIn(preference, str(self.launched))
        self.assertEqual([m["text"] for m in (await self.memory())["items"]], [preference])
