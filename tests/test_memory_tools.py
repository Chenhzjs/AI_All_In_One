"""Exercise the public MCP protocol and native conversation checks with synthetic chats."""
import unittest
from unittest.mock import patch

from aihub import memory_tools, tasks, transcripts
from aihub.calls import Policy
from aihub.collaboration import Collaboration

if __package__:
    from . import test_task_child as child
else:
    import test_task_child as child


class MemoryTools(unittest.IsolatedAsyncioTestCase):
    setUp = child.TaskChild.setUp
    turn = child.TaskChild.turn
    address = child.TaskChild.address
    pane = child.TaskChild.pane
    rpc = child.TaskChild.rpc
    invoke = child.TaskChild.invoke

    def seed(self):
        self.pref = self.hub.memories.create("Prefer short answers")
        self.choice = self.hub.memories.create("Use SQLite for local previews", "demo", kind="decision")
        tasks.create_project(self.hub.root, "another")
        self.other = self.hub.memories.create("Another environment", "another")
        self.pending = self.hub.memories.create("Unconfirmed claim", "demo", source="agent", pending=True)

    async def test_cli_registration_and_private_query(self):
        self.seed()
        for ctx, allowed in ((self.ctx, True), (dict(self.ctx, node="mac"), False),
                             ({"policy": self.hub.calls.default}, False),
                             ({"policy": Policy("reader", {"read"}, ["mac"])}, False)):
            tools = await self.hub.mcp_one(dict(id=1, method="tools/list"), ctx)
            visible = {t["name"] for t in tools["result"]["tools"]}
            self.assertEqual(memory_tools.NAMES & visible, memory_tools.NAMES if allowed else set())
            if not allowed:
                with patch.object(self, "ctx", ctx):
                    await self.invoke("search_memory", {"source": self.source}, error=True)
        for name in memory_tools.NAMES:
            rules = (await self.invoke("get_task", {"id": self.tid}))["agent_rules"]
            self.assertIn(name, rules)
            self.assertNotIn(self.choice["text"], rules)
            tool = "mcp__aihub__" + name
            self.assertEqual(transcripts._tool_summary(tool, {"query": "private"}), tool)

    async def test_scope_and_unapproved_exclusion_across_all_members(self):
        self.seed()
        for i in range(3):
            source = self.turn(i)
            args = dict(source=source)
            hits = (await self.invoke("search_memory", args))["items"]
            self.assertEqual({h["id"] for h in hits}, {self.pref["id"], self.choice["id"]})
            self.assertEqual((await self.invoke("search_memory", dict(args, scope="global")))["items"][0]["id"],
                             self.pref["id"])
            self.assertEqual(len((await self.invoke("search_memory", dict(args, scope="project")))["items"]), 1)
            found = await self.invoke("get_memory", dict(args, id=self.choice["id"]))
            self.assertEqual(found["text"], self.choice["text"])
            self.assertNotIn("task", found)
            self.assertNotIn("project", found)
            for item in (self.pending, self.other):
                await self.invoke("get_memory", dict(args, id=item["id"]), error=True)
            await self.invoke("search_memory", dict(args, project="another"), error=True)
        self.assertEqual(self.sent, [])

    async def test_child_gets_independent_access_without_pasting(self):
        self.seed()
        await self.invoke(args=self.args)
        self.assertNotIn(self.choice["text"], self.launches[0]["prompt"])
        with patch.object(self, "ctx", dict(self.ctx, caller="mac/tmux:%3")):
            await self.invoke("search_memory", dict(source=self.source), error=True)
            hit = await self.invoke("search_memory", dict(source=self.address(3), query="sqlite"))
            self.assertEqual(hit["items"][0]["id"], self.choice["id"])

    async def test_relay_can_read_memory_with_its_own_return_address(self):
        self.seed()
        await self.invoke(args=self.question)
        relay = self.logs[1][-1]["text"]
        self.assertNotIn(self.choice["text"], relay)
        source = self.relay._prompt_address(relay)[0]
        hit = await self.invoke("search_memory", dict(source=source, query="sqlite"))
        self.assertEqual(hit["items"][0]["id"], self.choice["id"])

    async def test_task_move_invalidates_an_address_from_the_old_project(self):
        self.seed()
        self.task = self.hub.tasks.update(self.tid, {"project":"another"})
        await self.invoke("search_memory", dict(source=self.source), error=True)
        hits = await self.invoke("search_memory", dict(source=self.turn(0), scope="project"))
        self.assertEqual([x["id"] for x in hits["items"]], [self.other["id"]])

    async def test_writes_and_compatibility_alias_are_immediate_and_leave_tasks_unchanged(self):
        self.seed()
        original = self.hub.tasks.locate(self.tid).read_bytes()
        source = self.source
        args = dict(source=source, text="Keep public interfaces stable", kind="constraint")
        new = await self.invoke("write_memory", args)
        self.assertFalse(new["needs_approval"])
        self.assertTrue(new["saved"])
        self.assertEqual(await self.invoke("propose_memory", args), new)
        self.assertEqual((await self.invoke("get_memory", dict(source=source, id=new["id"])))["kind"],
                         "constraint")
        edit = await self.invoke("propose_memory", dict(args, replaces=new["id"], text="Keep schemas stable"))
        self.assertEqual((edit["id"], edit["status"]), (new["id"], "active"))
        self.assertEqual((await self.invoke("get_memory", dict(source=source, id=new["id"])))["text"],
                         "Keep schemas stable")
        retire = await self.invoke("write_memory", dict(source=source, replaces=new["id"], retire=True))
        self.assertEqual(retire["status"], "retired")
        await self.invoke("get_memory", dict(source=source, id=new["id"]), error=True)
        glob = await self.invoke("propose_memory", dict(args, text="Prefer brief reviews", scope="global"))
        self.assertEqual((glob["scope"], glob["status"]), ("global", "active"))
        for invalid in (dict(status="active"), dict(isolated=True), dict(project="another"),
                        dict(replaces=self.other["id"]), dict(scope="global", replaces=self.choice["id"]),
                        dict(text="请保存我的手机号"), dict(retire=True)):
            await self.invoke("propose_memory", dict(args, **invalid), error=True)
        self.assertEqual(self.hub.tasks.locate(self.tid).read_bytes(), original)

    async def test_no_delegation_required_but_task_and_link_must_be_valid(self):
        self.seed()
        self.hub.memory_access = Collaboration(self.hub, self.data, verify_only=True)
        self.hub.collaboration = None
        self.ctx["policy"].allow = {"read", "tasks"}
        source = self.turn(1)
        hits = await self.invoke("search_memory", dict(source=source, query="sqlite"))
        self.assertEqual(len(hits["items"]), 1)
        for args in ({"source":source + "0"}, {"query":"sqlite"}, {"source":source, "limit":True}):
            await self.invoke("search_memory", args, error=True)
        self.hub.tasks.update(self.tid, {"context_sharing":"off"})
        await self.invoke("search_memory", {"source":source}, error=True)
        await self.invoke("propose_memory", dict(source=source, text="Preference"), error=True)
        self.hub.tasks.update(self.tid, {"context_sharing":"on"}, task_chats=[self.rows[0]])
        await self.invoke("search_memory", {"source":source}, error=True)
