"""Per-member roles use synthetic conversations and a temporary workspace."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aihub.chat_context import strip_task_notes
from aihub.collaboration import Collaboration
from aihub.task_chats import TaskChatConflict

if __package__:
    from . import test_isolation as fixtures
else:
    import test_isolation as fixtures


class TaskRoles(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixtures.IsolationTest.setUp(self)
        self.hub.collaboration = Collaboration(self.hub, self.data)
        self.chats = self.hub.task_chats

    async def rpc(self, method, **kw):
        if method == "resolve_conversation":
            pane = next(p for p in self.live if kw["conversation"].split(":")[1] in p["transcript"])
            return dict(ready=True, running=True, state="idle", session=pane["id"], title="",
                        resumable=False, conversation=kw["conversation"], agent="claude")
        if method == "kill":
            return {"ok": True}
        if method == "restart_conversation":
            self.live[0]["id"] = "tmux:%8"
            return dict(session="tmux:%8", conversation=kw["conversation"])
        return await fixtures.IsolationTest.rpc(self, method, **kw)

    async def start(self, name, **kwargs):
        result = await self.chats.start(self.tid, "mac", "claude", name=name, **kwargs)
        return result["participant"]

    async def test_roles_are_descriptive_and_do_not_change_addresses(self):
        first = await self.start("One", role="leader")
        second = await self.start("Two", role="coder-front", text="Implement")
        self.assertFalse(first["lead"])
        self.assertIn("@one (leader)", self.launched[-1]["prompt"])
        self.assertIn("@two (coder-front)", self.launched[-1]["prompt"])
        await self.chats.set_lead(self.tid, second["id"])
        result = await self.chats.rename(self.tid, second["id"], role="复核_1", session=second["session"])
        self.assertTrue(result["participant"]["lead"])
        self.assertEqual(result["participant"]["handle"], "@two")
        self.assertEqual(result["participant"]["label"], "Two")
        await self.chats.send(self.tid, first["id"], "Review")
        text = self.sent[-1]["text"]
        self.assertIn("@two (复核_1)", text)
        self.assertIn(f"task:{self.tid}:@one:", text)
        self.assertEqual(strip_task_notes(text), "Review")
        brief = await self.chats.task_brief(self.tid)
        self.assertEqual({m["handle"]: m["role"] for m in brief["members"]}, {"@one": "leader", "@two": "复核_1"})
        self.assertEqual((await self.chats.read_member(self.tid, "@one"))["role"], "leader")

    async def test_role_survives_reconnect_settings_and_rename_but_not_unlink(self):
        pane = await self.hub.launch("mac", "claude", str(self.project), "")
        member = (await self.chats.add(self.tid, "mac", pane["id"], role="coder1"))["participant"]
        mid = member["id"]
        await self.chats.rename(self.tid, mid, "Custom")
        self.node.info["cli_reload_mcp"] = True
        self.node.info["agent_options"]["claude"]["models"] = ["sample"]
        result = await self.chats.configure(self.tid, mid, model="sample")
        self.assertEqual(result["participant"]["role"], "coder1")
        with self.assertRaises(TaskChatConflict):
            await self.chats.rename(self.tid, mid, role="stale", session=pane["id"])
        self.live[0]["id"] = "tmux:%9"
        result = await self.chats.add(self.tid, "mac", "tmux:%9")
        self.assertEqual(result["participant"]["role"], "coder1")
        self.assertEqual(result["participant"]["handle"], "@custom")
        await self.chats.remove(self.tid, mid)
        result = await self.chats.add(self.tid, "mac", "tmux:%9")
        self.assertEqual(result["participant"]["role"], "")

    async def test_clear_validation_and_replacement(self):
        first = await self.start("One", role="coder")
        for role in (None, 1, [], "two words", "bad\n", "x" * 33, "@name", "a/b"):
            with self.assertRaises(ValueError):
                await self.start("Other", role=role, replace=first["id"])
        self.assertEqual(len(self.launched), 1)
        second = await self.start("Two", replace=first["id"])
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(second["role"], "coder")
        self.assertNotEqual(first["session"], second["session"])
        await self.chats.rename(self.tid, first["id"], name="New", role="")
        self.assertEqual(self.hub.tasks.get(self.tid)["task_chat_roles"], {})
        self.assertEqual((await self.chats.participants(self.tid))[0]["role"], "")

    async def test_replacement_cannot_restore_an_unlinked_chat(self):
        first = await self.start("One", role="reviewer")
        launch = self.hub.launch

        async def change(*args, **kwargs):
            await self.chats.remove(self.tid, first["id"])
            return await launch(*args, **kwargs)

        with patch.object(self.hub, "launch", change), self.assertRaises(TaskChatConflict):
            await self.start("Two", replace=first["id"], role="coder2")
        self.assertEqual(await self.chats.participants(self.tid), [])
        self.assertEqual(self.hub.tasks.get(self.tid)["task_chat_roles"], {})

    async def test_private_members_and_disabled_sharing_only_receive_their_own_role(self):
        await self.start("One", role="reviewer")
        isolated = await self.start("Two", isolated=True, role="coder", text="Work")
        await self.chats.send(self.tid, isolated["id"], "Continue")
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        regular = await self.start("Three", role="coder", text="Start")
        await self.chats.send(self.tid, regular["id"], "Proceed")
        for message in [x["prompt"] for x in self.launched[1:]] + [x["text"] for x in self.sent]:
            self.assertIn("coder", message)
            self.assertNotIn("reviewer", message)
            self.assertNotIn("@one", message)
        with self.assertRaises(ValueError):
            await self.start("Guard", isolated=True, role="coder", text="/resume")

    async def test_web_changes_and_task_boundaries(self):
        req = SimpleNamespace(match_info={"tid": self.tid}, json=AsyncMock())
        req.json.return_value = dict(node="mac", preset="claude", role="coder-front")
        first = json.loads((await self.hub.r_task_member_start(req)).body)["participant"]
        self.assertEqual(first["role"], "coder-front")
        req.match_info["participant"] = first["id"]
        req.json.return_value = dict(session=first["session"], role="复核", label="Demo")
        result = json.loads((await self.hub.r_task_chat_rename(req)).body)["participant"]
        self.assertEqual((result["role"], result["handle"]), ("复核", "@demo"))
        self.assertNotIn("task_chat_roles", self.hub._public_task(self.hub.tasks.get(self.tid)))
        other = self.hub.tasks.create({"title": "Second"})["id"]
        req.match_info = {"tid": other}
        req.json.return_value = dict(node="mac", session=first["session"], role="reviewer")
        second = json.loads((await self.hub.r_task_chat_add(req)).body)["participant"]
        self.assertEqual(second["role"], "reviewer")
        self.assertEqual((await self.chats.participants(self.tid))[0]["role"], "复核")
