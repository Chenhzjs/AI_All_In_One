"""Sleep RPC guards with synthetic transcripts and a fake tmux server."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aihub import session_sleep, tmux, transcripts
from aihub.local_mac import MacNode


UID = "11111111-1111-4111-8111-111111111111"
SID = "tmux:%13"
RULE = "─" * 40
FRAME = {"codex": f"{RULE}\n» Ask Codex to do anything\n{RULE}\nGPT-0 Sample\n? for shortcuts",
         "claude": f"{RULE}\n❯ \n{RULE}\n⏵⏵ auto mode on (shift+tab to cycle)",
         "agy": f"{RULE}\n> \n{RULE}\n? for shortcuts    Gemini 0"}


class SleepConversation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.log = self.root / "test.jsonl"
        self.log.write_text('{"test":true}\n')
        self.old = int(time.time()) - session_sleep.IDLE_SECONDS - 10
        os.utime(self.log, (self.old, self.old))
        self.node = MacNode.__new__(MacNode)
        self.node.cfg = {"workspace": str(self.root / "workspace")}
        self.node.name = "mac"
        self.node._conversation_open = asyncio.Lock()
        self.enterContext(patch.object(tmux, "available", return_value=True))
        self.enterContext(patch.object(tmux, "run", side_effect=self.run_tmux))
        self.enterContext(patch.object(tmux, "capture", side_effect=lambda *_: self.screen))
        self.which = self.enterContext(patch.object(session_sleep.shutil, "which", return_value="/fixture/bin"))
        self.resolve = self.enterContext(patch.object(transcripts, "resolve_conversation"))
        self.panes = self.enterContext(patch.object(tmux, "list_panes"))
        self.configure("codex")

    def configure(self, agent, name=None):
        self.node.presets = {agent: agent}
        self.chat = agent + ":" + UID
        self.name = name or "t-0010-" + agent + "-" + "e" * 16
        self.meta = dict(agent=agent, path=str(self.log), cwd=str(self.root), conversation=self.chat)
        self.pane = dict(agent=agent, transcript=str(self.log), cwd=str(self.root), name=self.name + ":0.0",
                         id=SID, pane="%13", conversation=self.chat, conversation_state="idle", attached=False,
                         conversation_alive=True)
        self.resolve.return_value = self.meta
        self.panes.return_value = [self.pane]
        self.stamp = ["%13", self.name, agent, "1", "1", "0", "0", "0", "0", "0",
                      "1245", str(self.old), str(self.old), "2"]
        self.owner = "AIHUB_CALLER=mac/" + self.name
        self.screen = FRAME[agent]
        self.closed = False
        self.before_close = None

    def run_tmux(self, op, *args):
        self.assertTrue(self.node._conversation_open.locked())
        if op == "display-message":
            return "0 2" if args[-1] == "#{pane_in_mode} #{cursor_x}" else "|".join(self.stamp)
        if op == "show-environment":
            self.assertEqual(args, ("-t", self.name, "AIHUB_CALLER"))
            return self.owner
        self.assertEqual(op, "if-shell")
        self.assertEqual(args[:3], ("-F", "-t", "%13"))
        self.assertEqual(args[-2:], ("kill-pane -t %13", "display-message -p changed"))
        if self.before_close:
            self.before_close()
        if args[3] != "#{==:" + session_sleep._STAMP + "," + "|".join(self.stamp) + "}":
            return "changed\n"
        self.closed = True
        return ""

    async def sleep(self, automatic=False):
        return await self.node.rpc_sleep_conversation(SID, self.chat, automatic)

    async def refused(self, automatic=False):
        with self.assertRaises(ValueError):
            await self.sleep(automatic)
        self.assertFalse(self.closed)

    async def test_all_three_managed_clients_keep_log_and_check_exact_native_chat(self):
        for agent in FRAME:
            for name in (None, agent + "-resume-" + UID, agent + "-0102-030405-abcdef01"):
                with self.subTest(agent=agent, name=name):
                    self.configure(agent, name)
                    self.assertEqual(await self.sleep(True), {"ok": True})
                    self.assertTrue(self.closed)
                    self.resolve.assert_called_with(self.chat)
                    self.panes.assert_awaited_with(verify_conversations=True)
                    self.assertTrue(self.log.is_file())

    async def test_claude_permissions_footer_keeps_draft_and_approval_checks(self):
        self.configure("claude")
        self.screen = self.screen.replace("auto mode", "bypass permissions")
        session_sleep._check_input("claude", self.screen, 2)
        for screen in (self.screen.replace("❯ ", "❯ draft"), self.screen + "\nEnter to confirm"):
            with self.assertRaises(ValueError):
                session_sleep._check_input("claude", screen, 2)

    async def test_only_automatic_sleep_needs_both_terminal_and_log_idle_for_a_day(self):
        for index in (11, 12):
            self.configure("codex")
            self.stamp[index] = str(int(time.time()))
            await self.refused(True)
            await self.sleep()
        self.configure("codex")
        self.log.touch()
        await self.refused(True)
        await self.sleep()

    async def test_no_drafts_queues_approvals_running_agents_or_background_jobs(self):
        for agent, marker in (("codex", "»"), ("claude", "❯"), ("agy", ">")):
            self.configure(agent)
            for screen in (FRAME[agent].replace(marker, marker + " draft"),
                           FRAME[agent].replace(marker, marker + "\n continued"),
                           FRAME[agent] + "\nEnter to confirm", "Queued messages\n" + FRAME[agent],
                           "1 background terminal\n" + FRAME[agent], FRAME[agent] + " · 1 subagent(s)"):
                with self.subTest(agent=agent, screen=screen):
                    self.screen = screen
                    await self.refused()

    async def test_other_unverified_or_changed_panes_are_never_closed(self):
        for key, value in (("attached", True), ("conversation", "other"), ("native_busy", True),
                           ("conversation_alive", False), ("conversation_state", "busy"),
                           ("conversation_state", "attention"), ("pin_only", True), ("id", "tmux:%1"),
                           ("cwd", "/other"), ("name", "my-terminal:0.0")):
            with self.subTest(field=key), patch.dict(self.pane, {key: value}):
                await self.refused()
        for index in (3, 4, 5, 6, 7, 8, 9, 13):
            self.configure("codex")
            self.stamp[index] = "8"
            await self.refused()
        self.configure("codex")
        self.owner = ""
        await self.refused()
        self.configure("codex")
        self.before_close = lambda: self.stamp.__setitem__(10, "999")
        await self.refused()

    async def test_missing_log_executable_or_private_working_directory(self):
        private = self.root / "isolated"
        private.mkdir()
        with patch.dict(self.meta, cwd=str(private)), patch.dict(self.pane, cwd=str(private)):
            await self.refused()
        self.which.return_value = None
        await self.refused()
        self.which.return_value = "/fixture/bin"
        self.log.unlink()
        await self.refused()
        self.panes.assert_not_awaited()

    async def test_inflight_native_receipt_or_input_blocks_sleep(self):
        receipt = SimpleNamespace(session=SID, confirmed=False, start=time.monotonic(), lifetime=30,
                                  observe=lambda: "unchanged")
        self.node._delivery_receipts = {"ticket": receipt}
        await self.refused()
        self.node._delivery_receipts.clear()
        async with self.node._conversation_open:
            await self.refused()
        ws = AsyncMock()
        msg = dict(id=1, method="keys", params=dict(session=SID, keys=["Enter"]))

        async def held(**_):
            await self.refused()

        self.node.rpc_keys = AsyncMock(side_effect=held)
        await self.node.dispatch(ws, msg)
        self.assertNotIn("error", json.loads(ws.send_str.await_args.args[0]))
        self.assertFalse(self.node._terminal_writes)
        self.node._sleeping = SID
        await self.node.dispatch(ws, msg)
        self.node.rpc_keys.assert_awaited_once()
        self.assertEqual(json.loads(ws.send_str.await_args.args[0])["delivery"], "not_attempted")
