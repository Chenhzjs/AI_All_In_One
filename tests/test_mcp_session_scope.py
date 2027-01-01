"""Raw terminal destinations must not short-circuit Mac task routing."""
import unittest
from unittest.mock import AsyncMock, patch

from aihub import tasks
from aihub.calls import Refused

if __package__:
    from . import test_task_child as fixtures
else:
    import test_task_child as fixtures


class SessionScope(unittest.IsolatedAsyncioTestCase):
    turn = fixtures.TaskChild.turn
    pane = fixtures.TaskChild.pane
    rpc = fixtures.TaskChild.rpc

    def setUp(self):
        fixtures.TaskChild.setUp(self)
        self.hub.send = AsyncMock(return_value={"ok": True})
        self.hub.handoff = AsyncMock(return_value={"ok": True})
        self.args = dict(node="mac", session="tmux:%1", text="review", wait=False)
        self.sender = dict(self.ctx, caller="mac/tmux:%2")
        self.transfer = dict(src_node="mac", src_session="tmux:%2", dst_node="mac", dst_session="tmux:%1")

    async def rejected(self, ctx, **updates):
        for name, wait in (("ask_agent", True), ("ask_agent", False), ("send_to_session", False)):
            with self.assertRaisesRegex(Refused, "task_brief"):
                await self.hub.mcp_tool(name, dict(self.args, wait=wait, **updates), ctx)
        self.hub.send.assert_not_awaited()

    async def test_unidentified_and_ambiguous_caller(self):
        await self.rejected(self.ctx)
        await self.rejected(dict(self.ctx, caller="mac/tmux:%6"))
        panes = await self.hub.list_sessions("mac")
        panes[0]["name"] = "existing-2:1.0"
        with patch.object(self.hub, "list_sessions", return_value=panes):
            await self.rejected(dict(self.ctx, caller="mac/existing-2"))

    async def test_same_task_and_native_chat_allows_notification(self):
        await self.hub.mcp_tool("ask_agent", self.args, self.sender)
        self.hub.send.assert_awaited_once_with("mac", "tmux:%1", "review")
        await self.hub.mcp_tool("handoff", self.transfer, self.sender)
        self.hub.handoff.assert_awaited_once()

    async def test_handoff_must_match_caller_and_task(self):
        for changes in (dict(src_session="tmux:%0"), dict(src_node="remote"), dict(task="T-9999")):
            with self.assertRaisesRegex(Refused, "task_brief"):
                await self.hub.mcp_tool("handoff", dict(self.transfer, **changes), self.sender)
        self.hub.handoff.assert_not_awaited()

    async def test_another_project_and_multi_task_target(self):
        tasks.create_project(self.hub.root, "other")
        other = self.hub.tasks.create(dict(title="Other", project="other"))["id"]
        self.hub.tasks.update(other, {}, task_chats=[self.rows[1]])
        await self.rejected(self.sender)
        self.hub.tasks.update(self.tid, {}, task_chats=[self.rows[0], self.rows[2]])
        await self.rejected(self.sender)
        with self.assertRaisesRegex(Refused, "task_brief"):
            await self.hub.mcp_tool("handoff", self.transfer, self.sender)
        self.hub.handoff.assert_not_awaited()

    async def test_different_tasks_in_same_folder_do_not_share_destinations(self):
        other = self.hub.tasks.create(dict(title="Sibling", project=self.task["project"]))["id"]
        self.hub.tasks.update(other, {}, task_chats=[self.rows[1]])
        self.hub.tasks.update(self.tid, {}, task_chats=[self.rows[0], self.rows[2]])
        await self.rejected(self.sender)
        await self.rejected(self.ctx)
        sessions = await self.hub.mcp_tool("list_sessions", {}, self.ctx)
        self.assertEqual([s["task_ids"] for s in sessions], [[self.tid], [other], [self.tid]])

    async def test_waking_chat_in_new_pane_and_reused_old_pane(self):
        panes = await self.hub.list_sessions("mac")
        panes.append(dict(panes[1], id="tmux:%7", task_ids=["stale"]))
        panes[1]["transcript"] = ""
        with patch.object(self.hub, "list_sessions", return_value=panes):
            await self.rejected(self.sender, session="tmux:%7")
            await self.rejected(self.sender)
            sessions = await self.hub.mcp_tool("list_sessions", {}, self.ctx)
        self.assertEqual([s["task_ids"] for s in sessions], [[self.tid], [], [self.tid], []])
        for row in sessions:
            self.assertFalse({"conversation", "transcript", "binding"} & row.keys())

    async def test_resolution_moved_during_check(self):
        with patch.object(self.hub, "resolve_conversation", return_value=dict(session="tmux:%7", running=True)):
            await self.rejected(self.sender)

    async def test_inconsistent_native_conversation_does_not_advertise_task(self):
        panes = await self.hub.list_sessions("mac")
        panes[1]["conversation"] = self.rows[0]["binding"]
        with patch.object(self.hub, "list_sessions", return_value=panes):
            await self.rejected(self.sender)
            sessions = await self.hub.mcp_tool("list_sessions", {}, self.ctx)
        self.assertEqual(sessions[1]["task_ids"], [])
