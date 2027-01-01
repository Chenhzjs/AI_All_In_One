"""Local sleep/wake integration using a synthetic CLI node, no real panes or credentials."""
import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aihub import task_rules
from aihub.idle_sessions import IdleSessions
from aihub.task_chats import TaskChatConflict

if __package__:
    from . import test_task_child as fixture
else:
    import test_task_child as fixture


class SleepingMembers(unittest.IsolatedAsyncioTestCase):
    turn = fixture.TaskChild.turn
    invoke = fixture.TaskChild.invoke
    pane = fixture.TaskChild.pane

    def setUp(self):
        fixture.TaskChild.setUp(self)
        self.conn = self.hub.nodes["mac"]
        self.conn.info.update(member_history=True, sleep_conversation=True)
        self.state[0] = "idle"
        self.chats = self.hub.task_chats
        self.idle = self.hub.idle_sessions
        self.asleep = set()
        self.wakes = []
        self.closed = []
        self.after_launch = None
        self.target = self.rows[1]["id"]
        self.args = {"source": self.source, "member": "@codex"}
        self.logs[1].append({"role": "assistant", "text": "Original reply"})

    async def rpc(self, method, **kw):
        if method == "list_sessions":
            return [await self.pane(i) for i in range(len(self.rows)) if i not in self.asleep]
        if method in ("resolve_conversation", "conversation_history", "sleep_conversation"):
            i = next(i for i, r in enumerate(self.rows) if r["binding"] == kw["conversation"])
            row = self.rows[i]
            if method == "conversation_history":
                return dict(conversation=row["binding"], state="changed", session=dict(kind="tmux", agent=row["agent"]),
                            messages=self.logs[i], first=0, total=len(self.logs[i]), has_more=False)
            if method == "sleep_conversation":
                self.assertEqual(row["session"], kw["session"])
                self.assertTrue(self.chats.reserves("mac", row["session"]))
                self.asleep.add(i)
                self.closed.append((i, kw["automatic"]))
                return {"ok": True}
            if i in self.asleep:
                if not kw.get("resume"):
                    return dict(conversation=row["binding"], agent=row["agent"], session="", title="",
                                running=False, ready=False, resumable=True, state="absent")
                self.asleep.remove(i)
                self.wakes.append(i)
                row["session"] = f"tmux:%{len(self.wakes)}{i}"
                if self.after_launch:
                    await self.after_launch()
                return dict(conversation=row["binding"], agent=row["agent"], session=row["session"], title="",
                            running=True, ready=True, resumable=False, managed_resume=True, state="idle")
        return await fixture.TaskChild.rpc(self, method, **kw)

    async def lead_reply(self, *, newer=False):
        await self.chats.set_lead(self.tid, self.rows[2]["id"])
        await self.idle.sleep(self.tid, self.target)
        original = self.turn(2)
        first = dict(self.question, session=original + ":@claude", source=original)
        await self.invoke(args=dict(first, source=self.source), error=True)
        await self.invoke(args=first)
        x = self.relay.items[0]
        if newer:
            original = self.turn(2)
        self.logs[0].append(dict(role="assistant", text="Reviewed."))
        for _ in range(2):
            await self.relay.advance(x)
        self.assertEqual(x["status"], "delivered")
        latest = self.relay._prompt_address(self.logs[2][-1]["text"])[0]
        return original, latest

    async def test_guided_gemini_lead_can_wake_after_reply_once(self):
        original, latest = await self.lead_reply()
        for address in (latest, original):
            await self.invoke(args=dict(self.question, session=address + ":@codex"), error=True)
        self.assertFalse(self.wakes)
        self.logs[2].append(dict(role="user", text="请交给本任务中休眠的成员。\n" + task_rules.lead_guidance(self.tid)))
        result = await self.invoke(args=dict(self.question, session=latest + ":@codex"))
        self.assertEqual(result["status"], "waiting")
        for address in (latest, original):
            duplicate = await self.invoke(args=dict(self.question, session="@codex", source=address))
            self.assertTrue(duplicate["duplicate"])
            self.assertEqual(duplicate["id"], result["id"])
        self.assertEqual(self.wakes, [1])
        self.assertEqual([i for i, _ in self.sent], [0, 2, 1])

    async def test_new_human_guidance_can_send_new_work_to_the_same_reviewer_once(self):
        original, latest = await self.lead_reply()
        prior = self.relay.items[0]
        follow = dict(self.question, session=latest + ":@claude", text="Verify the new export.")
        await self.invoke(args=follow, error=True)  # a relay on its own never authorizes another ask
        self.logs[2].append(dict(role="user", text="Have them check exports.\n" + task_rules.lead_guidance(self.tid)))
        fresh = await self.invoke(args=follow)
        self.assertEqual(fresh["status"], "waiting")
        self.assertNotEqual(fresh["id"], prior["id"])
        self.assertNotIn("Have them check exports.", self.relay.file.read_text())
        self.hub.collaboration = self.relay = type(self.relay)(self.hub, self.data)
        self.logs[0].append(dict(role="assistant", text="Export checked."))
        for _ in range(2):
            await self.relay._poll()
        for source in (original, latest, self.relay._prompt_address(self.logs[2][-1]["text"])[0]):
            retry = await self.invoke(args=dict(follow, session=source + ":@claude", text="Rephrased retry."))
            self.assertTrue(retry["duplicate"])
            self.assertEqual(retry["id"], fresh["id"])
        self.assertEqual([i for i, _ in self.sent], [0, 2, 0, 2])

    async def test_legacy_exchange_requires_guidance_after_its_reply_before_reassigning(self):
        _, latest = await self.lead_reply()
        self.relay.items[0].pop("request_key", None)
        self.logs[2].insert(-1, dict(role="user", text="Earlier guidance."))
        args = dict(self.question, session=latest + ":@claude", text="New request")
        self.assertTrue((await self.invoke(args=args))["duplicate"])
        self.logs[2][-1]["text"] += "\nPlease check the new part.\n" + task_rules.lead_guidance(self.tid)
        result = await self.invoke(args=args)
        self.assertEqual(result["status"], "waiting")
        self.assertTrue((await self.invoke(args=args))["duplicate"])
        self.assertEqual([i for i, _ in self.sent], [0, 2, 0])

    async def test_new_guidance_during_wake_does_not_submit_stale_work(self):
        _, reply = await self.lead_reply()
        self.logs[2].append(dict(role="user", text="Review the design."))
        async def changed():
            self.logs[2].append(dict(role="user", text="Stop the review."))
        self.after_launch = changed
        await self.invoke(args=dict(self.question, session=reply + ":@codex"), error=True)
        self.assertEqual([i for i, _ in self.sent], [0, 2])

    async def test_later_guidance_cannot_bypass_an_uncertain_delivery(self):
        await self.chats.set_lead(self.tid, self.rows[2]["id"])
        origin = self.turn(2)
        args = dict(self.question, session=origin + ":@claude")
        sent = await self.invoke(args=args)
        self.relay.items[0]["status"] = "uncertain"
        self.logs[2].append(dict(role="user", text="Please verify it.\n" + task_rules.lead_guidance(self.tid)))
        retry = await self.invoke(args=args)
        self.assertTrue(retry["duplicate"])
        self.assertEqual(retry["id"], sent["id"])
        self.assertEqual(retry["status"], "uncertain")
        self.assertEqual(len(self.sent), 1)

    async def test_two_guidances_after_late_reply_recover_only_the_latest_request_roster(self):
        self.rows[2]["relay_link"] = "a" * 12
        self.task = self.hub.tasks.update(self.tid, {}, task_chats=self.rows)
        current, reply = await self.lead_reply(newer=True)
        old = self.relay.items[0]["source"]
        for text in ("Continue.", "Ask the other member."):
            self.logs[2].append(dict(role="user", text=text + "\n" + task_rules.lead_guidance(self.tid)))
        copied = current[:-12] + "b" * 12
        self.assertNotEqual(copied, current)
        changed_request = copied[:-40] + "0" * 16 + copied[-24:]
        changed_link = copied[:-24] + "c" * 12 + copied[-12:]
        for bad in (old, changed_request, changed_link, reply[:-12] + "b" * 12):
            await self.invoke(args=dict(self.question, session=bad + ":@codex"), error=True)
        self.assertEqual(self.wakes, [])
        result = await self.invoke(args=dict(self.question, session=copied + ":@codex"))
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(self.relay.items[0]["source"], current)
        for source in (current, reply, copied):
            retry = await self.invoke(args=dict(self.question, session=source + ":@codex"))
            self.assertTrue(retry["duplicate"])
            self.assertEqual(retry["id"], result["id"])
        self.assertEqual(self.wakes, [1])
        self.assertEqual([i for i, _ in self.sent], [0, 2, 1])

    async def test_roster_repair_cannot_bypass_changed_membership(self):
        self.rows[2]["relay_link"] = "a" * 12
        self.task = self.hub.tasks.update(self.tid, {}, task_chats=self.rows)
        current, reply = await self.lead_reply()
        self.logs[2].append(dict(role="user", text="Continue."))
        self.hub.tasks.update(self.tid, {}, task_chat_labels={self.rows[0]["id"]: "new-name"})
        for source in (current, reply, current[:-12] + "b" * 12):
            await self.invoke(args=dict(self.question, session=source + ":@codex"), error=True)
        self.assertEqual(self.wakes, [])

    async def test_lead_guidance_just_before_a_reply_survives_that_reply(self):
        current, reply = await self.lead_reply()
        note = task_rules.lead_guidance(self.tid)
        self.logs[2].insert(-1, dict(role="user", text=note))
        await self.invoke(args=dict(self.question, session=reply + ":@codex"), error=True)
        self.logs[2][-2]["text"] = "Ask another member.\n" + note
        result = await self.invoke(args=dict(self.question, session=current + ":@codex"))
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(self.wakes, [1])

    async def test_merged_lead_request_requires_the_entire_original_reply(self):
        current, reply = await self.lead_reply()
        entry = self.logs[2][-1]
        raw = entry["text"]
        note = "\nContinue.\n" + task_rules.lead_guidance(self.tid)
        args = dict(self.question, session=reply + ":@codex")
        for invalid in (raw, raw + "\n" + task_rules.lead_guidance(self.tid),
                        raw.replace("Reviewed.", "Different.") + note,
                        raw + "\n[AIHub task T-9999] Other." + note):
            entry["text"] = invalid
            await self.invoke(args=args, error=True)
        self.assertFalse(self.wakes)
        entry["text"] = raw + note
        self.relay.items[0]["status"] = "confirming"
        result = await self.invoke(args=args)
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(self.relay.items[0]["source"], current)
        self.assertEqual(self.wakes, [1])

    async def test_two_late_replies_do_not_replace_a_newer_lead_request(self):
        await self.chats.set_lead(self.tid, self.rows[2]["id"])
        def send(source, target, **kw):
            return self.invoke(args=dict(self.question, session=source + ":@" + target), **kw)

        old = self.turn(2)
        for target in ("claude", "codex"):
            await send(old, target)
        current = self.turn(2)
        for i in (0, 1):
            self.logs[i].append(dict(role="assistant", text="OK", phase="final_answer"))
        for _ in range(5):
            await self.relay._poll()
        self.assertEqual([x["status"] for x in self.relay.items], ["delivered"] * 2)
        reply = self.relay._prompt_address(self.logs[2][-1]["text"])[0]
        earlier = self.relay._prompt_address(self.logs[2][-2]["text"])[0]
        for source in (old, current, reply):
            await send(source, "codex", error=True)
        self.logs[2].insert(-1, dict(role="user", text="Continue.\n" + task_rules.lead_guidance(self.tid)))
        await send(old, "codex", error=True)
        self.assertEqual(len(self.sent), 4)
        for target in ("codex", "claude"):
            fresh = await send(current, target)
            self.assertEqual(fresh["status"], "waiting")
            self.assertNotIn("duplicate", fresh)
            for address in (earlier, reply):
                retry = await send(address, target)
                self.assertTrue(retry["duplicate"])
                self.assertEqual(retry["id"], fresh["id"])
        self.assertEqual(len(self.sent), 6)
        self.assertFalse(self.launches)

    async def test_relay_cannot_reassign_after_change_of_lead_task_or_reply(self):
        original, latest = await self.lead_reply()
        args = dict(self.question, session=latest + ":@codex")
        for prompt in ("[AIHub task T-9999] unrelated", "[AIHub discussion test]", "[AIHub call c1]"):
            self.logs[2].append(dict(role="user", text=prompt))
            self.logs[2].append(dict(role="user", text="Continue."))
            await self.invoke(args=args, error=True)
            del self.logs[2][-2:]
        self.logs[2].append(dict(role="user", text="Continue."))
        header = self.logs[2][-2]["text"]
        self.logs[2][-2]["text"] = header.replace("[AIHub reply ", "[AIHub reply fake")
        await self.invoke(args=args, error=True)
        self.logs[2][-2]["text"] = header
        await self.invoke(args=dict(source=latest, preset="codex", node="mac", text="new", wait=False), error=True)
        self.assertFalse(self.launches)
        await self.chats.set_lead(self.tid, self.rows[0]["id"])
        for address in (latest, original):
            await self.invoke(args=dict(args, session=address + ":@codex"), error=True)
        self.assertFalse(self.wakes)
        self.assertEqual([i for i, _ in self.sent], [0, 2])

    async def test_web_sleep_history_then_mcp_wake_without_message(self):
        self.hub.tasks.update(self.tid, {}, task_chat_roles={self.target: "reviewer"})
        await self.chats.set_lead(self.tid, self.target)
        live = await self.chats._find(self.tid, "@codex")
        self.assertTrue(live["can_sleep"])
        req = SimpleNamespace(match_info=dict(tid=self.tid, participant=self.target), json=AsyncMock(return_value={}))
        result = json.loads((await self.hub.r_task_chat_sleep(req)).text)
        member = next(m for m in result["participants"] if m["id"] == self.target)
        self.assertTrue(member["sleeping"] and member["resume_available"] and member["history_available"])
        self.assertEqual(member["state"], "changed")
        self.hub.idle_sessions = IdleSessions(self.hub, self.data)
        brief = await self.chats.task_brief(self.tid)
        info = next(m for m in brief["members"] if m["handle"] == "@codex")
        self.assertEqual(info["state"], "sleeping")
        self.assertEqual((await self.chats.read_member(self.tid, "@codex"))["messages"], self.logs[1])
        self.assertEqual(self.wakes, [])
        woke = await self.invoke("wake_agent", self.args)
        self.assertTrue(woke["woken"])
        self.assertFalse(woke["sent"])
        self.assertFalse((await self.invoke("wake_agent", self.args))["woken"])
        self.assertEqual(self.wakes, [1])
        self.assertEqual(self.sent, [])
        fresh = await self.chats._find(self.tid, "@codex")
        self.assertEqual((fresh["id"], fresh["role"], fresh["lead"]), (self.target, "reviewer", True))
        self.assertIn(live["session"], fresh["previous_sessions"])
        self.assertNotIn("sleeping", fresh)
        self.assertEqual((await self.invoke())["status"], "waiting")
        self.assertEqual([i for i, _ in self.sent], [1])

    async def test_concurrent_wakes_do_not_start_two_terminals(self):
        await self.idle.sleep(self.tid, self.target)
        entered, release = asyncio.Event(), asyncio.Event()

        async def hold():
            entered.set()
            await release.wait()

        self.after_launch = hold
        first = asyncio.create_task(self.invoke("wake_agent", self.args))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await self.invoke("wake_agent", self.args, error=True)
        finally:
            release.set()
        self.assertTrue((await first)["woken"])
        self.assertEqual(self.wakes, [1])
        self.assertFalse(self.sent)

    async def test_unlink_forgets_sleep(self):
        await self.idle.sleep(self.tid, self.target)
        await self.chats.remove(self.tid, self.target)
        self.assertFalse(list(self.idle.directory.iterdir()))
        await self.invoke("wake_agent", self.args, error=True)
        self.assertFalse(self.wakes)

    async def test_full_hub_does_not_wake_or_send(self):
        await self.idle.sleep(self.tid, self.target)
        with patch.object(self.hub.calls, "max_concurrent", 0):
            result = await self.invoke(error=True)
        self.assertIn("not queued", result["content"][0]["text"])
        self.assertFalse(self.wakes)
        self.assertFalse(self.sent)
        self.assertEqual((await self.invoke())["status"], "waiting")
        self.assertEqual(self.wakes, [1])

    async def test_auto_sleep_and_directed_wake_only_once(self):
        self.state[0] = "busy"
        self.state[2] = "attention"
        await self.idle.sweep()
        self.assertEqual(self.closed, [(1, True)])
        self.assertEqual((await self.invoke())["status"], "waiting")
        self.assertTrue((await self.invoke())["duplicate"])
        self.assertEqual(self.wakes, [1])
        self.assertEqual([i for i, _ in self.sent], [1])
        with self.assertRaises(TaskChatConflict):
            await self.idle.sleep(self.tid, self.target)
        self.logs[1].append(dict(role="assistant", phase="final_answer", text="Reviewed."))
        self.state[0] = "idle"
        for _ in range(2):
            await self.relay.advance(self.relay.items[0])
        self.assertEqual(self.relay.items[0]["status"], "delivered")
        await self.idle.sleep(self.tid, self.target)
        await self.invoke(error=True)  # A reply cannot authorize another delegation.
        self.assertEqual(self.wakes, [1])

    async def test_first_wake_by_task_and_handle_after_all_members_sleep(self):
        await self.idle.sweep()
        self.assertEqual(self.asleep, {0, 1, 2})
        args = dict(id=self.tid, member="@agy")
        await self.invoke("wake_agent", dict(args, text="Should not send"), error=True)
        await self.invoke("wake_agent", dict(args, member="tmux:%2"), error=True)
        with patch.dict(self.ctx, node="mac"):
            await self.invoke("wake_agent", args, error=True)
        self.assertTrue((await self.invoke("wake_agent", args))["woken"])
        self.assertEqual(self.wakes, [2])
        self.assertFalse(self.sent)

    async def test_permissions_and_closed_unrelated_chats(self):
        with patch.object(self.ctx["policy"], "allow", {"read", "tasks", "send"}):
            await self.idle.sleep(self.tid, self.target)
            await self.invoke(error=True)
            await self.invoke("wake_agent", self.args, error=True)
        with patch.dict(self.ctx, caller="mac/tmux:%2"):
            await self.invoke("wake_agent", self.args, error=True)
        self.idle.forget(self.task, self.rows[1])
        await self.invoke("wake_agent", self.args, error=True)
        await self.invoke(error=True)
        self.assertFalse(self.wakes or self.sent)

    async def test_changed_task_while_resuming_never_gets_text(self):
        await self.idle.sleep(self.tid, self.target)
        async def changed():
            self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        self.after_launch = changed
        await self.invoke(error=True)
        self.assertEqual(self.wakes, [1])
        self.assertFalse(self.sent)

    async def test_busy_calls_file_owners_and_discussions_protect_sleep(self):
        key = ("mac", self.rows[1]["session"])
        self.chats._sending[key] = self.tid
        with self.assertRaises(TaskChatConflict):
            await self.idle.sleep(self.tid, self.target)
        self.chats._sending.clear()
        self.hub.calls.active["a"] = SimpleNamespace(target=("mac", "tmux:%0"), caller=key, chain=[])
        with self.assertRaises(TaskChatConflict):
            await self.idle.sleep(self.tid, self.target)
        self.hub.calls.active.clear()
        owner = dict(self.rows[1], handle="@codex")
        self.relay.claims.change(self.task, owner, "claim", ["sample.py"])
        with self.assertRaises(TaskChatConflict):
            await self.idle.sleep(self.tid, self.target)
        self.relay.claims.change(self.task, owner, "release", ["sample.py"])
        self.hub.discussions.current[self.tid] = dict(state="paused", members=[owner])
        with self.assertRaises(TaskChatConflict):
            await self.idle.sleep(self.tid, self.target)
        self.assertFalse(self.closed)
