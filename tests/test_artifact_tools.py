"""Local MCP product tracking using synthetic tasks, chats and files only."""
import unittest
from unittest.mock import patch

from aihub import artifact_tools, codex_mcp, tasks, transcripts
from aihub.calls import Policy
from aihub.collaboration import Collaboration

if __package__:
    from . import test_collaboration as fixtures
else:
    import test_collaboration as fixtures


class ArtifactTools(unittest.IsolatedAsyncioTestCase):
    turn = fixtures.CollaborationTest.turn
    invoke = fixtures.CollaborationTest.invoke
    rpc = fixtures.CollaborationTest.rpc

    def setUp(self):
        fixtures.CollaborationTest.setUp(self)
        self.store = self.hub.tracked_artifacts
        self.project = self.hub.root / "projects" / "demo"
        self.path = "diagrams/规划图.excalidraw"
        self.file = self.project / self.path
        self.file.parent.mkdir()
        self.file.write_text("version one")
        self.logs[0][0]["text"] = self.logs[0][0]["text"].replace("Please ask.", "请把规划图列为持续追踪的产品。")
        self.args = dict(source=self.source, path=self.path)

    async def test_registration_instructions_and_permissions(self):
        for ctx, allowed in ((self.ctx, True), (dict(self.ctx, node="remote"), False),
                             ({"policy": self.hub.calls.default}, False),
                             ({"policy": Policy("local-cli", {"read", "tasks"}, ["mac"])}, False)):
            names = {t["name"] for t in (await self.hub.mcp_one(dict(id=1, method="tools/list"), ctx))["result"]["tools"]}
            self.assertEqual(names & artifact_tools.NAMES, artifact_tools.NAMES if allowed else set())
            if not allowed:
                with patch.object(self, "ctx", ctx):
                    await self.invoke("track_artifact", self.args, error=True)
                    await self.invoke("list_tracked_artifacts", {"source": self.source}, error=True)
        rules = (await self.invoke("get_task", {"id": self.tid}))["agent_rules"]
        self.assertIn("用户明确要求", rules)
        for name in artifact_tools.NAMES:
            self.assertIn(name, rules)
            self.assertIn(name, codex_mcp.required_tools(False))
            self.assertEqual(transcripts._tool_summary(name, self.args), name)
        self.assertEqual(self.store.list(), [])

    async def test_create_only_for_all_agents_and_return_relative_metadata(self):
        before = self.hub.tasks.locate(self.tid).read_bytes()
        result = await self.invoke("track_artifact", dict(self.args, path="./" + self.path, title="规划图"))
        self.assertTrue(result["tracked"])
        self.assertEqual((result["title"], result["path"], result["policy"]), ("规划图", self.path, "auto"))
        self.assertEqual(self.store.list()[0]["task"], self.tid)
        self.file.write_text("version two")
        for i in (1, 2):
            source = self.turn(i)
            receipt = await self.invoke("track_artifact", dict(self.args, source=source, title="New", policy="latest"))
            self.assertEqual((receipt["title"], receipt["policy"], receipt["revision"]), ("规划图", "auto", 2))
            rows = await self.invoke("list_tracked_artifacts", dict(source=source))
            self.assertEqual(rows["total"], 1)
            self.assertEqual(rows["items"][0]["path"], self.path)
            self.assertNotIn("version two", str(rows))
            self.assertNotIn(str(self.data), str(rows))
        self.assertEqual(len(self.store.list()[0]["versions"]), 2)
        self.assertEqual(self.hub.tasks.locate(self.tid).read_bytes(), before)
        self.assertEqual(self.sent, [])

    async def test_filter_by_project_without_requiring_delegation(self):
        self.hub.memory_access = Collaboration(self.hub, self.data, verify_only=True)
        self.hub.collaboration = None
        self.ctx["policy"].allow = {"read", "tasks"}
        for folder in ("projects/other", "artifacts"):
            directory = self.hub.root / folder
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "other.bin").write_bytes(b"other")
            self.store.track(folder + "/other.bin")
        receipt = await self.invoke("track_artifact", dict(self.args, policy="latest"))
        self.assertEqual(receipt["policy"], "latest")
        args = dict(source=self.source, limit=1)
        rows = await self.invoke("list_tracked_artifacts", args)
        self.assertEqual(rows["total"], 1)
        self.assertEqual(rows["items"][0]["path"], self.path)
        self.assertEqual((await self.invoke("list_tracked_artifacts", dict(args, offset=1)))["items"], [])
        for invalid in (dict(limit=0), dict(offset=-1), dict(limit=True), dict(project="other")):
            await self.invoke("list_tracked_artifacts", {**args, **invalid}, error=True)

    async def test_bad_path_link_or_cross_project_request_cannot_track(self):
        (self.project / "alias").symlink_to(self.file)
        for path in ("", ".", "../other/foo", str(self.file), "projects/other/result", "dir//foo",
                     "alias", "diagrams/../alias", "tasks/" + self.tid + ".md", "missing", "file://example"):
            await self.invoke("track_artifact", dict(self.args, path=path), error=True)
        for fields in (dict(project="other"), dict(product_id="x"), dict(policy="never"),
                       dict(create_only=False), dict(source=self.source + "b"), dict(title=1)):
            await self.invoke("track_artifact", {**self.args, **fields}, error=True)
        self.assertEqual(self.store.list(), [])

    async def test_context_change_isolation_or_other_caller_is_refused(self):
        with patch.dict(self.ctx, caller="mac/tmux:%1"):
            await self.invoke("track_artifact", self.args, error=True)
        with patch.object(self.relay, "_isolated", return_value=True):
            await self.invoke("track_artifact", self.args, error=True)
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        self.assertNotIn("track_artifact", (await self.invoke("get_task", {"id": self.tid}))["agent_rules"])
        await self.invoke("track_artifact", self.args, error=True)
        tasks.create_project(self.hub.root, "another")
        self.hub.tasks.update(self.tid, {"context_sharing": "on", "project": "another"})
        await self.invoke("list_tracked_artifacts", {"source": self.source}, error=True)
        self.assertEqual(self.store.list(), [])

    async def test_stale_address_and_relay_cannot_authorize_tracking(self):
        self.question["session"] = self.turn(0) + ":@codex"
        await self.invoke("track_artifact", self.args, error=True)
        await self.invoke()
        source = self.relay._prompt_address(self.logs[1][-1]["text"])[0]
        await self.invoke("track_artifact", dict(self.args, source=source), error=True)
        self.assertEqual(self.store.list(), [])
