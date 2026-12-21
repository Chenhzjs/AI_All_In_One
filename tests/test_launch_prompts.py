"""First-run menus are only actionable on the exact new terminal, before its log opens."""
import asyncio
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from aihub import tmux
from aihub.launch_prompts import LaunchPrompts, identity, trust_keys
from aihub.task_chats import TaskChatConflict

if __package__:
    from . import test_task_child as child
else:
    import test_task_child as child


def agy(folder):
    return f"""Accessing workspace:

{folder}

Do you trust the contents of this project?
Antigravity CLI requires permission to read, edit, and execute files here.

> Yes, I trust this folder
  No, exit

↑/↓ Navigate · enter Confirm
              Gemini Example · high"""


def claude(folder):
    return f"""──────────────────
Accessing workspace:
 {folder}
 Quick safety check: Is this a project you created or one you trust? If not, take a moment to
 review what's in this folder first.
 Claude Code'll be able to read, edit, and execute files here.
 Security guide
 ❯ No, exit
   Yes, I trust this folder
 Enter to confirm · Esc to cancel"""


class Startup(unittest.IsolatedAsyncioTestCase):
    turn = child.TaskChild.turn
    pane = child.TaskChild.pane
    invoke = child.TaskChild.invoke

    def setUp(self):
        child.TaskChild.setUp(self)
        self.hub.nodes["mac"].info["launch_prompts"] = True
        self.prompts = self.hub.launch_prompts
        self.project = self.project.resolve()
        self.screen = agy(self.project)
        self.keys = []
        self.pid = "123"
        self.sync = "0"
        self.ready = False
        self.presented = asyncio.Event()
        self.enterContext(patch.object(tmux, "run", self.run_tmux))
        self.enterContext(patch.object(tmux, "capture", self.capture))

    async def rpc(self, method, **kw):
        res = await child.TaskChild.rpc(self, method, **kw)
        if method == "launch":
            res["transcript"] = None
            self.agent, self.name = kw["preset"], kw["name"]
            self.folder = kw["cwd"]
        elif method == "list_sessions" and len(res) > 3:
            if self.ready:
                log = self.data / res[-1]["transcript"].lstrip("/")
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_text("{}", encoding="utf-8")
                res[-1]["transcript"] = str(log)
            else:
                res[-1]["transcript"] = None
        return res

    async def run_tmux(self, cmd, *args):
        if cmd == "display-message":
            return "\t".join([args[2], self.name, self.pid, "100", self.folder, self.agent,
                              "0", "0", "1", self.sync, "0"])
        self.assertEqual(cmd, "send-keys")
        self.keys.append(args[-1])
        if args[-1] == "Down":
            self.screen = self.screen.replace("❯ No", "No").replace("Yes,", "❯ Yes,")
        if args[-1] == "Enter":
            self.ready = True

    async def capture(self, ref, lines):
        self.presented.set()
        return self.screen

    async def launch(self, preset="agy"):
        self.started = asyncio.create_task(self.hub.task_chats.start(self.tid, "mac", preset))
        self.addAsyncCleanup(self.cancel)
        await asyncio.wait_for(self.presented.wait(), 2)
        return self.prompts.view(self.task)["launch_prompts"][0]

    async def cancel(self):
        self.started.cancel()
        await asyncio.gather(self.started, return_exceptions=True)

    def test_codex_trust_menu_is_distinct_from_update_and_tool_menus(self):
        menu = f"""Folder access
 {self.project}

 Trust this folder? Codex can read, edit, and run files here, subject to your permission settings. Folder settings can run code automatically, even without a model request. Continue only if you
 trust these files. Your trust decision will be saved.

› 1. Trust and continue
  2. Back to Agent Command Center

  enter continue · esc back · ⌃c quit"""
        self.assertEqual(trust_keys("codex", str(self.project), menu), ("Enter",))
        for label in ("Update now", "Allow for this session", "Always allow"):
            self.assertFalse(trust_keys("codex", str(self.project), menu.replace("Trust and continue", label)))

    def test_strict_menu_and_path(self):
        self.assertEqual(trust_keys("agy", str(self.project), self.screen), ("Enter",))
        for screen in (self.screen.replace("Yes,", "No,"), self.screen.replace(str(self.project), "/other"),
                       self.screen + "\n Allow for this session", self.screen.replace("> Yes", "  Yes"),
                       self.screen.replace("No, exit", "Always allow"), "Proceed?"):
            self.assertFalse(trust_keys("agy", str(self.project), screen))
        self.assertFalse(trust_keys("codex", str(self.project), self.screen))

    async def test_wait_before_binding_and_remember_only_this_project(self):
        prompt = await self.launch()
        self.assertTrue(prompt["remember"])
        self.assertEqual(len(self.hub.tasks.get(self.tid)["task_chats"]), 3)
        with self.assertRaises(TaskChatConflict):
            await self.hub.task_chats.start(self.tid, "mac", "agy")
        self.assertEqual(len(self.launches), 1)
        await self.prompts.decide(self.tid, prompt["id"], {"action":"remember"})
        self.assertEqual(self.keys, ["Enter"])
        with self.assertRaises(TaskChatConflict):
            await self.prompts.decide(self.tid, prompt["id"], {"action":"trust"})
        self.assertEqual(self.keys, ["Enter"])
        await asyncio.wait_for(self.started, 4)
        self.assertEqual(len(self.hub.tasks.get(self.tid)["task_chats"]), 4)
        self.assertFalse(self.prompts.pending)
        restored = LaunchPrompts(self.hub, self.data)
        self.assertEqual(restored.trusted(self.task), str(self.project))
        self.assertEqual(restored.trusted(dict(self.task, project="other")), "")
        self.assertEqual(restored.path.stat().st_mode & 0o777, 0o600)
        await restored.decide(self.tid, "project", {"action":"forget", "folder":str(self.project)})
        self.assertEqual(self.prompts.trusted(self.task), "")

    async def test_saved_choice_on_mcp_child_rechecks_negative_default(self):
        self.prompts._save({str(self.project):identity(self.project)})
        self.screen = claude(self.project)
        await self.invoke(args=dict(self.args, preset="claude"))
        self.assertEqual(self.keys, ["Down", "Enter"])
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(len(self.hub.tasks.get(self.tid)["task_chats"]), 4)

    async def test_claude_ambiguous_selection_stops_before_enter(self):
        self.screen = claude(self.project)
        prompt = await self.launch("claude")
        with patch.object(tmux, "capture", AsyncMock(side_effect=[self.screen, "Run this tool?"])):
            with self.assertRaises(TaskChatConflict):
                await self.prompts.decide(self.tid, prompt["id"], {"action":"remember"})
        self.assertEqual(self.keys, ["Down"])
        self.assertFalse(self.prompts.trusted(self.task))

    async def test_changed_prompt_and_typed_input_are_never_approved(self):
        prompt = await self.launch()
        self.screen = "Always allow?\n > Yes"
        with self.assertRaises(TaskChatConflict):
            await self.prompts.decide(self.tid, prompt["id"], {"action":"trust"})
        self.assertFalse(self.keys)

    async def test_changed_pid_and_project_stop_trust(self):
        prompt = await self.launch()
        self.pid = "456"
        with self.assertRaises(TaskChatConflict):
            await self.prompts.decide(self.tid, prompt["id"], {"action":"remember"})
        self.pid = "123"
        self.project.rename(self.project.with_name("previous"))
        self.project.mkdir()
        with self.assertRaises(TaskChatConflict):
            await self.prompts.decide(self.tid, prompt["id"], {"action":"remember"})
        self.assertFalse(self.keys)

    async def test_synchronized_terminal_read_only_even_with_saved_approval(self):
        self.prompts._save({str(self.project):identity(self.project)})
        self.sync = "1"
        prompt = await self.launch()
        self.assertEqual(prompt["kind"], "attention")
        with self.assertRaises(TaskChatConflict):
            await self.prompts.decide(self.tid, prompt["id"], {"action":"trust"})
        self.assertFalse(self.keys)

    async def test_no_inheritance_for_subdirectory_or_symlink(self):
        nested = self.project / "nested"
        nested.mkdir()
        alias = self.project / "alias"
        alias.symlink_to(nested)
        self.assertIsNone(identity(alias))
        self.prompts._save({str(self.project):identity(self.project)})
        self.screen = agy(nested)
        self.started = asyncio.create_task(self.invoke(args=dict(self.args, preset="agy", cwd="nested")))
        self.addAsyncCleanup(self.cancel)
        await asyncio.wait_for(self.presented.wait(), 2)
        prompt, = self.prompts.view(self.task)["launch_prompts"]
        self.assertFalse(prompt["remember"])
        self.assertEqual(prompt["kind"], "trust")
        self.assertFalse(self.keys)
