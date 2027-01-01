"""Task-local lead selection through the Mac web router, using synthetic members."""
import unittest
from unittest.mock import AsyncMock, patch

from aihub.chat_context import strip_task_notes
from aihub.local_mac import MacHub

if __package__:
    from . import test_relay_actions as fixtures
else:
    import test_relay_actions as fixtures


class TaskLead(unittest.IsolatedAsyncioTestCase):
    turn = fixtures.RelayActions.turn
    rpc = fixtures.RelayActions.rpc
    request = fixtures.RelayActions.request
    http = fixtures.RelayActions.http

    def setUp(self):
        fixtures.RelayActions.setUp(self)
        self.app = self.hub.app()
        self.app.freeze()
        self.base = f"/api/tasks/{self.tid}"
        self.a, self.b = [row["id"] for row in self.rows[:2]]

    def assert_lead(self, data, expected):
        self.assertEqual([m["id"] for m in data["participants"] if m["lead"]], [expected] if expected else [])

    async def select(self, member):
        self.assert_lead(await self.http(self.base + "/lead", {"participant": member}), member)

    async def test_one_lead_delegates_to_two_members_and_gets_one_reply_each(self):
        await self.select(self.b)
        chats = self.hub.task_chats
        prompt = "Ask Claude and Gemini to review separately."

        async def simulate(method, **kw):
            if method == "send":
                self.assertEqual(kw["session"], self.rows[1]["session"])
                self.logs[1].append(dict(role="user", text=kw["text"]))
                return {"ok": True}
            return await self.rpc(method, **kw)

        with patch.object(self.hub.nodes["mac"], "call", simulate):
            self.assertTrue((await chats.send(self.tid, self.b, prompt))["ok"])
        sent = self.logs[1][-1]["text"]
        self.assertEqual(strip_task_notes(sent), prompt)
        self.assertIn("主控 @codex", sent)
        self.assertIn("续派优先原成员", sent)
        self.assertIn("核实汇总", sent)
        self.assertNotIn("wait=false", sent)
        self.assertIn("get_task", sent)
        rules = (await fixtures.RelayActions.invoke(self, "get_task", {"id": self.tid}))["agent_rules"]
        self.assertIn("一两句话说清目标和限制", rules)
        self.assertIn("wait=false", rules)
        self.assertNotIn("search_codex_history", sent)
        self.assertIn("ask_agent 派本任务队友", sent)
        self.assertIn("内置子代理仅兜底", sent)
        self.assertLessEqual(len(sent) - len(prompt), 185)
        address = self.relay._prompt_address(sent)[0]
        self.assertEqual(sent.count(address), 1)
        self.state[1] = "busy"
        for i in (0, 2):
            args = dict(node="mac", session=address + ":@" + self.rows[i]["agent"], wait=False, text="Review")
            reply = await fixtures.RelayActions.invoke(self, args=args)
            self.assertEqual(reply["status"], "waiting")
            self.logs[i].append(dict(role="assistant", phase="final_answer", text=f"Review {i}"))
        for item in self.relay.items:
            for _ in range(3):
                await self.relay.advance(item)
            self.assertEqual(item["status"], "queued")
        self.assertEqual([i for i, _ in self.sent], [0, 2])
        self.state[1] = "idle"
        for item in self.relay.items:
            for _ in range(3):
                await self.relay.advance(item)
            self.assertEqual(item["status"], "delivered")
        self.assertEqual([i for i, _ in self.sent], [0, 2, 1, 1])
        self.assertEqual({msg.splitlines()[1] for i, msg in self.sent if i == 1}, {"Review 0", "Review 2"})
        for _, msg in self.sent:
            self.assertEqual(msg.count(self.relay._prompt_address(msg)[0]), 1)
            self.assertLess(len(msg.split("[AIHub relay]")[1]), 160)
            self.assertIn("task_files", msg)
            self.assertIn("不增权，勿回调", msg)
            self.assertNotIn("主控", msg)
            self.assertEqual("其余自定" in msg, msg.startswith("[AIHub question "))

    async def test_followups_remind_only_the_selected_lead_without_creating_a_turn_address(self):
        conn = self.hub.nodes["mac"]
        conn.info.update(cli_followups=True, claude_followups=True)
        chats = self.hub.task_chats
        prompt = "再查一下测试结果"
        for row in self.rows:
            await self.select(row["id"])
            for mode in (["steer"] if row["agent"] == "claude" else ["steer", "queue"]):
                rpc = AsyncMock(return_value=dict(ok=True, followup=mode, delivery="accepted"))
                with patch.object(conn, "call", rpc):
                    result = await chats.followup(self.tid, row["id"], "mac", row["session"],
                                                  prompt, mode, row["binding"])
                self.assertTrue(result["ok"])
                sent = rpc.await_args.kwargs["text"]
                self.assertIn("ask_agent", sent)
                self.assertIn("内置子代理仅兜底", sent)
                self.assertNotIn("Return address", sent)
                self.assertEqual(strip_task_notes(sent), prompt)
        for selected, sharing in [(self.b, "on"), (self.a, "off")]:
            await self.select(selected)
            self.hub.tasks.update(self.tid, {"context_sharing": sharing})
            with patch.object(conn, "call", AsyncMock(return_value=dict(ok=True))) as rpc:
                await chats.followup(self.tid, self.a, "mac", self.rows[0]["session"], prompt, "steer")
            self.assertEqual(rpc.await_args.kwargs["text"], prompt)

    async def test_search_hint_only_on_an_explicit_request_and_lead_role_only_for_lead(self):
        await self.select(self.a)
        task = self.hub.tasks.get(self.tid)
        chats = self.hub.task_chats
        members = await chats.participants(self.tid)
        other = members.pop(1)
        links = self.hub.linked_chats
        links.user_request(self.tid, "请搜索之前关于素材的会话")
        note = chats.context_note(task, other, members)
        self.assertNotIn("主控", note)
        self.assertNotIn("续派优先原成员", note)
        self.assertIn("派活简述目标和限制", note)
        self.assertIn("search_codex_history", note)
        self.assertIn("用户原词", note)
        self.assertIn("content=true", note)
        links.user_request(self.tid, "OK")
        note = chats.context_note(task, other, members)
        self.assertNotIn("search_codex_history", note)
        self.assertNotIn("read_linked_chat", note)
        rules = (await fixtures.RelayActions.invoke(self, "get_task", {"id": self.tid}))["agent_rules"]
        self.assertIn("read_linked_chat", rules)

    async def test_persists_across_rename_restart_and_switch_without_assigning_or_sending(self):
        assigned = dict(assignee="cli", assignee_node="mac", assignee_session=self.rows[2]["session"])
        self.hub.tasks.update(self.tid, assigned)
        before = await self.http(self.base + "/chats")
        self.assert_lead(before, "")
        self.assertEqual([m["can_lead"] for m in before["participants"]], [True] * 3)
        await self.select(self.a)
        await self.hub.task_chats.rename(self.tid, self.a, "Coordinator")
        restored = MacHub(dict(workspace=str(self.hub.root), token="web", task_collaboration=True), self.data)
        # No terminals connected after restart. Keep the choice on the exact member.
        self.assert_lead(await restored.task_chats.list(self.tid), self.a)
        await self.select(self.b)
        self.assert_lead(await self.http(self.base + "/chats"), self.b)
        brief = await self.hub.task_chats.task_brief(self.tid)
        self.assertEqual([m["handle"] for m in brief["members"] if m.get("lead")], ["@codex"])
        task = self.hub.tasks.get(self.tid)
        self.assertEqual([m["id"] for m in task["task_chats"] if m.get("lead")], [self.b])
        self.assertEqual({k: task[k] for k in assigned}, assigned)
        self.assertEqual(task["status"], "todo")
        await self.select("")
        self.assert_lead(await self.http(self.base + "/chats"), "")
        self.assertFalse(self.sent)

    async def test_web_only_explicit_choice_and_task_membership(self):
        await self.select(self.a)
        path = self.base + "/lead"
        await self.http(path, {"participant": self.b}, key="cli", denied=True)
        for body in ({}, {"participant": " "}, {"participant": None}, {"participant": False}, {"participant": [self.b]},
                     {"participant": "f" * 32}, {"participant": "@codex"}):
            await self.http(path, body, denied=True)
        other = self.hub.tasks.create(dict(title="Elsewhere", project="demo"))["id"]
        await self.http(f"/api/tasks/{other}/lead", {"participant": self.b}, denied=True)
        self.assert_lead(await self.http(self.base + "/chats"), self.a)

    async def test_disabling_sharing_or_collaboration_preserves_target_but_only_allows_clear(self):
        for setting, relay in (("off", self.relay), ("on", None)):
            await self.select(self.a)
            self.hub.collaboration = relay
            self.hub.tasks.update(self.tid, {"context_sharing": setting})
            data = await self.http(self.base + "/chats")
            self.assert_lead(data, self.a)
            self.assertFalse(any(m["can_lead"] for m in data["participants"]))
            await self.http(self.base + "/lead", {"participant": self.b}, denied=True)
            self.assert_lead(await self.http(self.base + "/chats"), self.a)
            await self.select("")
            self.hub.tasks.update(self.tid, {"context_sharing": "on"})
            self.hub.collaboration = self.relay

    async def test_isolated_remote_gui_and_unverified_members_cannot_lead(self):
        rows = [dict(self.rows[0], isolation_id="private"), dict(self.rows[1], node="remote"),
                dict(self.rows[2], kind="gui", binding="e" * 64),
                dict(self.rows[2], id="d" * 32, agent="shell", session="tmux:%4", binding="pane:tmux:%4"),
                dict(self.rows[1], id="e" * 32, session="tmux:%5", binding="codex:unknown")]
        self.hub.tasks.update(self.tid, {}, task_chats=rows)
        members = (await self.http(self.base + "/chats"))["participants"]
        self.assertEqual(len(members), len(rows))
        for m in members:
            self.assertFalse(m["can_lead"])
            await self.http(self.base + "/lead", {"participant": m["id"]}, denied=True)

    async def test_implicit_assignee_must_first_be_linked(self):
        row = self.rows[0]
        session = dict(row, id=row["session"], transcript="/mock/" + row["binding"].split(":")[1] + ".jsonl")
        self.hub.tasks.update(self.tid, dict(assignee_node="mac", assignee_session=session["id"]),
                              task_chats=self.rows[1:])
        with patch.object(self.hub, "list_sessions", AsyncMock(return_value=[session])):
            members = (await self.http(self.base + "/chats"))["participants"]
            implicit, = [m for m in members if m["session"] == session["id"]]
            self.assertFalse(implicit["can_lead"])
            await self.http(self.base + "/lead", {"participant": implicit["id"]}, denied=True)

    async def test_inflight_resume_cannot_revert_selection_and_removal_clears_it(self):
        chats = self.hub.task_chats
        await self.select(self.a)
        old_a = await chats._member(self.tid, self.a)
        old_b = await chats._member(self.tid, self.b)
        await self.select(self.b)
        for old in (old_a, old_b):
            chats._save_member(self.tid, dict(old, model="changed"), previous_session=old["session"])
        self.assert_lead(await chats.list(self.tid), self.b)
        self.assert_lead(await chats.remove(self.tid, self.b), "")
        await self.http(self.base + "/lead", {"participant": self.b}, denied=True)
        self.assertFalse(self.sent)

    async def test_new_conversation_reusing_same_member_id_does_not_inherit_lead(self):
        await self.select(self.a)
        chats = self.hub.task_chats
        row = await chats._member(self.tid, self.a)
        replacement = dict(row, binding="claude:11111111-1111-1111-1111-111111111111")
        self.rows[0] = replacement
        chats._save_member(self.tid, replacement, replacing=self.a)
        self.assert_lead(await chats.list(self.tid), "")
