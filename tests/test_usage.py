"""Exercise the usage endpoint against temporary native logs, without a running agent."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from aihub import usage
from aihub.hub import Hub
from aihub.local_mac import MacHub, PORT, local_mcp


def record(key="one", cached=80):
    return {"type": "token_usage_record", "timestamp": "2026-02-01T00:00:00Z",
            "payload": {"response_id": key, "model": "example",
                        "usage": {"input_tokens": 100, "cached_input_tokens": cached, "output_tokens": 7}}}


class UsageTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.root), CODEX_HOME=str(self.root / "native")))
        self.config = dict(workspace=str(self.root / "workspace"), token="web", mcp=local_mcp("cli", {}))
        self.hub = MacHub(self.config, self.root)
        self.usage = self.hub.token_usage
        self.app = self.hub.app()
        self.app.freeze()

    def log(self, *events, cwd=None):
        uid = str(uuid4())
        path = self.root / "native/sessions/2026/02/01" / f"rollout-example-{uid}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = dict(type="session_meta", payload=dict(id=uid, source="cli", cwd=str(cwd or self.root)))
        path.write_text("".join(json.dumps(row) + "\n" for row in (meta, *events)))
        member = dict(id=uuid4().hex, agent="codex", node="mac", session="tmux:%1", kind="tmux",
                      binding="codex:" + uid, label="Original chat title")
        live = dict(id="tmux:%2", agent="codex", node="mac", kind="tmux", transcript=str(path))
        return path, member, live

    def attach(self, member):
        task = self.hub.tasks.create(dict(title="Private task"))
        self.hub.tasks.update(task["id"], {}, task_chats=[member], task_chat_labels={member["id"]: "Analyst"},
                              task_chat_roles={member["id"]: "Reviewer"})
        return task["id"]

    def request(self, path="/api/usage", key="web", *, remote="127.0.0.1", app=None):
        app = app or self.app
        headers = {"Host": f"127.0.0.1:{PORT}"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        req = make_mocked_request("GET", path, app=app, headers=headers).clone(remote=remote)
        return app._handle(req)

    async def test_local_authenticated_route_deduplicates_and_returns_only_counters(self):
        path, row, live = self.log(record())
        tid = self.attach(row)
        task = self.hub.tasks.get(tid)
        task.update(assignee_node="mac", assignee_conversation=row["binding"])
        self.hub.tasks.save(task)
        self.hub.nodes["mac"] = object()
        before = self.hub.revision
        with patch.object(self.hub, "list_sessions", AsyncMock(return_value=[live])) as sessions:
            for key in (None, "cli"):
                with self.assertRaises(web.HTTPUnauthorized):
                    await self.request(key=key)
            with self.assertRaises(web.HTTPForbidden):
                await self.request(remote="192.0.2.1")
            sessions.assert_not_awaited()
            response = await self.request()
            sessions.assert_awaited_once_with("mac")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(before, self.hub.revision)
        for private in (str(path), row["binding"], row["label"], "Private task", row["id"]):
            self.assertNotIn(private, response.text)
        data = json.loads(response.body)
        self.assertEqual(data["unavailable"], 0)
        item, = data["sessions"]
        self.assertEqual(item["tasks"], [tid])
        self.assertEqual((item["session"], item["handle"], item["role"]), (live["id"], "@analyst", "Reviewer"))
        self.assertEqual(item["calls"], [[1769904000, "example", 100, 80, 7]])

    async def test_only_mac_advertises_usage_and_ignores_external_selectors(self):
        self.assertTrue(json.loads((await self.request("/api/hub")).body)["token_usage"])
        for url in ("/usage.js", "/usage.css"):
            self.assertEqual((await self.request(url, key=None)).status, 200)
        generic = Hub(self.config).app()
        generic.freeze()
        self.assertFalse(json.loads((await self.request("/api/hub", app=generic)).body).get("token_usage"))
        with self.assertRaises(web.HTTPNotFound):
            await self.request(app=generic)
        self.log(record())
        with patch.object(usage.transcripts, "resolve_conversation") as resolve:
            result = await self.request("/api/usage?path=other.jsonl&node=elsewhere")
            self.assertEqual(json.loads(result.body)["sessions"], [])
            resolve.assert_not_called()

    def test_shared_chat_counted_once_without_guessing_task_or_role(self):
        _, row, live = self.log(record())
        first = self.attach(row)
        second = self.hub.tasks.create(dict(title="Another task"))
        second.update(assignee_node="mac", assignee_conversation=row["binding"])
        self.hub.tasks.save(second)
        shared, = self.usage.collect([live], set())["sessions"]
        self.assertCountEqual(shared["tasks"], [first, second["id"]])
        self.assertEqual((shared["role"], shared["handle"]), ("", ""))
        self.assertEqual(len(shared["calls"]), 1)

    def test_pane_reuse_does_not_attribute_a_new_conversation_to_an_old_task(self):
        _, row, _ = self.log(record())
        tid = self.attach(row)
        _, _, other = self.log(record(cached=0))
        other["id"] = row["session"]
        sessions = self.usage.collect([other], set())["sessions"]
        self.assertEqual(len(sessions), 2)
        by_session = {s["session"]: s for s in sessions}
        self.assertEqual(by_session[""]["tasks"], [tid])
        self.assertEqual(by_session[other["id"]]["tasks"], [])
        self.assertEqual(by_session[other["id"]]["calls"][0][3], 0)

    def test_unverified_live_pane_is_reported_as_missing_not_zero(self):
        _, _, live = self.log(record())
        missing = dict(live, transcript=None)
        data = self.usage.collect([missing, dict(missing, isolation_id="private")], set())
        self.assertEqual(data["unavailable"], 1)
        self.assertEqual(data["sessions"], [])

    def test_nonlocal_and_malformed_members_are_excluded_before_resolution(self):
        _, row, live = self.log(record())
        for changes in ({"node": "remote"}, {"agent": "claude"}, {"binding": "codex:invalid"}, {"kind": "gui"}):
            self.attach(dict(row, **changes))
        with patch.object(usage.transcripts, "resolve_conversation") as resolve:
            data = self.usage.collect([dict(live, node="remote"), dict(live, kind="gui")], set())
            self.assertFalse(data["sessions"])
            resolve.assert_not_called()

    def test_isolation_excludes_other_aliases_and_private_working_directories(self):
        _, row, live = self.log(record())
        self.attach(row)
        self.assertTrue(self.usage.collect([live], set())["sessions"])
        self.assertFalse(self.usage.collect([live], {row["binding"]})["sessions"])
        self.assertFalse(self.usage.collect([dict(live, isolation_id="isolated")], set())["sessions"])
        self.attach(dict(row, isolation_id="isolated"))
        _, private, _ = self.log(record(), cwd=self.hub.isolation.base / "private")
        self.attach(private)
        with patch.object(usage, "parse_usage") as parse:
            self.assertFalse(self.usage.collect([live], set())["sessions"])
            parse.assert_not_called()

    def test_cache_refreshes_after_append_rewrite_and_removal(self):
        path, row, _ = self.log(record())
        self.attach(row)

        def cached():
            item, = self.usage.collect([], set())["sessions"]
            return [call[3] for call in item["calls"]]

        with patch.object(usage, "parse_usage", wraps=usage.parse_usage) as parse:
            self.assertEqual(cached(), [80])
            self.assertEqual(cached(), [80])
            self.assertEqual(parse.call_count, 1)
            with path.open("a") as f:
                f.write(json.dumps(record("next", cached=50)) + "\n")
            self.assertEqual(cached(), [80, 50])
            replacement = path.with_suffix(".new")
            replacement.write_text(path.read_text().replace('"cached_input_tokens": 50', '"cached_input_tokens": 31'))
            os.replace(replacement, path)
            self.assertEqual(cached(), [80, 31])
            self.assertEqual(parse.call_count, 3)
            path.unlink()
            data = self.usage.collect([], set())
            self.assertFalse(data["sessions"])
            self.assertEqual(data["unavailable"], 1)

    def test_missing_empty_and_ambiguous_logs_do_not_hide_valid_results(self):
        path, missing, _ = self.log(record())
        path.unlink()
        _, empty, _ = self.log()
        path, duplicate, _ = self.log(record())
        path.with_name(path.name.replace("example", "copy")).write_bytes(path.read_bytes())
        # A truncated/malformed native envelope can break metadata extraction.
        bad, malformed, _ = self.log()
        bad.write_text(json.dumps(dict(type="session_meta", payload=["wrong shape"])) + "\n")
        _, valid, _ = self.log(record(cached=None))
        for member in (missing, empty, duplicate, malformed, valid):
            self.attach(member)
        result = self.usage.collect([], set())
        self.assertEqual(result["unavailable"], 4)
        item, = result["sessions"]
        self.assertIsNone(item["calls"][0][3])

    def test_aliases_and_files_swapped_during_collection_are_rejected(self):
        path, row, _ = self.log(record())
        self.attach(row)
        alias = self.root / "alias"
        alias.hardlink_to(path)
        with patch.object(usage, "parse_usage") as parse:
            self.assertFalse(self.usage.collect([], set())["sessions"])
            path.unlink()
            path.symlink_to(alias)
            self.assertFalse(self.usage.collect([], set())["sessions"])
            parse.assert_not_called()
        path.unlink()
        alias.rename(path)
        read = usage.parse_usage

        def swap(file, agent):
            result = read(file, agent)
            alias.write_bytes(path.read_bytes())
            alias.replace(path)
            return result

        with patch.object(usage, "parse_usage", side_effect=swap):
            self.assertFalse(self.usage.collect([], set())["sessions"])
        self.assertTrue(self.usage.collect([], set())["sessions"])

    async def test_private_claude_configuration_and_isolated_binding(self):
        config = self.root / "client"
        uid = str(uuid4())
        path = config / "projects" / "demo" / f"{uid}.jsonl"
        path.parent.mkdir(parents=True)
        binding = "claude:" + uid
        row = dict(id=uuid4().hex, agent="claude", label="Test", node="mac", kind="tmux",
                   session="tmux:%3", binding=binding)
        self.attach(row)
        counters = dict(input_tokens=5, cache_creation_input_tokens=15, cache_read_input_tokens=80, output_tokens=3)
        event = dict(type="assistant", sessionId=uid, cwd=str(self.root), timestamp="2026-02-01T00:00:00Z",
                     message=dict(model="example", usage=counters, content=[dict(type="text", text="Transcript text")]))
        path.write_text(json.dumps(event) + "\n")
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(config)):
            first = await self.request()
            item, = json.loads(first.body)["sessions"]
            self.assertEqual(item["calls"], [[1769904000, "example", 100, 80, 3]])
            self.assertNotIn("Transcript text", first.text)
            self.hub.isolation.sessions["private"] = dict(binding=binding)
            second = await self.request()
            self.assertEqual(json.loads(second.body)["sessions"], [])
            self.hub.isolation.sessions.clear()
            # A non-list assistant body used to abort the entire endpoint when
            # the native title reader expected a list of message blocks.
            event["message"]["content"] = "Malformed block"
            path.write_text(json.dumps(event) + "\n")
            _, valid, _ = self.log(record())
            self.attach(valid)
            final = await self.request()
            self.assertEqual(final.status, 200)
            self.assertEqual(json.loads(final.body)["unavailable"], 1)
            good, = json.loads(final.body)["sessions"]
            self.assertEqual(good["agent"], "codex")
