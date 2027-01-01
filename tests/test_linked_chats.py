"""Private Mac history links, search scope and CLI configuration. Fake user files only."""
import asyncio
import json
import io
import os
from types import SimpleNamespace
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from aihub import agent_settings as settings, codex_history
from aihub.local_mac import MacHub, check_mcp, secret

UID = "01234567-89ab-4def-8123-456789abcdef"
URL = "http://127.0.0.1:8765/mcp"


class Links(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict("os.environ", {"CODEX_HOME": str(self.root)}))
        path = self.root / "sessions/2026/01/01"
        path.mkdir(parents=True)
        (self.root / "session_index.jsonl").write_text(json.dumps({"id": UID, "thread_name": "Demo UI Bot"}) + "\n")
        self.rollout = path / f"rollout-date-{UID}.jsonl"
        self.rollout.write_text("".join(json.dumps(r) + "\n" for r in [
            dict(type="session_meta", payload=dict(source="vscode", originator="Codex Desktop", id=UID)),
            dict(type="response_item", payload=dict(type="message", role="assistant",
                 phase="final_answer", content=[dict(type="output_text", text="Research plan")]))]))
        self.cfg = {"workspace": str(self.root / "workspace"), "token": secret(self.root),
                    "mcp": {"tokens": [{"name": "cli", "token": secret(self.root, "mcp-token"),
                                        "allow": ["read", "tasks"], "nodes": ["mac"]}]}}
        self.hub = MacHub(self.cfg, self.root)
        self.links = self.hub.linked_chats
        self.tid = self.hub.tasks.create({"title": "test"})["id"]
        self.ctx = {"policy": self.hub.calls.policies[secret(self.root, "mcp-token")]}

    async def tool(self, name, **fields):
        args = {"id": self.tid, **fields}
        request = {"method": "tools/call", "id": 1, "params": {"name": name, "arguments": args}}
        result = (await self.hub.mcp_one(request, self.ctx))["result"]
        if result.get("isError"):
            return None
        return json.loads(result["content"][0]["text"])

    async def test_browse_is_web_only_and_does_not_link_or_grant_access(self):
        req = SimpleNamespace(match_info={"tid": self.tid}, query={})
        self.assertEqual(json.loads((await self.links.list_http(req)).body), {"items": []})
        req.query["all"] = "1"
        response = await self.links.list_http(req)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        data = json.loads(response.body)
        self.assertEqual([r["id"] for r in data["available"]], [UID])
        self.assertEqual(data["items"], [])
        self.assertNotIn("Research plan", response.text)
        self.assertEqual(await self.tool("list_linked_chats", all=True), {"items": []})
        self.assertIsNone(await self.tool("read_linked_chat", chat_id=UID))
        self.assertIsNone(await self.tool("search_codex_history", query="Demo"))
        self.links.user_request(self.tid, "请搜索历史会话里的 Demo")
        self.assertIsNone(await self.tool("search_codex_history", query=""))

    async def test_grants_survive_restart_and_are_revocable(self):
        self.assertIsNone(await self.tool("read_linked_chat", chat_id=UID))
        for _ in range(2):
            self.assertEqual(len(await self.links.link(self.tid, UID)), 1)
        self.assertNotIn("Research plan", self.links.file.read_text())
        self.assertEqual(self.links.file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(MacHub(self.cfg, self.root).linked_chats.items(self.tid)[0]["id"], UID)
        self.assertEqual((await self.tool("task_brief"))["linked_chats"][0]["id"], UID)
        self.assertEqual((await self.tool("read_linked_chat", chat_id=UID))["messages"][0]["text"], "Research plan")
        other = self.hub.tasks.create({"title": "elsewhere"})["id"]
        self.assertIsNone(await self.tool("read_linked_chat", id=other, chat_id=UID))
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        self.assertIsNone(await self.tool("read_linked_chat", chat_id=UID))
        self.assertIsNone(await self.tool("list_linked_chats"))
        self.assertEqual(len(self.links.items(self.tid)), 1)
        self.hub.tasks.update(self.tid, {"context_sharing": "on"})
        self.links.unlink(self.tid, UID)
        self.assertIsNone(await self.tool("read_linked_chat", chat_id=UID))

    async def test_workspace_dir_only_on_linked_browser_read(self):
        req = SimpleNamespace(match_info={"tid": self.tid, "uid": UID}, query={})
        workspace = self.hub.root
        project = workspace / "projects" / "新闻"
        project.mkdir()
        outside = workspace / "outside"
        outside.symlink_to(self.root, target_is_directory=True)
        header, message = self.rollout.read_text().splitlines()
        meta = json.loads(header)
        await self.links.link(self.tid, UID)
        for cwd, expected in [(project, "projects/新闻"), (workspace, ""), (self.root, None),
                              (outside, None), (workspace / "missing", None), ("projects/新闻", None)]:
            with self.subTest(cwd=cwd):
                meta["payload"]["cwd"] = str(cwd)
                self.rollout.write_text(json.dumps(meta) + "\n" + message + "\n")
                response = await self.links.read_http(req)
                self.assertNotIn(str(self.root), response.text)
                page = json.loads(response.body)
                if expected is None:
                    self.assertNotIn("workspace_dir", page)
                else:
                    self.assertEqual(page.pop("workspace_dir"), expected)
                self.assertEqual(page, await self.tool("read_linked_chat", chat_id=UID))
        self.links.unlink(self.tid, UID)
        with self.assertRaises(ValueError):
            await self.links.read_http(req)

    async def test_continuation_must_agree_on_workspace_dir(self):
        req = SimpleNamespace(match_info={"tid": self.tid, "uid": UID}, query={})
        meta = json.loads(self.rollout.read_text().splitlines()[0])
        meta["payload"]["cwd"] = str(self.hub.root)
        self.rollout.write_text(json.dumps(meta) + "\n")
        await self.links.link(self.tid, UID)
        suffix = "11234567-89ab-4def-8123-456789abcdef"
        tail = self.rollout.with_name(f"rollout-later-{UID}_{suffix}.jsonl")
        meta["payload"]["history_base"] = dict(thread_id=UID, end_byte_offset=self.rollout.stat().st_size,
                                               end_ordinal_exclusive=1)
        tail.write_text(json.dumps(meta) + "\n")
        self.assertEqual(json.loads((await self.links.read_http(req)).body)["workspace_dir"], "")
        meta["payload"]["cwd"] = str(self.hub.root / "projects")
        tail.write_text(json.dumps(meta) + "\n")
        self.assertNotIn("workspace_dir", json.loads((await self.links.read_http(req)).body))

    async def test_live_metadata_and_latest_page_for_web_and_mcp(self):
        os.utime(self.rollout, (100, 100))
        first, = await self.links.link(self.tid, UID)
        self.assertEqual(first["updated"], 100)
        original = self.links.file.read_bytes()
        with self.rollout.open("a") as f:
            f.write(json.dumps(dict(type="response_item", payload=dict(type="message", role="assistant",
                    phase="final_answer", content=[dict(type="output_text", text="New findings")]))) + "\n")
        os.utime(self.rollout, (200, 200))
        with (self.root / "session_index.jsonl").open("a") as f:
            f.write(json.dumps({"id": UID, "thread_name": "Renamed chat"}) + "\n")
        req = SimpleNamespace(match_info={"tid": self.tid, "uid": UID}, query={"all": "1", "limit": "1"})
        data = json.loads((await self.links.list_http(req)).body)
        item, = data["items"]
        self.assertEqual(item["title"], "Renamed chat")
        self.assertEqual(item["mtime"], data["available"][0]["mtime"])
        self.assertEqual(item["updated"], 200)
        self.assertNotEqual(item["revision"], first["revision"])
        self.assertEqual(item["linked_at"], first["linked_at"])
        self.assertEqual((await self.links.link(self.tid, UID))[0], item)
        self.assertEqual((await self.tool("list_linked_chats"))["items"], [item])
        self.assertEqual((await self.tool("task_brief"))["linked_chats"], [item])
        self.assertNotIn("New findings", json.dumps(data))
        response = await self.links.read_http(req)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        page = json.loads(response.body)
        self.assertEqual(page, await self.tool("read_linked_chat", chat_id=UID, limit=1))
        self.assertEqual(page["revision"], item["revision"])
        self.assertEqual(page["messages"][0]["text"], "New findings")
        self.assertEqual(self.links.file.read_bytes(), original)

    async def test_existing_link_follows_a_desktop_continuation_for_both_clients(self):
        first, = await self.links.link(self.tid, UID)
        grant = self.links.file.read_bytes()
        original = self.rollout.read_bytes()
        base = dict(thread_id=UID, end_ordinal_exclusive=original.count(b"\n"), end_byte_offset=len(original))
        with self.rollout.open("ab") as stream:
            stream.write(b'{"type":"response_item","payload":{"type":"message","role":"user",'
                         b'"content":[{"type":"input_text","text":"cancelled"}]}}\n')
        suffix = "11234567-89ab-4def-8123-456789abcdef"
        path = self.rollout.with_name(f"rollout-later-{UID}_{suffix}.jsonl")
        path.write_text("".join(json.dumps(record) + "\n" for record in [
            dict(type="session_meta", payload=dict(id=UID, session_id=UID, history_base=base,
                 source="vscode", originator="Codex Desktop", history_mode="paginated")),
            dict(type="response_item", payload=dict(type="message", role="assistant", phase="final_answer",
                 content=[dict(type="output_text", text="Today")]))]))
        req = SimpleNamespace(match_info={"tid": self.tid, "uid": UID}, query={"all": "1"})
        listing = json.loads((await self.links.list_http(req)).body)
        row, = listing["items"]
        self.assertNotEqual(row["lineage"], first["lineage"])
        self.assertEqual([m["id"] for m in listing["available"]], [UID])
        view = json.loads((await self.links.read_http(req)).body)
        self.assertEqual(view["revision"], row["revision"])
        self.assertEqual([m["text"] for m in view["messages"]], ["Research plan", "Today"])
        self.assertEqual(view, await self.tool("read_linked_chat", chat_id=UID))
        self.assertIsNone(await self.tool("read_linked_chat", chat_id=suffix))
        self.assertEqual(self.links.file.read_bytes(), grant)

    async def test_legacy_snapshot_never_used_as_current_activity_or_link_date(self):
        self.links._save(self.tid, [dict(id=UID, title="Old title", source="desktop", mtime=123)])
        os.utime(self.rollout, (456, 456))
        fresh, = await self.links.live_items(self.tid)
        self.assertEqual((fresh["mtime"], fresh["updated"]), (456, 456))
        self.assertNotIn("linked_at", fresh)
        self.rollout.unlink()
        stale, = await self.links.live_items(self.tid)
        self.assertTrue(stale["unavailable"])
        self.assertNotIn("mtime", stale)
        self.assertNotIn("updated", stale)
        self.assertIsNone(await self.tool("read_linked_chat", chat_id=UID))
        self.assertEqual(self.links.unlink(self.tid, UID), [])

    async def test_revocation_while_refreshing(self):
        await self.links.link(self.tid, UID)
        loop = asyncio.get_running_loop()
        original = codex_history.live_metadata

        def revoke(ids):
            if ids:
                loop.call_soon_threadsafe(self.links.unlink, self.tid, UID)
            return original(ids)

        with patch.object(codex_history, "live_metadata", side_effect=revoke):
            self.assertEqual(await self.tool("list_linked_chats"), {"items": []})

    async def test_sharing_switched_off_while_reading_headers(self):
        await self.links.link(self.tid, UID)
        loop = asyncio.get_running_loop()
        original = codex_history.live_metadata

        def disable(ids):
            loop.call_soon_threadsafe(self.hub.tasks.update, self.tid, {"context_sharing": "off"})
            return original(ids)

        for tool in ("list_linked_chats", "task_brief"):
            self.hub.tasks.update(self.tid, {"context_sharing": "on"})
            with patch.object(codex_history, "live_metadata", side_effect=disable):
                self.assertIsNone(await self.tool(tool))

    async def test_search_needs_user_keywords_but_never_grants_full_access(self):
        search = "search_codex_history"
        for text in ("请检查代码", "不要搜索 Demo 聊天记录", "别回顾上次的 Demo 会话", "search the web for Demo"):
            self.links.user_request(self.tid, text)
            self.assertIsNone(await self.tool(search, query="Demo"))
        for text in ("请搜索之前的 Demo UI 设计会话", "查下历史对话里的 Demo UI", "找下「Demo UI」"):
            self.links.user_request(self.tid, text)
            self.assertEqual((await self.tool(search, query="demo UI"))["items"][0]["id"], UID)
        self.assertIsNone(await self.tool(search, query="unrelated"))
        self.assertIsNone(await self.tool("read_linked_chat", chat_id=UID))
        self.links.user_request(self.tid, "Find the chat about research")
        hit = await self.tool(search, query="research", content=True)
        self.assertEqual(hit["items"][0]["snippet"], "Research plan")
        self.links.user_request(self.tid, "OK")
        self.assertIsNone(await self.tool(search, query="research", content=True))
        self.assertFalse(self.links.items(self.tid))

    async def test_setup_checks_follow_client_status(self):
        info = dict(name="mac", os="macos", tmux=True, presets=["codex", "agy"], mcp_tools={"codex": 0, "agy": 0})
        conn = self.hub.nodes["mac"] = SimpleNamespace(info=info)
        tid = self.hub.setup.observe_node(info)["task_id"]
        self.hub.setup.observe_node(info)
        self.assertIn("update_task", (self.hub.setup.project / "AGENTS.md").read_text())
        with patch.object(self.hub, "workspace_check_passed", return_value=True):
            self.hub.refresh_setup_tasks()
            self.assertEqual(len(self.hub.tasks.get(tid)["acceptance"]), 6)
            self.assertEqual(self.hub.tasks.get(tid)["status"], "in_progress")
            checks = [{"agent": a, "mcp_tools": 14} for a in info["presets"]]
            self.hub._record_mcp_checks(conn, checks)
            self.assertEqual(self.hub.tasks.get(tid)["status"], "done")
            self.hub._record_mcp_checks(conn, checks[:1])
            self.assertEqual(self.hub.tasks.get(tid)["status"], "in_progress")
            info["presets"] = ["codex"]
            self.hub.setup.observe_node(info)
            self.hub.refresh_setup_tasks()
            self.assertEqual(len(self.hub.tasks.get(tid)["acceptance"]), 4)
            self.assertEqual(self.hub.tasks.get(tid)["status"], "done")

    async def test_mcp_tools_and_update(self):
        request = {"id": 1, "method": "tools/list"}
        result = (await self.hub.mcp_one(request, self.ctx))["result"]
        names = {tool["name"] for tool in result["tools"]}
        self.assertFalse(names & {"send_to_session", "start_agent", "assign_task", "handoff"})
        self.assertTrue({"update_task", "read_linked_chat", "search_codex_history"} <= names)
        await self.tool("update_task", summary="Verified")
        self.assertEqual(self.hub.tasks.get(self.tid)["summary"], "Verified")
        self.ctx["node"] = "remote"
        self.assertIsNone(await self.tool("list_linked_chats"))


class Config(unittest.TestCase):
    def test_probe_needs_saved_credential_and_real_tools(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=root))
        self.enterContext(patch.dict("os.environ", {"CODEX_HOME": str(root)}))
        http = self.enterContext(patch("aihub.local_mac.http.client.HTTPConnection"))
        names = ["task_brief", "update_task", "list_linked_chats", "read_linked_chat", "search_codex_history",
                 "search_memory", "get_memory", "propose_memory", "write_memory", "track_artifact", "list_tracked_artifacts"]
        for agent in ("agy", "codex"):
            http.reset_mock()
            settings.connect_mcp(agent, "https://example.invalid/mcp", "example")
            self.assertEqual(check_mcp(agent, "example"), 0)
            settings.connect_mcp(agent, URL, "example")
            self.assertEqual(check_mcp(agent, "expired"), 0)
            http.assert_not_called()
            for status, tools, expected in [(403, names, 0), (200, names[2:], 0), (200, names, len(names))]:
                response = io.BytesIO(json.dumps({"result": {"tools": [{"name": n} for n in tools]}}).encode())
                response.status = status
                http.return_value.getresponse.return_value = response
                self.assertEqual(check_mcp(agent, "example"), expected)
                self.assertEqual(json.loads(http.return_value.request.call_args.args[2])["method"], "tools/list")

    def test_register_preserves_other_settings_and_uses_private_files(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=root))
        self.enterContext(patch.dict("os.environ", {"CODEX_HOME": str(root)}))
        codex, agy = settings._codex_config(), settings._agy_config()
        codex.write_text('[mcp_servers.example]\nargs = ["--foo"]\ncommand = "example"\n')
        agy.parent.mkdir(parents=True)
        agy.write_text('{"mcpServers":{"example":{"command":"example"}}}')
        for agent, path in (("agy", agy), ("codex", codex)):
            for key in ("first", "second"):
                settings.connect_mcp(agent, URL, key)
                self.assertEqual(settings.mcp_url_of(agent), URL)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("Bearer first", path.read_text())
            self.assertIn("Bearer second", path.read_text())
        self.assertEqual(tomllib.loads(codex.read_text())["mcp_servers"]["example"]["args"], ["--foo"])
        self.assertEqual(json.loads(agy.read_text())["mcpServers"]["example"]["command"], "example")
        agy.write_text("{broken")
        with self.assertRaises(ValueError):
            settings.connect_mcp("agy", URL, "third")
        self.assertEqual(agy.read_text(), "{broken")
