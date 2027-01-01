"""Exercise all AIHub text transports against a non-idempotent test mapping and synthetic native logs."""
import json
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import UUID

from aihub import tasks
from aihub.calls import Refused
from aihub.collaboration import Collaboration
from aihub.isolation import Isolation
from aihub.local_mac import MacHub, local_mcp
from aihub.task_chats import TaskChatConflict


class MappingMessages(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        cfg = dict(workspace=str(self.data / "workspace"), token="web", task_collaboration=True,
                   mcp=local_mcp("test", {"agent_delegation": True}))
        self.hub = MacHub(cfg, self.data)
        self.ctx = {"policy": self.hub.calls.policies["test"]}
        tasks.create_project(self.hub.root, "demo")
        self.tid = self.hub.tasks.create(dict(title="Private task description", project="demo"))["id"]
        self.chats, self.iso = self.hub.task_chats, self.hub.isolation
        self.node = self.hub.nodes["mac"] = SimpleNamespace(
            info=dict(tmux=True, relay_send=True, member_history=True, cli_followups=True,
                      claude_followups=True, agent_history=True),
            call=self.rpc, ws=SimpleNamespace(closed=False))
        self.codex, self.claude = self.rows = [
            dict(id=f"{i:032x}", node="mac", kind="tmux", agent=agent, label=agent, session=f"tmux:%{i}",
                 binding=f"{agent}:{UUID(int=i)}", briefed=True)
            for i, agent in enumerate(("codex", "claude"), 1)]
        sid = self.claude["isolation_id"] = "f" * 32
        self.session = self.claude["session"]
        self.path = "/mock/" + str(UUID(int=2)) + ".jsonl"
        stat = (self.hub.root / "projects/demo").stat()
        self.record = dict(id=sid, binding=self.claude["binding"], session=self.session, project="demo",
                           task=self.tid, digest="digest", directory=[stat.st_dev, stat.st_ino], transcript=self.path)
        self.iso.sessions[sid] = self.record
        self.iso.panes[self.session] = sid
        private = self.iso.base / sid / "cli"
        private.mkdir(parents=True)
        self.panes = {
            self.codex["session"]: dict(kind="tmux", agent="codex", id=self.codex["session"], state="idle",
                                        cwd="/demo", transcript="/mock/rollout-x-" + str(UUID(int=1)) + ".jsonl"),
            self.session: dict(kind="tmux", agent="claude", id=self.session, state="idle", cwd=str(private),
                               is_agent=True, transcript=self.path),
        }
        self.task = self.hub.tasks.update(self.tid, {}, task_chats=self.rows)
        self.sent, self.mapped, self.native = [], [], {key: [] for key in self.panes}
        self.iso.outgoing = self.encode
        self.iso.restore_page = self.decode
        self.answer = "alias has a result"

    def encode(self, node, session, text, *, binding=""):
        self.assertEqual((node, session, binding), ("mac", self.session, self.claude["binding"]))
        self.assertNotIn("[AIHub", text)
        self.assertNotIn("alias", text)
        self.mapped.append(text)
        return text.replace("SiteA", "alias")

    def decode(self, node, session, page, *, binding=""):
        self.assertEqual(binding, self.claude["binding"])
        self.assertEqual(node, "mac")

        def restore(text):
            self.assertNotIn("SiteA", text)
            return text.replace("alias", "SiteA")

        result = dict(page)
        for key in ("title", "prompt"):
            if key in result:
                result[key] = restore(result[key])
        if page.get("messages"):
            result["messages"] = [dict(m, text=restore(m["text"])) for m in page["messages"]]
        return result

    async def rpc(self, method, **kw):
        session = kw.get("session", self.session)
        pane = dict(self.panes[session])
        page = dict(messages=self.native[session], title="alias", state=pane["state"], session=pane,
                    transcript=pane["transcript"], screen="native alias", first=0)
        if method == "read":
            return page
        if method == "resolve_conversation":
            row = next(r for r in self.rows if kw["conversation"] == r["binding"])
            return dict(conversation=row["binding"], agent=row["agent"], session=row["session"], title="",
                        state="idle", ready=True, running=True, resumable=False)
        if method == "list_sessions":
            return [dict(p) for p in self.panes.values()]
        if method == "conversation_history":
            return dict(page, state="changed", conversation=kw["conversation"])
        if method == "history_read":
            return dict(messages=self.native[session], title="alias")
        if method == "history":
            return [dict(agent="claude", path=self.path, conversation=self.claude["binding"], mtime=1,
                         title="alias", prompt="ask alias", cwd=pane["cwd"], running=session, resumable=False)]
        self.assertIn(method, {"send", "relay_send", "followup"})
        self.sent.append(kw)
        self.native[session].append(dict(role="user", text=kw["text"]))
        if session == self.session:
            self.native[session].append(dict(role="assistant", text=self.answer))
        return {"ok": True}

    async def test_direct_task_and_busy_guidance_are_mapped_once(self):
        member = self.claude["id"]
        await self.hub.send("mac", self.session, "Ask SiteA")
        await self.chats.send(self.tid, member, "Review SiteA")
        await self.chats.followup(self.tid, member, "mac", self.session, "Stop SiteA", "steer")
        await self.chats.followup("", None, "mac", self.session, "Start SiteA", "steer", self.claude["binding"])
        await self.hub.mcp_tool("send_to_session", dict(node="mac", session=self.session, text="Notify SiteA"),
                                dict(self.ctx, caller="mac/" + self.codex["session"]))
        self.assertEqual(self.mapped, [verb + " SiteA" for verb in ("Ask", "Review", "Stop", "Start", "Notify")])
        self.assertEqual([item["text"] for item in self.sent], [s.replace("SiteA", "alias") for s in self.mapped])
        for item in (await self.hub.read("mac", self.session),
                     await self.chats.scoped_read(self.tid, member, "mac", self.session),
                     await self.chats.read_member(self.tid, "@claude"),
                     await self.chats.history(self.tid, member),
                     await self.chats.read_for_search(self.tid, member, limit=50),
                     await self.hub.mcp_tool("read_session", dict(node="mac", session=self.session), self.ctx)):
            self.assertEqual(item["messages"][0]["text"], "Ask SiteA")
            self.assertEqual(item["messages"][-1]["text"], "SiteA has a result")
            if item.get("screen"):
                self.assertEqual(item["screen"], "native alias")
        self.assertTrue((await self.hub.chat_context.search(self.tid, "SiteA"))["results"])
        self.assertEqual(self.native[self.session][0]["text"], "Ask alias")

    async def test_calls_and_delayed_agent_questions_preserve_protocol(self):
        with patch("aihub.calls.asyncio.sleep", new=AsyncMock()):
            result = await self.hub.calls.ask(dict(node="mac", session=self.session, text="Review SiteA"), None)
        self.assertEqual(result["reply"], "SiteA has a result")
        self.assertTrue(self.sent[0]["text"].startswith("[AIHub call " + result["call_id"] + " isolated]"))
        self.assertTrue(self.sent[0]["text"].endswith("Review alias"))
        sender, recipient = [dict(r, handle="@" + r["agent"]) for r in self.rows]
        note = self.chats.context_note(self.task, sender, [recipient])
        self.native[sender["session"]].append(dict(role="user", text="Ask.\n\n" + note))
        source = re.search(r"Return address (\S+)\.", note)[1]
        ask = dict(node="mac", session=source + ":@claude", text="Can SiteA continue?", wait=False)
        await self.hub.mcp_tool("ask_agent", ask, self.ctx)
        self.assertEqual(self.mapped, ["Review SiteA", "Can SiteA continue?"])
        self.assertIn("Can alias continue?", self.sent[1]["text"])
        relay = Collaboration(self.hub, self.data)
        item = relay.items[0]
        await relay.advance(item)
        await relay.advance(item)
        self.assertEqual(item["status"], "delivered")
        self.assertIn("SiteA has a result", self.sent[2]["text"])
        self.assertNotIn("alias", self.sent[2]["text"])
        self.assertNotIn("SiteA", relay.file.read_text())

    async def test_browsing_validated_history_uses_binding_and_path(self):
        self.native[self.session].append(dict(role="assistant", text=self.answer))
        req = SimpleNamespace(query={"path": self.path}, match_info={"node": "mac"})
        page = json.loads((await self.hub.r_history_read(req)).body)
        self.assertEqual(page["title"], "SiteA")
        self.assertEqual(page["messages"][0]["text"], "SiteA has a result")
        req.query["path"] = self.path.replace("/mock/", "/other/")
        self.assertEqual(json.loads((await self.hub.r_history_read(req)).body)["title"], "alias")
        req.query = {"node": "mac", "agent": "claude", "q": "sitea"}
        rows = json.loads((await self.hub.r_history(req)).body)
        self.assertEqual(rows[0]["prompt"], "ask SiteA")
        req.query["resumable"] = "1"
        self.assertEqual(json.loads((await self.hub.r_history(req)).body), [])

    async def test_history_follows_verified_record_even_after_pane_reuse(self):
        self.native[self.session].append(dict(role="assistant", text=self.answer))
        self.iso.panes.clear()
        page = await self.chats.history(self.tid, self.claude["id"])
        self.assertEqual(page["messages"][0]["text"], "SiteA has a result")
        live = await self.hub.read("mac", self.session)
        self.assertEqual(live["messages"][0]["text"], "SiteA has a result")
        self.panes[self.session]["cwd"] = "/unrelated"
        with self.assertRaises(TaskChatConflict):
            await self.chats.history(self.tid, self.claude["id"])

    async def test_fail_closed_on_mismatched_session_or_unapproved_content(self):
        with self.assertRaises(ValueError):
            await self.chats.send(self.tid, self.claude["id"], "SiteA", context="private chat")
        with self.assertRaises(Refused):
            await self.hub.mcp_tool("send_to_session", dict(node="mac", session=self.session,
                                                           text="def SiteA(): return 1"),
                                    dict(self.ctx, caller="mac/" + self.codex["session"]))
        with self.assertRaises(TaskChatConflict):
            await self.chats.dispatch(self.tid, dict(self.claude, isolation_id="bad"), self.node, "SiteA",
                                      files=[], submit=True)
        self.panes[self.session]["transcript"] = "/mock/" + str(UUID(int=3)) + ".jsonl"
        with self.assertRaises(TaskChatConflict):
            await self.hub.read("mac", self.session)
        with self.assertRaises(TaskChatConflict):
            await self.hub.send("mac", self.session, "SiteA")
        self.assertEqual((self.sent, self.mapped), ([], []))

    async def test_screen_is_native_only_and_mismatched_task_is_rejected(self):
        self.assertEqual((await self.hub.read("mac", self.session))["screen"], "native alias")
        data = await self.hub.mcp_tool("read_session", dict(node="mac", session=self.session), self.ctx)
        self.assertIsNone(data["screen"])
        self.assertNotIn("screen", await self.chats.read_member(self.tid, "@claude"))
        self.assertNotIn("screen", await self.chats.read_for_search(self.tid, self.claude["id"], limit=10))
        other = self.hub.tasks.create(dict(title="Different task", project="demo"))["id"]
        self.hub.tasks.update(other, {}, task_chats=[self.claude])
        with self.assertRaises(TaskChatConflict):
            await self.chats.send(other, self.claude["id"], "Ask SiteA")
        with self.assertRaises(TaskChatConflict):
            await self.chats.history(other, self.claude["id"])
        with self.assertRaises(TaskChatConflict):
            await self.chats.read_for_search(other, self.claude["id"], limit=10)
        with self.assertRaises(TaskChatConflict):
            await self.chats.read_member(other, "@claude")
        with self.assertRaises(Refused):
            self.hub.collaboration._isolated(self.claude, other)
        self.assertEqual(self.sent, [])

    async def test_isolated_caller_cannot_use_shared_mcp(self):
        self.panes[self.session]["name"] = "private:0.0"
        for caller in ("mac/private", "mac/" + self.session):
            ctx = dict(self.ctx, caller=caller)
            for name in ("read_linked_chat", "read_session", "ask_agent", "send_to_session"):
                args = dict(node="mac", session=self.codex["session"], wait=False, text="hello")
                with self.assertRaisesRegex(Refused, "private file tools"):
                    await self.hub.mcp_tool(name, args, ctx)
                with self.assertRaisesRegex(ValueError, "isolated file tools"):
                    await self.iso._call(self.record, dict(name=name, arguments=args))
        self.assertEqual(self.sent, [])

    async def test_real_mapping_survives_restart_and_fails_closed_on_loss(self):
        del self.iso.outgoing, self.iso.restore_page
        message = "Please review SecretPortal in demo"
        await self.hub.send("mac", self.session, message)
        masked = self.sent[0]["text"]
        self.assertNotIn("SecretPortal", masked)
        self.assertNotIn("demo", masked)
        self.assertEqual(len(re.findall("AihX[a-f0-9]{16}Z", masked)), 2)
        self.hub.isolation = Isolation(self.hub, self.data, self.iso.url)
        self.answer = masked
        await self.chats.send(self.tid, self.claude["id"], message)
        self.assertEqual(self.sent[1]["text"], masked)
        restored = await self.chats.read_member(self.tid, "@claude")
        self.assertEqual(restored["messages"][-1]["text"], message)
        self.assertEqual(self.native[self.session][-1]["text"], masked)
        # Simulate losing the map; neither the raw input nor a freshly invented alias may be sent.
        saved, = self.iso.maps.root.glob("*.json")
        saved.rename(saved.with_suffix(".bak"))
        with self.assertRaisesRegex(ValueError, "mapping is missing"):
            await self.chats.followup(self.tid, self.claude["id"], "mac", self.session, message, "steer")
        self.assertEqual(len(self.sent), 2)

    async def test_unrelated_session_left_alone(self):
        await self.hub.send("mac", self.codex["session"], "SiteA")
        self.assertEqual(self.sent[0]["text"], "SiteA")
        self.assertFalse(self.mapped)
        self.assertEqual((await self.hub.read("mac", self.codex["session"]))["messages"][0]["text"], "SiteA")
