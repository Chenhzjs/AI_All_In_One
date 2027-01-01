"""Read discussion history from a verified simulated CLI, including cached MCP clients."""
import json
import unittest
from aiohttp import web
from types import SimpleNamespace
from unittest.mock import patch

from aihub.calls import Policy

if __package__:
    from . import test_discussion as fixture
else:
    import test_discussion as fixture


class ReadDiscussion(unittest.IsolatedAsyncioTestCase):
    turn = fixture.DiscussionTest.turn
    pane = fixture.DiscussionTest.pane
    rpc = fixture.DiscussionTest.rpc
    invoke = fixture.DiscussionTest.invoke
    current = fixture.DiscussionTest.current
    start = fixture.DiscussionTest.start
    control = fixture.DiscussionTest.control
    poll = fixture.DiscussionTest.poll
    sent_turn = fixture.DiscussionTest.sent_turn
    answer = fixture.DiscussionTest.answer

    def setUp(self):
        fixture.DiscussionTest.setUp(self)
        self.hub.nodes["mac"].info["mcp_tools"] = {"codex": 28, "claude": 28, "agy": 28}

    async def host_turn(self, text="A guest opinion"):
        await self.start(rounds=0)
        await self.sent_turn(1, 1)
        self.answer(1, text)
        prompt = await self.sent_turn(2, 0)
        return self.relay._prompt_address(prompt)[0]

    def cached(self, source, number=1):
        return {"id": self.tid, "member": f"discuss:{source}:{number}"}

    async def test_discovery_needs_local_task_read_access(self):
        async def listing(**ctx):
            response = await self.hub.mcp_one({"id": 1, "method": "tools/list"}, dict(self.ctx, **ctx))
            return {t["name"]: t["inputSchema"] for t in response["result"]["tools"]}

        schema = (await listing())["read_discussion"]
        self.assertIn("source", schema["required"])
        self.assertTrue({"before", "limit", "numbers"} <= schema["properties"].keys())
        self.assertNotIn("read_discussion", await listing(node="remote"))
        self.assertNotIn("read_discussion", await listing(policy=Policy("reader", {"read"}, ["mac"])))

    async def test_index_and_cached_client_read_full_reply_after_restart_without_side_effects(self):
        text = "观点\n" + "".join(f"field_{n} is optional.\n" for n in range(225)) + "End of analysis."
        self.assertGreater(len(text), 4000)
        source = await self.host_turn(text)
        self.assertNotIn("field_50", self.sent[-1][1])
        self.hub.discussions = self.discussions = type(self.discussions)(self.hub, self.data)
        before = self.discussions.path.read_bytes(), self.hub.revision
        self.state[0] = "busy"
        with patch.dict(self.ctx, caller="mac/" + self.rows[0]["session"]):
            page = await self.invoke("read_discussion", dict(source=source, numbers=[1]))
            cached = await self.invoke("read_member", self.cached(source))
        self.assertEqual((page["task"], page["discussion"], page["topic"]),
                         (self.tid, self.current()["id"], self.topic))
        entry, = page["messages"]
        self.assertEqual((entry["number"], entry["name"], entry["text"]), (1, "@codex", text))
        self.assertEqual(cached["messages"], page["messages"])
        self.assertNotIn(source, str(page))
        self.assertEqual(before, (self.discussions.path.read_bytes(), self.hub.revision))
        self.assertEqual(len(self.sent), 2)

    async def test_gemini_can_resolve_multiple_numbers_without_a_mention(self):
        await self.start(rounds=0, members=self.ids, host=self.ids[2])
        await self.sent_turn(1, 0)
        self.answer(0, "a" * 800)
        await self.sent_turn(2, 1)
        self.answer(1, "b" * 900)
        turn = await self.sent_turn(3, 2)
        self.assertNotIn("@", turn)
        source = self.relay._prompt_address(turn)[0]
        current = await self.invoke("read_discussion", {"source": source, "numbers": [1, 2]})
        old = await self.invoke("read_member", self.cached(source, "1,2"))
        self.assertEqual(old, current)
        self.assertEqual([m["text"] for m in current["messages"]], ["a" * 800, "b" * 900])

    async def test_history_pages_and_selective_lookup_use_stable_one_based_numbers(self):
        await self.start(rounds=0)
        await self.control("message", text="First constraint")
        await self.sent_turn(1, 1)
        await self.control("message", text="Second constraint")
        self.answer(1, "Guest reply")
        source = self.relay._prompt_address(await self.sent_turn(2, 0))[0]
        latest = await self.invoke("read_discussion", dict(source=source, limit=2))
        self.assertEqual([m["number"] for m in latest["messages"]], [2, 3])
        self.assertTrue(latest["has_more"])
        prior = await self.invoke("read_discussion", dict(source=source, before=latest["first"]))
        self.assertEqual([m["number"] for m in prior["messages"]], [1])
        self.assertFalse(prior["has_more"])
        selected = await self.invoke("read_discussion", dict(source=source, numbers=[1, 3]))
        self.assertEqual([m["text"] for m in selected["messages"]], ["First constraint", "Guest reply"])
        for invalid in (dict(numbers=[0]), dict(numbers=[True]), dict(numbers=[1, 99]), dict(limit=-1)):
            await self.invoke("read_discussion", dict(source=source, **invalid), error=True)

    async def test_native_proof_caller_and_permission_checks_apply_to_both_tools(self):
        source = await self.host_turn()
        args = dict(source=source, numbers=[1])
        with patch.dict(self.ctx, policy=Policy("participant", {"read", "tasks"}, ["mac"])):
            await self.invoke("read_discussion", args)
            await self.invoke("read_member", self.cached(source))
        for override in (dict(node="remote"), dict(caller="mac/" + self.rows[1]["session"]),
                         dict(policy=Policy("reader", {"read"}, ["mac"]))):
            with self.subTest(override=override), patch.dict(self.ctx, **override):
                await self.invoke("read_discussion", args, error=True)
                await self.invoke("read_member", self.cached(source), error=True)
        other = self.hub.tasks.create(dict(title="Other task", project="demo"))["id"]
        await self.invoke("read_member", dict(self.cached(source), id=other), error=True)
        forged = source[:-1] + ("1" if source[-1] == "0" else "0")
        for wrong in (forged, self.turn(2), source.replace(self.tid, other)):
            await self.invoke("read_discussion", dict(source=wrong, numbers=[1]), error=True)
        saved = self.logs[0].pop()
        await self.invoke("read_discussion", args, error=True)
        self.logs[0].append(saved)
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        await self.invoke("read_discussion", args, error=True)
        await self.invoke("read_member", self.cached(source), error=True)

    async def test_changed_link_or_isolation_invalidates_previous_address(self):
        source = await self.host_turn()
        for change in (dict(relay_link="b" * 12), dict(isolation_id="c" * 32)):
            with self.subTest(change=change):
                rows = [dict(self.rows[0], **change), *self.rows[1:]]
                self.hub.tasks.update(self.tid, {}, task_chats=rows)
                await self.invoke("read_discussion", dict(source=source, numbers=[1]), error=True)
                await self.invoke("read_member", self.cached(source), error=True)

    async def test_topic_history_is_scoped_to_each_members_original_participation(self):
        source = await self.host_turn()
        original = self.current()["id"]
        await self.control("stop")
        second = await self.start(topic="Second topic", members=self.ids[1:], host=self.ids[1])
        await self.control("message", text="Only visible to the second table")
        newcomer = self.relay._prompt_address(await self.sent_turn(3, 2))[0]
        self.answer(2, "New guest")
        shared = self.relay._prompt_address(await self.sent_turn(4, 1))[0]
        self.hub.discussions = self.discussions = type(self.discussions)(self.hub, self.data)
        for address, expected in ((source, [original]), (newcomer, [second["id"]]),
                                  (shared, [second["id"], original])):
            listing = await self.invoke("read_discussion", dict(source=address, list_topics=True))
            self.assertEqual([t["discussion"] for t in listing["topics"]], expected)
            self.assertNotIn("readers", str(listing))
        await self.invoke("read_discussion", dict(source=newcomer, discussion=original), error=True)
        await self.invoke("read_discussion", dict(source=source, discussion=second["id"]), error=True)
        archived = await self.invoke("read_discussion", dict(source=shared, discussion=original, numbers=[1]))
        old_index = await self.invoke("read_member", self.cached(source))
        self.assertEqual(archived["messages"], old_index["messages"])
        self.assertEqual(old_index["messages"][0]["text"], "A guest opinion")

    async def test_archive_integrity_and_task_deletion(self):
        source = await self.host_turn()
        await self.control("stop")
        await self.start(topic="New table")
        await self.control("stop")
        archive, = self.discussions.history.path.glob("*.json")
        archive.write_bytes(archive.read_bytes().replace(b"A guest opinion", b"A changed reply"))
        await self.invoke("read_discussion", dict(source=source, numbers=[1]), error=True)
        await self.invoke("read_member", self.cached(source), error=True)
        await self.hub.r_task_delete(SimpleNamespace(match_info={"tid": self.tid}))
        self.assertFalse(archive.exists())

    async def test_web_archive_is_read_only_and_does_not_return_private_scopes(self):
        await self.host_turn()
        original = self.current()["id"]
        await self.control("stop")
        await self.start(topic="New discussion")
        async def read(**query):
            response = await self.hub.r_get_discussion(SimpleNamespace(match_info={"tid":self.tid},query=query))
            return json.loads(response.text)
        listing = await read()
        self.assertEqual(listing["history"][0]["discussion"], original)
        self.assertNotIn("readers", str(listing))
        self.assertNotIn("digest", str(listing))
        saved = (await read(archive=original))["archived"]
        self.assertEqual(saved["messages"][0]["text"], "A guest opinion")
        self.assertEqual(saved["state"], "archived")
        self.assertNotIn("binding", str(saved))
        self.assertEqual((await read())["current"]["topic"], "New discussion")
        with self.assertRaises(web.HTTPNotFound):
            await read(archive=self.current()["id"])
        path, = self.discussions.history.path.glob("*.json")
        path.write_bytes(b"{}")
        with self.assertRaises(web.HTTPNotFound):
            await read(archive=original)
