"""Exercise launch and native resume arguments without starting provider clients."""
import asyncio
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import patch

from aihub import agent_settings, followups, tmux
from aihub.launch_permissions import MODES, StartPermissions
from aihub.local_mac import MacNode


class LocalLaunchPermissions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.node = MacNode.__new__(MacNode)
        self.node.name = "mac"
        self.node.cfg = {"workspace": str(self.data / "workspace")}
        self.node.presets = {"claude": "claude --mcp-config /fixture/config.json", "agy": "agy"}
        self.node._options = {p: {"agent": p} for p in self.node.presets}
        self.node._conversation_open = asyncio.Lock()
        self.node.start_permissions = {k: StartPermissions(self.data, k) for k in MODES}
        self.launch = self.enterContext(patch.object(tmux, "launch", return_value={"id": "tmux:%3"}))

    async def test_full_launch_single_override_and_verified_resume_command(self):
        with patch.object(Path, "home", return_value=self.data), \
                patch.object(agent_settings, "_help_text", return_value="  --settings  options\n  --agent  name"):
            self.node.presets["agy"] = agent_settings.agy_interactive_preset("agy", self.data)
        thread = "00000000-0000-4000-8000-000000000001"
        for agent, resume, flags in (("agy", "--conversation", ["--dangerously-skip-permissions"]),
                                     ("claude", "--resume", ["--permission-mode", "bypassPermissions"])):
            with self.subTest(agent=agent):
                policy = self.node.start_permissions[agent]
                policy.save("full")
                preset = shlex.split(self.node.presets[agent])
                self.assertEqual("--agent" in preset, agent == "agy")
                result = await self.node.rpc_launch(agent, ".", prompt="Example")
                self.assertEqual(shlex.split(self.launch.await_args.args[0]), preset + flags)
                self.assertEqual(self.launch.await_args.args[2], "Example")
                self.assertEqual(result["launch_permissions"]["approval"], "auto-approve")
                for key, mode in MODES[agent].items():
                    result = await self.node.rpc_launch(agent, ".", permissions=key)
                    self.assertEqual(shlex.split(self.launch.await_args.args[0]), preset + list(mode.flags))
                    self.assertEqual(result["launch_permissions"]["mode"], mode.label)
                    self.assertEqual(policy.value, "full")
                meta = dict(agent=agent, cwd=".", conversation=agent + ":" + thread)
                with patch.object(self.node, "_conversation_pane", return_value=None), \
                        patch.object(tmux, "available", return_value=True), \
                        patch.object(self.node, "_open_conversation", return_value={}) as opened:
                    await self.node._resolve_tmux_conversation(meta, True)
                    self.assertEqual(shlex.split(opened.await_args.args[1]), preset + [resume, thread] + flags)
                with patch.object(self.node, "_conversation_pane", return_value={"id": "tmux:%2"}), \
                        patch.object(self.node, "_open_conversation") as opened:
                    await self.node._resolve_tmux_conversation(meta, True)
                    opened.assert_not_awaited()

    async def test_controlled_flags_are_independent_of_model_and_no_raw_cli_input(self):
        self.node.start_permissions["agy"].save("full")
        await self.node.rpc_launch("agy", ".", model="gemini-0-example")
        self.assertEqual(shlex.split(self.launch.await_args.args[0]),
                         ["agy", "--dangerously-skip-permissions", "--model", "gemini-0-example"])
        for key in ("ask", "full --settings /tmp/ignored", True):
            with self.assertRaises(ValueError):
                await self.node.rpc_launch("agy", ".", permissions=key)
        self.launch.assert_awaited_once()
        self.assertEqual(self.node.start_permissions["claude"].value, "")
        self.assertEqual(self.node.start_permissions["codex"].value, "")

    def test_only_exact_claude_footer_after_a_rule_can_accompany_a_verified_paste(self):
        screen = "──────\n❯ hello\n──────\n⏵⏵ bypass permissions on (shift+tab to cycle)"
        self.assertEqual(followups.composer_state(screen, "claude", "hello"), "full")
        for bad in (screen + "\nPress Enter to confirm", screen.replace("hello", "edited"),
                    screen.replace("on (", "off ("), screen.replace("──────", "extra")):
            self.assertNotEqual(followups.composer_state(bad, "claude", "hello"), "full")


class SurveySettings(unittest.IsolatedAsyncioTestCase):
    def test_progress_profile_is_opt_in_and_stable(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=root))
        help_text = self.enterContext(patch.object(agent_settings, "_help_text", return_value="  --agent  name"))
        self.assertEqual(agent_settings.agy_interactive_preset("agy"), "agy")
        help_text.return_value = " --settings  options\n --agentview  view"
        self.assertNotIn("--agent", agent_settings.agy_interactive_preset("agy", root))
        self.assertFalse((root / ".gemini").exists())
        help_text.return_value += "\n --agent  name"
        preset = agent_settings.agy_interactive_preset("agy", root)
        args = shlex.split(preset)
        self.assertEqual(args[:-1], ["agy", *agent_settings.AGY_NO_SURVEY, "--agent"])
        self.assertFalse(followups._custom_agy_settings(preset))
        folder = root / ".gemini/config/agents"
        profile = folder / (args[-1] + ".md")
        content = profile.read_text(encoding="utf-8")
        for expected in ("name: " + args[-1], "mainAgent: true", "subagent: false", "model: inherit",
                         "inheritMcp: true", "公开回复", "60 秒", "简单任务"):
            self.assertIn(expected, content)
        profile.write_text(content + "\nExtra rule", encoding="utf-8")
        self.assertEqual(agent_settings.agy_interactive_preset("agy", root), preset)
        self.assertTrue(profile.read_text(encoding="utf-8").endswith("Extra rule"))
        self.assertEqual(list(folder.iterdir()), [profile])
        self.assertFalse((root / ".gemini/antigravity-cli/settings.json").exists())
        (root / "agy-progress-name").write_text("../other")
        with self.assertLogs(agent_settings.__name__, level="WARNING"):
            self.assertEqual(shlex.split(agent_settings.agy_interactive_preset("agy", root)), args[:3])

    async def test_mac_preserves_gemini_identity_and_prompt_on_resume(self):
        self.enterContext(patch.object(tmux, "pane_info", return_value={}))
        self.enterContext(patch.object(agent_settings, "mac_mcp_server", return_value={}))
        run = self.enterContext(patch.object(tmux, "run", return_value="%3"))
        base = ["agy", *agent_settings.AGY_NO_SURVEY]
        profile = ["--agent", "aihub-progress-0123456789ab"]
        resume = ["--conversation", "sample"]
        custom = ["--agent", "my-agent"]
        for options, prompt, expected in (
                (profile, "Sample", profile + ["--prompt-interactive", "Sample"]),
                (profile + resume, "", resume),
                (custom + resume, "", custom + resume)):
            run.reset_mock()
            await tmux.launch(shlex.join(base + options), ".", prompt, node="mac")
            self.assertEqual(shlex.split(run.await_args_list[0].args[-1]), base + expected)
            self.assertFalse(any(call.args[0] == "send-keys" for call in run.await_args_list))

    async def test_mac_uses_scoped_survey_controls_without_changing_permissions(self):
        with patch.object(agent_settings, "_help_text", return_value="  --settings    Session settings"):
            preset = agent_settings.agy_interactive_preset("/example path/agy")
        with patch.object(agent_settings, "_help_text", return_value="  --model  Model"):
            self.assertEqual(agent_settings.agy_interactive_preset("agy"), "agy")
        self.enterContext(patch.object(tmux, "pane_info", return_value={}))
        self.enterContext(patch.object(agent_settings, "mac_mcp_server", return_value={}))
        run = self.enterContext(patch.object(tmux, "run", return_value="%3"))
        for agent in ("agy", "claude", "codex"):
            for resume in (False, True):
                run.reset_mock()
                cmd = preset if agent == "agy" else agent
                if resume:
                    cmd += " " + {"agy": "--conversation", "claude": "--resume", "codex": "resume"}[agent] + " example"
                await tmux.launch(cmd, ".", "" if resume else "Sample", node="mac")
                launch = run.await_args_list[0].args
                self.assertEqual(launch[0], "new-session")
                self.assertEqual("CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY=1" in launch, agent == "claude")
                argv = shlex.split(launch[-1])
                if agent == "agy":
                    self.assertEqual(argv[:3], ["/example path/agy", "--settings", '{"showFeedbackSurvey":false}'])
                    self.assertEqual(argv[3:], ["--conversation", "example"] if resume else ["--prompt-interactive", "Sample"])
                else:
                    self.assertNotIn("--settings", argv)
                    self.assertNotIn("feedback.enabled=false", argv)
