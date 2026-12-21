"""Mid-turn Antigravity guidance. All terminal frames and chat entries are synthetic."""
import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

if __package__:
    from . import test_busy_reply_queue as terminal, test_followups as hub
else:
    import test_busy_reply_queue as terminal
    import test_followups as hub


TEXT = "先核对这两项，无需重新运行。"


class GeminiSteer(unittest.IsolatedAsyncioTestCase):
    configure = terminal.BusyReplyQueue.configure
    keys = terminal.BusyReplyQueue.keys

    def setUp(self):
        terminal.BusyReplyQueue.setUp(self)
        self.configure("agy")
        self.enterContext(patch.object(asyncio, "sleep", new=AsyncMock()))
        self.pane["native_busy"] = True
        self.echo = self.frame.replace("> ", "> " + TEXT)
        self.screen.side_effect = [self.frame, self.echo]
        self.on_key = None
        self.pid = "101"

    def props(self, command, *args):
        if command == "send-keys":
            if self.on_key:
                self.on_key()
            return ""
        if args[-1] == "#{pane_pid} #{cursor_x} #{pane_in_mode}":
            return f"{self.pid} 2 0"
        return self.props_value

    async def send(self, mode="steer"):
        self.node._conversation_open = asyncio.Lock()
        return await self.node.rpc_followup(terminal.SID, self.chat, TEXT, mode)

    async def test_no_receipt_from_an_old_duplicate_or_a_stuck_draft(self):
        self.messages.insert(0, dict(role="user", text=TEXT))
        self.on_key = lambda: self.messages.append(dict(role="assistant", text=TEXT))
        self.screen.side_effect = [self.frame] + [self.echo] * 8
        result = await self.send()
        self.assertFalse(result["ok"])
        self.assertEqual(result["delivery"], "unknown")
        self.assertEqual(self.keys(), ["M-m"])
        self.paste.assert_awaited_once()

    async def test_current_step_can_finish_before_native_receipt(self):
        self.messages.append(dict(role="user", text=TEXT))
        self.paste.side_effect = lambda *_: self.messages.append(dict(role="tool", text="In progress"))
        self.on_key = lambda: self.messages.extend([dict(role="assistant", text="Step done"),
                                                    dict(role="user", ts="next", text=TEXT)])
        self.assertEqual((await self.send())["delivery"], "recorded")
        self.assertEqual(self.keys(), ["M-m"])

    async def test_delayed_paste_only_waits_before_first_key(self):
        self.screen.side_effect = [self.frame] * 3 + [self.echo, self.frame, self.frame]
        self.assertEqual((await self.send())["delivery"], "accepted")
        self.paste.assert_awaited_once()
        self.assertEqual(self.keys(), ["M-m"])

    async def test_native_queue_cannot_be_reported_as_current_turn(self):
        frame = self.frame.replace("esc to cancel", "1 queued message")
        self.screen.side_effect = [self.frame, self.echo, frame, frame]
        self.assertEqual(await self.send(), dict(ok=True, followup="steer", delivery="queued"))
        self.assertEqual(self.keys(), ["M-m"])

    async def test_send_immediately_mode_respects_inverted_keys_and_distinct_receipts(self):
        (self.home / "settings.json").write_text(json.dumps(dict(queuedMessages="send-immediately")))
        self.on_key = lambda: self.messages.append(dict(role="user", text=TEXT))
        self.assertEqual((await self.send())["delivery"], "recorded")
        self.on_key = None
        queued = "Queued messages\n" + self.frame
        self.screen.side_effect = [self.frame, self.echo, queued, queued]
        self.assertEqual((await self.send("queue"))["delivery"], "queued")
        self.assertEqual(self.keys(), ["Enter", "M-m"])

    async def test_queue_or_unsafe_terminal_before_paste_preserves_input(self):
        for props, frame in [("0 2 101 1 on agy", self.frame), ("0 2 101 0 off agy", self.frame),
                             ("0 2 101 1 off agy --settings custom.json", self.frame),
                             ("0 2 101 1 off agy", "Queued messages\n" + self.frame),
                             ("0 2 101 1 off agy", self.echo),
                             ("0 2 101 1 off agy", self.frame + "\nEnter to confirm")]:
            self.props_value = props
            self.screen.side_effect = [frame]
            self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()
        self.assertEqual(self.keys(), [])

    async def test_new_user_or_turn_end_during_paste_never_steers(self):
        self.paste.side_effect = lambda *_: self.messages.append(dict(role="user", text="Another task"))
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.paste.side_effect = lambda *_: self.pane.update(conversation_state="idle")
        self.screen.side_effect = [self.frame]
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.assertEqual(self.keys(), [])

    async def test_new_writer_or_mismatching_first_user_not_confirmed(self):
        self.on_key = lambda: self.messages.extend([dict(role="user", text="other"), dict(role="user", text=TEXT)])
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.screen.side_effect = [self.frame, self.echo]
        self.on_key = lambda: setattr(self, "pid", "999")
        self.assertEqual((await self.send())["delivery"], "unknown")
        self.assertEqual(self.keys(), ["M-m", "M-m"])


class GeminiRoutes(unittest.IsolatedAsyncioTestCase):
    setUp = hub.Guidance.setUp

    async def test_receipt_and_mode_must_come_back_from_node(self):
        chat = "agy:" + hub.UID
        self.hub.tasks.update(self.tid, {}, task_chats=[dict(id=self.member, agent="agy", label="gemini",
                              session=hub.SID, kind="tmux", node="mac", binding=chat)])
        for route in ("direct", "task"):
            for value in ("accepted", "queued", "recorded", "", "mismatch"):
                payload = dict(text=TEXT, followup="steer")
                match = dict(node="mac", session=hub.SID)
                if route == "direct":
                    payload.update(expected_chat=chat)
                    call = self.hub.r_send
                else:
                    match["tid"] = self.tid
                    payload.update(participant=self.member)
                    call = self.hub.r_task_chat_message
                req = SimpleNamespace(match_info=match, query={}, content_type="application/json",
                                      json=AsyncMock(return_value=payload))
                result = {"ok": True, "followup": "queue" if value == "mismatch" else "steer"}
                if value:
                    result["delivery"] = "queued" if value == "mismatch" else value
                self.rpc.return_value = result
                response = await call(req)
                data = json.loads(response.body)
                if value in ("", "mismatch"):
                    self.assertEqual(response.status, 409)
                    self.assertEqual(data["delivery"], "unknown")
                else:
                    self.assertEqual(data, result)
