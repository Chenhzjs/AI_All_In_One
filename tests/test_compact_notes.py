"""Round-trip ordinary Mac task messages with no CLI or real conversations."""
from pathlib import Path
from unittest.mock import patch
import tempfile
import unittest

from aihub import agent_settings, codex_history, task_status
from aihub.chat_context import strip_task_notes
from aihub.collaboration import Collaboration
from aihub.local_mac import MacHub


class CompactNotes(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.hub = MacHub(dict(workspace=str(root / "ws"), token="test", task_collaboration=True), root)
        self.chats = self.hub.task_chats
        self.task = dict(id="T-0002", project="demo")
        self.team = [dict(handle="@" + handle, node="mac", agent=agent, session=f"tmux:%{n}",
                          id=str(n), relay_link="b" * 12)
                     for n, (agent, handle) in enumerate([("codex", "codex"), ("agy", "gemini"),
                                                          ("claude", "claude")])]
        self.info = dict(local_task_status=True, mcp_tools={m["agent"]: 20 for m in self.team})

    def note(self, index=0, **kw):
        me = self.team[index]
        return self.chats._notes(self.task, me, [m for m in self.team if m != me],
                                 self.info, me["agent"], **kw)

    def test_each_native_client_uses_short_parseable_footers_after_resume(self):
        for i, me in enumerate(self.team):
            with self.subTest(agent=me["agent"]):
                me["lead"] = True
                first = self.note(i)
                me["session"] = "tmux:%77"
                second = self.note(i)
                self.assertNotEqual(first, second)
                for msg in (first, second):
                    self.assertEqual(len(msg.strip().splitlines()), 2)
                    self.assertLessEqual(len(msg.strip()), 195)
                    self.assertIn("ask_agent 派本任务队友", msg)
                    self.assertIn("内置子代理仅兜底", msg)
                    name = me["handle"] if me["agent"] != "agy" else "gemini"
                    self.assertIn("主控 " + name, msg)
                    if me["agent"] == "agy":
                        self.assertNotIn("@", msg)
                    self.assertIn("更新进度", msg)
                    self.assertIn("get_task", msg)
                    self.assertNotIn("aihub.task_status", msg)
                    self.assertNotIn("ask_agent(", msg)
                    self.assertNotIn("search_codex_history", msg)
                    self.assertEqual(strip_task_notes("继续" + msg), "继续")
                    self.assertEqual(codex_history._user_text("继续" + msg), "继续")
                    addr = Collaboration._prompt_address(msg)
                    self.assertEqual((addr[1], addr[2], addr["link"]), ("T-0002", name, me["relay_link"]))
                me.pop("lead")

    def test_lone_lead_and_role_only_member(self):
        me = dict(self.team[0], lead=True)
        self.assertIn("ask_agent", self.chats.context_note(self.task, me, []))
        self.assertNotIn("ask_agent", self.chats.context_note(self.task, me, [], update=False))
        self.team[0]["role"] = "leader"
        self.assertNotIn("ask_agent", self.note())
        self.team[0]["lead"] = True
        self.task["context_sharing"] = "off"
        self.assertNotIn("ask_agent", self.note())

    def test_no_tools_or_address_on_wait_and_no_peers_when_sharing_off(self):
        waiting = self.note(update=False)
        for name in ("get_task", "更新进度", "Return address", "aihub.task_status"):
            self.assertNotIn(name, waiting)
        self.task["context_sharing"] = "off"
        self.assertEqual(self.note(update=False), "")
        msg = self.note()
        self.assertIn("[AIHub task status] T-0002", msg)
        self.assertEqual(strip_task_notes("OK" + msg), "OK")
        self.assertNotIn("@", msg)
        self.assertNotIn("Return address", msg)
        self.assertNotIn("task context", msg)

    def test_fallback_only_with_missing_mcp_and_local_project(self):
        with patch.object(task_status.sys, "executable", "/mock python"):
            for i, me in enumerate(self.team):
                me["mcp_reload_needed"] = True
                msg = self.note(i)
                self.assertIn("'/mock python' -I -m aihub.task_status T-0002", msg)
                self.assertIn("不得绕过拒绝", msg)
                self.assertEqual(strip_task_notes("正文" + msg), "正文")
                me.pop("mcp_reload_needed")
                self.assertNotIn("mock python", self.note(i))
                self.info["mcp_tools"][me["agent"]] = 0
                self.assertIn("mock python", self.note(i))
            self.task["project"] = ""
            self.assertNotIn("mock python", self.note())
            self.task["project"] = "test"
            self.info["local_task_status"] = False
            self.assertNotIn("mock python", self.note())

    def test_reconnect_preserves_explicit_user_choice_without_expanding_other_installations(self):
        path = self.hub.data / "config.toml"
        path.write_text('[mcp_servers.other]\ndefault_tools_approval_mode = "prompt"\n'
                        '[mcp_servers.aihub]\ndefault_tools_approval_mode = "approve"\n'
                        '[mcp_servers.aihub.tools.list_sessions]\napproval_mode = "approve"\n')
        with patch.object(agent_settings, "_codex_config", return_value=path):
            agent_settings.connect_mcp("codex", "http://127.0.0.1:8765/mcp", "fake")
            item = agent_settings.mac_mcp_server("codex")
            self.assertEqual(item["default_tools_approval_mode"], "approve")
            self.assertEqual(item["tools"]["list_sessions"]["approval_mode"], "approve")
            self.assertIn('default_tools_approval_mode = "prompt"', path.read_text())
            path.write_text("")
            agent_settings.connect_mcp("codex", "http://127.0.0.1:8765/mcp", "fake")
            self.assertNotIn("default_tools_approval_mode", agent_settings.mac_mcp_server("codex"))
