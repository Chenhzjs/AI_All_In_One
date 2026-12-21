"""History selection and exact native resume with disposable tasks, synthetic logs and a fake tmux."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import UUID

from aiohttp import web

from aihub import tmux, transcripts
from aihub.hub import Hub
from aihub.local_mac import MacHub, local_mcp
from aihub.node import Node


def chat(i, agent="codex", **changes):
    native = str(UUID(int=i))
    row = dict(path=f"/logs/{agent}/{i}.jsonl", cwd="/ws/projects/demo", agent=agent, id=native,
               title=f"Chat {i}", mtime=i, conversation=f"{agent}:{native}", resumable=True, running=None)
    return {**row, **changes}


class AgentHistory(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        workspace = self.enterContext(tempfile.TemporaryDirectory())
        self.hub = Hub({"workspace": workspace, "token": "test"})
        self.conn = self.hub.nodes["mac"] = SimpleNamespace(
            info=dict(workspace="/ws", agent_history=True), ws=SimpleNamespace(closed=False), call=AsyncMock())

    async def history(self, **kwargs):
        response = await self.hub.r_history(SimpleNamespace(query=kwargs))
        return json.loads(response.body)

    async def test_live_project_or_task_scoped_before_search_and_paging(self):
        first, earlier = chat(1, "claude", cwd="/other", title="Report"), chat(2, "claude", cwd="/other")
        tid = self.hub.tasks.create({"title": "Temporary task"})["id"]
        self.hub.tasks.update(tid, {}, task_chats=[dict(node="mac", binding=first["conversation"],
                                                       previous=[earlier["conversation"]])])
        running = chat(3, "claude", running="tmux:%5", resumable=False)
        self.conn.call.return_value = [
            chat(12, "claude", path=""), chat(11, "claude", conversation="claude:bad"),
            chat(10, "claude", id="wrong"), chat(9, "claude", conversation=chat(9)["conversation"]),
            chat(8, "claude", conversation=""), chat(7, "claude", resumable=False),
            chat(6, "claude", cwd="/other"), chat(5, "agy"), chat(4), running, earlier, first]
        other = self.hub.nodes["remote"] = SimpleNamespace(info={}, call=AsyncMock())
        query = dict(node="mac", agent="claude", resumable="1")
        rows = await self.history(**query)
        self.assertEqual([r["id"] for r in rows], [running["id"], earlier["id"], first["id"]])
        self.assertEqual(rows[0]["running"], "tmux:%5")
        self.assertTrue(all(r["node_online"] for r in rows))
        self.conn.call.assert_awaited_once_with("history", timeout=8, limit=500, agent="claude")
        other.call.assert_not_awaited()
        self.assertEqual(await self.history(**query, limit="1", offset="1"), rows[1:2])
        self.assertEqual(await self.history(**query, project="demo"), rows[:1])
        self.assertEqual(await self.history(**query, q=tid.lower()), rows[1:])
        for value in ("REPORT", first["path"], first["conversation"], first["id"]):
            self.assertEqual(await self.history(**query, q=value), rows[2:])

    async def test_older_session_and_saved_only_history(self):
        target = chat(1, "agy")
        source = [chat(i) for i in range(150, 1, -1)] + [target]
        self.conn.call.side_effect = lambda op, timeout, limit, **kw: source[:limit]
        rows = await self.history(agent="agy", resumable="1", limit="1")
        self.assertEqual(rows[0]["id"], target["id"])
        self.conn.ws.closed = True
        self.assertEqual(await self.history(agent="agy", resumable="1"), [])
        self.hub.nodes.clear()
        page = dict(messages=[], cursor={"offset": 1}, reset=False, done=True)
        self.hub.history_store.append("mac", dict(target, project="demo"), page)
        self.assertEqual(await self.history(agent="agy", resumable="1"), [])
        offline, = await self.history(agent="agy", q=target["path"])
        self.assertFalse(offline["node_online"])
        self.assertTrue(offline["saved"])

    async def test_failed_machine_lookup_offers_retry_instead_of_an_empty_picker(self):
        query = dict(node="mac", agent="codex", resumable="1")
        self.conn.call.side_effect = TimeoutError
        with self.assertRaisesRegex(ValueError, "Could not load"):
            await self.history(**query)
        self.assertEqual(await self.history(node="mac"), [])
        self.conn.ws.closed = True
        with self.assertRaisesRegex(ValueError, "offline"):
            await self.history(**query)
        self.hub.nodes.clear()
        with self.assertRaisesRegex(ValueError, "offline"):
            await self.history(**query)

    async def test_invalid_filters_or_body_do_not_contact_node(self):
        for query in (dict(agent="other"), dict(resumable="maybe"),
                      dict(node="mac", agent="agy", resumable="1", scope="all")):
            with self.assertRaises(ValueError):
                await self.history(**query)
        for body in (dict(path="x", conversation="bad"), dict(path="x", conversation=None),
                     dict(path="x", prompt="do not send"), dict(path="")):
            with self.assertRaises(ValueError):
                await self.hub.r_resume(SimpleNamespace(match_info={"node": "mac"}, json=AsyncMock(return_value=body)))
        self.conn.call.assert_not_awaited()

    async def test_old_node_read_only_without_silent_downgrade(self):
        self.conn.info.pop("agent_history")
        item = chat(1)
        self.conn.call.return_value = [item]
        self.assertEqual(await self.history(resumable="1"), [])
        body = dict(path=item["path"], conversation=item["conversation"])
        with self.assertRaisesRegex(ValueError, "Update the node"):
            await self.hub.r_resume(SimpleNamespace(match_info={"node": "mac"}, json=AsyncMock(return_value=body)))
        self.conn.call.assert_not_awaited()
        self.assertEqual(len(await self.history(agent="codex")), 1)
        self.conn.call.assert_awaited_once_with("history", timeout=8, limit=500)


class MacResumeFolders(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.hub = MacHub({"workspace": str(root / "workspace"), "token": "web",
                           "mcp": local_mcp("cli", {"agent_delegation": True})}, root)
        self.conn = self.hub.nodes["mac"] = SimpleNamespace(
            info=dict(workspace="/ws", agent_history=True), ws=SimpleNamespace(closed=False), call=AsyncMock())
        self.query = dict(node="mac", agent="agy", resumable="1", scope="all")

    async def history(self, **query):
        response = await self.hub.r_history(SimpleNamespace(query=query))
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        return json.loads(response.body)

    async def test_all_folders_shows_only_verified_cli_metadata(self):
        for agent in ("agy", "claude", "codex"):
            with self.subTest(agent=agent):
                query = dict(self.query, agent=agent)
                folder = "/outside/研究 Project"
                external = chat(2, agent, cwd=folder, title="Forecast", prompt="private-body")
                project = chat(1, agent)
                self.conn.call.return_value = [
                    chat(6, agent, cwd=folder, conversation=""),
                    chat(5, agent, cwd=folder, resumable=False),
                    chat(4, agent, cwd=folder, id="wrong"),
                    chat(3, "agy" if agent != "agy" else "claude", cwd=folder), external, project]
                first, second = await self.history(**query)
                self.assertTrue(first["external"])
                for key in ("cwd", "path", "title", "conversation"):
                    self.assertEqual(first[key], external[key])
                self.assertNotIn("prompt", first)
                self.assertNotIn("private-body", json.dumps(first))
                self.assertEqual(second["project"], "demo")
                self.assertFalse(second.get("external"))
                for term in ("FORECAST", "研究 project", external["id"]):
                    self.assertEqual(await self.history(**query, q=term), [first])
                self.assertEqual(await self.history(**query, q="private-body"), [])
                self.assertEqual(await self.history(**query, offset="1", limit="1"), [second])

    async def test_browsing_does_not_expand_history_or_link_the_chat(self):
        self.conn.call.return_value = [chat(1, "agy", cwd="/outside")]
        self.assertEqual(len(await self.history(**self.query)), 1)
        self.assertEqual(await self.history(node="mac", agent="agy", resumable="1"), [])
        self.assertEqual(await self.history(node="mac", agent="agy"), [])
        self.assertEqual(self.hub._task_links(), {})
        self.assertTrue(all(call.args == ("history",) for call in self.conn.call.await_args_list))

    async def test_all_folders_rejects_ambiguous_or_remote_requests(self):
        for key in ("node", "agent", "resumable"):
            with self.subTest(missing=key), self.assertRaises(ValueError):
                await self.history(**{k: v for k, v in self.query.items() if k != key})
        for changes in (dict(node="remote"), dict(project="demo"), dict(project=""), dict(resumable="0")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                await self.history(**{**self.query, **changes})
        self.conn.call.assert_not_awaited()

    async def test_mcp_only_credential_cannot_browse_local_folders(self):
        req = SimpleNamespace(path="/api/history", method="GET", query=self.query, cookies={},
                              headers={"Authorization": "Bearer cli"})
        self.assertIn("cli", self.hub.calls.policies)
        with self.assertRaises(web.HTTPUnauthorized):
            await self.hub.auth_mw(req, self.hub.r_history)
        self.conn.call.assert_not_awaited()


class ExactResume(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.hub = Hub({"workspace": str(root / "workspace"), "token": "test"})
        self.node = Node.__new__(Node)
        self.node.name, self.node.presets, self.node._options = "mac", {"claude": "claude"}, {}
        self.node._conversation_open = asyncio.Lock()
        self.enterContext(patch.object(transcripts, "claude_home", return_value=root))
        self.enterContext(patch.object(transcripts, "codex_home", return_value=root / "codex"))
        self.enterContext(patch.object(transcripts.antigravity, "catalog", return_value={}))
        self.enterContext(patch.object(tmux, "available", return_value=True))
        self.panes = self.enterContext(patch.object(tmux, "list_panes", return_value=[]))
        self.launch = self.enterContext(patch.object(tmux, "launch"))
        self.native = str(UUID(int=30))
        self.chat = "claude:" + self.native
        path = root / "projects" / "fixture" / (self.native + ".jsonl")
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(sessionId=self.native, type="user", cwd=str(root),
                                        message={"content": "Synthetic fixture"})) + "\n")
        self.path = str(path)
        self.pane = dict(agent="claude", id="tmux:%4", pane="%4", transcript=self.path,
                         conversation_alive=True, conversation_state="busy")

        async def rpc(method, timeout, **kwargs):
            self.assertEqual(method, "resume")  # never send or submit a message
            return await self.node.rpc_resume(**kwargs)

        self.conn = self.hub.nodes["mac"] = SimpleNamespace(
            info=dict(agent_history=True), ws=SimpleNamespace(closed=False), call=AsyncMock(side_effect=rpc))

    async def resume(self, **body):
        req = SimpleNamespace(match_info={"node": "mac"}, json=AsyncMock(return_value=body))
        return json.loads((await self.hub.r_resume(req)).body)

    async def test_provider_selection_precedes_scan_limit(self):
        with patch.object(transcripts, "codex_home", side_effect=AssertionError("unrelated catalog")):
            row, = await self.node.rpc_history(agent="claude", limit=1)
        self.assertEqual(row["conversation"], self.chat)
        self.assertTrue(row["resumable"])

    async def test_wrong_path_id_or_agent_refused_before_open(self):
        alias = Path(self.path).with_name("alias.jsonl")
        alias.symlink_to(self.path)
        for path, conversation in ((str(alias), self.chat), (self.path, chat(1, "claude")["conversation"]),
                                   (self.path, "codex:" + self.native)):
            with self.assertRaises(ValueError):
                await self.resume(path=path, conversation=conversation)
        self.panes.assert_not_awaited()
        self.launch.assert_not_awaited()

    async def test_already_running_even_if_busy_returns_original_pane(self):
        self.panes.return_value = [self.pane]
        actual = await self.resume(path=self.path, conversation=self.chat)
        self.assertEqual((actual["node"], actual["id"], actual["conversation"]), ("mac", "tmux:%4", self.chat))
        self.assertEqual((await self.resume(path=self.path))["id"], "tmux:%4")
        self.conn.call.assert_awaited_with("resume", timeout=60, path=self.path)
        self.panes.return_value = [dict(self.pane, conversation=chat(2, "claude")["conversation"])]
        with self.assertRaises(ValueError):
            await self.resume(path=self.path, conversation=self.chat)
        self.launch.assert_not_awaited()

    async def test_changed_identity_or_node_reply_is_not_opened(self):
        pane = dict(self.pane, conversation=self.chat)
        self.conn.call.side_effect = None
        for wrong in (dict(transcript="/another/file"), dict(id="gui:1"), dict(agent="agy"),
                      dict(conversation=chat(42, "claude")["conversation"])):
            self.conn.call.return_value = dict(pane, **wrong)
            with self.assertRaisesRegex(ValueError, "Could not confirm"):
                await self.resume(path=self.path, conversation=self.chat)

        async def reconnected(*args, **kwargs):
            self.hub.nodes["mac"] = SimpleNamespace(**vars(self.conn))
            return pane

        self.conn.call.side_effect = reconnected
        with self.assertRaisesRegex(ValueError, "Could not confirm"):
            await self.resume(path=self.path, conversation=self.chat)

    async def test_busy_pinned_codex_requires_exact_server_proof(self):
        meta = chat(10)
        pane = dict(self.pane, agent="codex", transcript=meta["path"], pin_only=True)
        self.panes.return_value = [pane]
        with patch.object(transcripts, "conversation_from_path", return_value=meta), \
                patch.object(tmux, "codex_server_owner", side_effect=[None, (10, 11)]) as proof:
            with self.assertRaisesRegex(ValueError, "Could not verify"):
                await self.resume(path=meta["path"], conversation=meta["conversation"])
            result = await self.resume(path=meta["path"], conversation=meta["conversation"])
            self.assertEqual(result["id"], pane["id"])
            proof.assert_awaited_with(pane, meta)
        self.launch.assert_not_awaited()

    async def test_concurrent_resume_opens_once_with_no_prompt(self):
        self.panes.side_effect = [[], [self.pane], [self.pane]]
        self.launch.return_value = self.pane
        results = await asyncio.gather(*(self.resume(path=self.path, conversation=self.chat) for _ in range(2)))
        self.assertEqual([r["id"] for r in results], ["tmux:%4", "tmux:%4"])
        self.launch.assert_awaited_once()
        command, _, prompt, _ = self.launch.await_args.args
        self.assertEqual(command, f"claude --resume {self.native}")
        self.assertEqual(prompt, "")
