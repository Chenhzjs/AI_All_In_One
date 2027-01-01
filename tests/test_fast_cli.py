"""Fast selection and safe session restarts. Only mock clients and fake terminal frames."""
import asyncio
import shlex
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aihub import codex_models, codex_permissions, launch_permissions, node, tmux

MODEL = "gpt-fast-capable"
CHAT = "codex:00000000-0000-4000-8000-000000000001"
META = {"agent": "codex", "conversation": CHAT, "path": "/fixture/log", "cwd": ".", "title": ""}
OPTS = {"agent": "codex", "models": [MODEL, "other"], "fast_models": [MODEL], "default_model": MODEL,
        "default_fast": True, "model_labels": {MODEL: "GPT", "other": "Other"},
        "efforts_by_model": {MODEL: ["high"]}}
PANE = {"id": "tmux:%1", "agent": "codex", "pane": "%1", "conversation_alive": True, "conversation_state": "idle"}
IDLE = "» Ask Codex to do anything\n─────\nGPT-0.1-Example ultra fast · ~ · fixture\n← for agents · ? for shortcuts"


class FastOptions(unittest.TestCase):
    def test_cli_and_cache_tiers_only_advertise_fast_for_eligible_models(self):
        rows = [{"model": MODEL, "serviceTiers": [{"id": "priority"}], "isDefault": True},
                {"slug": "legacy", "additional_speed_tiers": ["fast"]},
                {"slug": "cached", "service_tiers": [{"id": "priority"}]},
                {"model": "other", "additionalSpeedTiers": ["ultrafast"]},
                {"model": "hidden", "hidden": True, "additionalSpeedTiers": ["fast"]}]
        codex_models.catalog.cache_clear()
        self.addCleanup(codex_models.catalog.cache_clear)
        with patch.object(codex_models, "_query", return_value=(rows, {"service_tier": "priority"})):
            opts = codex_models.choices("codex", {})
            self.assertEqual(opts["fast_models"], [MODEL, "legacy", "cached"])
            self.assertIs(opts["default_fast"], True)
            filtered = codex_models.choices("codex", {"models": ["cached", "other"]})
            self.assertEqual(filtered["fast_models"], ["cached"])

    def test_explicit_off_is_not_inheritance_and_defaults_ignore_incompatible_models(self):
        resolve = codex_models.resolve_fast
        self.assertIsNone(resolve(OPTS, MODEL, None))
        self.assertIs(resolve(OPTS, "", False, {"fast": True}), False)
        self.assertIs(resolve(OPTS, MODEL, None, {"fast": False}), False)
        self.assertIsNone(resolve(OPTS, "other", None, {"fast": True}))
        self.assertIsNone(resolve(OPTS, MODEL, None, {"model": "retired", "fast": True}))
        merged = codex_models.with_defaults(OPTS, {"fast": False})
        self.assertIs(merged["cli_default_fast"], True)
        self.assertIs(merged["default_fast"], False)
        for opts, model, flag in [(OPTS, MODEL, 1), (OPTS, "other", True), ({"agent": "agy"}, "", False)]:
            with self.assertRaises(ValueError):
                resolve(opts, model, flag)

    def test_native_tier_only_from_known_footer(self):
        self.assertIs(tmux._codex_fast(IDLE), True)
        self.assertIs(tmux._codex_fast(IDLE.replace(" fast ·", " ·")), False)
        self.assertIsNone(tmux._codex_fast("Earlier text:\nGPT-0.1-Example ultra fast · project"))
        self.assertIsNone(tmux._codex_fast(IDLE.replace(" fast ·", " ultrafast ·")))


class Restart(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.n = node.Node.__new__(node.Node)
        self.n.name, self.n.presets, self.n._options = "test", {"codex": "codex"}, {"codex": OPTS}
        self.n._conversation_open = asyncio.Lock()
        self.enterContext(patch.object(node.transcripts, "resolve_conversation", return_value=META))
        self.enterContext(patch.object(node.shutil, "which", return_value="/fixture/cli"))
        self.pane = self.enterContext(patch.object(self.n, "_conversation_pane", return_value=PANE))
        self.kill = self.enterContext(patch.object(tmux, "kill"))
        self.launch = self.enterContext(patch.object(tmux, "launch", return_value={"id": "tmux:%2"}))
        self.screen = self.enterContext(patch.object(tmux, "capture", return_value=IDLE))
        self.enterContext(patch.object(tmux, "run", return_value="0 2"))
        self.closed = self.enterContext(patch.object(node, "_codex_writer_closed", return_value=True))

    async def test_permission_flags_start_resume_and_preserve_exact_thread(self):
        self.n.start_permissions = {"codex": launch_permissions.StartPermissions(
            Path(self.enterContext(tempfile.TemporaryDirectory())), "codex")}
        self.n.start_permissions["codex"].save("full")
        result = await self.n.rpc_launch("codex", cwd=".", fast=True)
        self.assertEqual(result["launch_permissions"], dict(mode="Full Access", sandbox="danger-full-access",
                                                            approval="never"))
        self.assertEqual(shlex.split(self.launch.await_args.args[0]),
                         ["codex", "--sandbox", "danger-full-access", "--ask-for-approval", "never",
                          "-c", "service_tier=priority"])
        for mode, flags in codex_permissions.FLAGS.items():
            result = await self.n.rpc_launch("codex", cwd=".", permissions=mode)
            self.assertEqual(result["launch_permissions"], codex_permissions.describe(mode))
            self.assertEqual(shlex.split(self.launch.await_args.args[0]), ["codex", *flags])
            self.assertEqual(self.n.start_permissions["codex"].value, "full")
            command = self.n._with_options("codex resume " + CHAT[6:], MODEL, "high", False, permissions=mode)
            self.assertEqual(tmux._codex_resume_thread(command, "codex-resume-" + CHAT[6:]), CHAT)
            self.assertFalse(tmux._codex_resume_thread(command + " --last", "codex-resume-" + CHAT[6:]))
        with self.assertRaises(ValueError):
            await self.n.rpc_launch("codex", cwd=".", permissions="bad --flag")
        self.assertEqual(self.n._with_options("claude"), "claude")
        self.pane.side_effect = [None, dict(PANE, id="tmux:%2")]
        await self.n.rpc_resolve_conversation(CHAT, resume=True)
        self.assertEqual(shlex.split(self.launch.await_args.args[0]),
                         ["codex", "resume", CHAT[6:], *codex_permissions.FLAGS["full"]])

    async def test_launch_and_resume_override_without_mutating_cli_configuration(self):
        await self.n.rpc_launch("codex", cwd=".", fast=False)
        self.assertEqual(shlex.split(self.launch.await_args.args[0]), ["codex", "-c", "service_tier=default"])
        self.closed.side_effect = [False, True]
        self.pane.side_effect = [PANE, dict(PANE, pin_only=True), dict(PANE, id="tmux:%2")]
        res = await self.n.rpc_restart_conversation(PANE["id"], CHAT, model=MODEL, fast=True)
        self.assertEqual((res["session"], res["conversation"], res["ready"]), ("tmux:%2", CHAT, True))
        self.kill.assert_awaited_once_with("%1")
        self.assertEqual(self.closed.call_count, 2)
        self.assertEqual(shlex.split(self.launch.await_args.args[0]),
                         ["codex", "resume", CHAT[6:], "-m", MODEL, "-c", "service_tier=priority"])
        for cmd, value in [("codex", "false"), ("codex", 1), ("agy", True)]:
            with self.assertRaises(ValueError):
                self.n._with_options(cmd, fast=value)

    async def test_local_command_requests_are_explicit_and_keep_the_existing_sandbox(self):
        self.n.start_permissions = {"codex": launch_permissions.StartPermissions(
            Path(self.enterContext(tempfile.TemporaryDirectory())), "codex")}
        self.n.start_permissions["codex"].save("full")
        with self.assertRaises(ValueError):
            await self.n.rpc_restart_conversation(PANE["id"], CHAT, command_requests=True)
        self.n.codex_command_requests = True
        for invalid in ({"reload_mcp": True}, {"fast": True}, {"model": MODEL}):
            with self.assertRaises(ValueError):
                await self.n.rpc_restart_conversation(PANE["id"], CHAT, command_requests=True, **invalid)
        self.kill.assert_not_awaited()
        self.pane.side_effect = [PANE, dict(PANE, id="tmux:%2")]
        await self.n.rpc_restart_conversation(PANE["id"], CHAT, command_requests=True)
        argv = shlex.split(self.launch.await_args.args[0])
        self.assertEqual(argv, ["codex", "resume", CHAT.split(":")[1], "--ask-for-approval",
                                "on-request", "-c", 'approvals_reviewer="user"'])
        self.assertEqual(self.n.presets, {"codex": "codex"})

    async def test_mcp_reload_reuses_native_thread_without_overriding_tier(self):
        self.pane.side_effect = [PANE, dict(PANE, id="tmux:%2")]
        await self.n.rpc_restart_conversation(PANE["id"], CHAT, reload_mcp=True)
        self.assertEqual(shlex.split(self.launch.await_args.args[0]), ["codex", "resume", CHAT[6:]])

    async def test_idle_macos_resume_waiting_for_first_write(self):
        resumed = dict(PANE, id="tmux:%2", pin_only=True, resume_verified=True)
        self.pane.side_effect = [PANE, resumed]
        result = await self.n.rpc_restart_conversation(PANE["id"], CHAT, reload_mcp=True)
        self.assertEqual(result["session"], resumed["id"])
        self.assertTrue(result["ready"])
        self.assertTrue(resumed["pin_only"])

    async def test_unconfirmed_history_cannot_kill_a_resumed_pane(self):
        self.pane.return_value = dict(PANE, pin_only=True, resume_verified=True, transcript="/fixture/log")
        with patch.object(tmux, "transcript_for", return_value=None):
            with self.assertRaisesRegex(ValueError, "on screen"):
                await self.n.rpc_restart_conversation(PANE["id"], CHAT, fast=True)
        self.kill.assert_not_awaited()

    async def test_refuse_stale_busy_or_invalid_restart_before_kill(self):
        for pane in (dict(PANE, id="tmux:%9"), dict(PANE, pin_only=True), dict(PANE, conversation_state="busy"),
                     dict(PANE, conversation_state="attention"), None):
            self.pane.return_value = pane
            with self.assertRaises(ValueError):
                await self.n.rpc_restart_conversation(PANE["id"], CHAT, reload_mcp=True)
        self.pane.return_value = PANE
        for options in [dict(model="other", fast=True), dict(effort="unsupported"), dict(fast="true")]:
            with self.assertRaises(ValueError):
                await self.n.rpc_restart_conversation(PANE["id"], CHAT, **options)
        for screen in [IDLE.replace("Ask Codex to do anything", "unfinished"), "Working (esc to interrupt)\n" + IDLE,
                       "Press Enter to confirm\n" + IDLE, "Queued follow-up inputs\n" + IDLE]:
            self.screen.return_value = screen
            with self.assertRaises(ValueError):
                await self.n.rpc_restart_conversation(PANE["id"], CHAT, fast=True)
        self.kill.assert_not_awaited()
        self.launch.assert_not_awaited()


class ResumeIdentity(unittest.IsolatedAsyncioTestCase):
    async def test_require_command_name_directory_and_no_conflicting_rollout(self):
        client = node.Node.__new__(node.Node)
        thread = CHAT[6:]
        name = "codex-resume-" + thread
        argv = "/bin/codex resume " + thread
        self.enterContext(patch.object(tmux.sys, "platform", "darwin"))
        self.enterContext(patch.object(tmux, "available", return_value=True))
        self.enterContext(patch.object(tmux, "capture", return_value=IDLE))
        command = self.enterContext(patch.object(tmux, "_process_table"))
        files = self.enterContext(patch.object(tmux, "_open_chats", return_value={}))
        listing = self.enterContext(patch.object(tmux, "run"))
        self.enterContext(patch.object(tmux.transcripts, "conversation_from_path", side_effect=ValueError))
        for cmd, session, cwd, held, valid in [
                (argv, name, ".", {}, True),
                (argv + " -m test -c service_tier=priority", name, ".", {}, True),
                (argv, name, "/", {}, False),
                (argv, name + "-x", ".", {}, False),
                (argv, name, ".", {101: {("codex", "/fixture/different.jsonl")}}, False),
                ("sh -c " + argv, name, ".", {}, False),
                (argv + " --last", name, ".", {}, False),
                (argv.replace(thread, "f" * 36), name, ".", {}, False)]:
            with self.subTest(cmd=cmd, session=session, held=bool(held)):
                command.return_value = {101: (1, cmd)}
                files.return_value = held
                listing.return_value = f"%2\t{session}\t0\t0\t101\t{cwd}\tcodex\t0\t0\tcodex\t/fixture/log\t0\t1"
                pane = await client._conversation_pane(META)
                self.assertTrue(pane["pin_only"])
                self.assertTrue(pane["mcp_missing"])
                self.assertEqual(pane.get("resume_verified", False), valid)
                self.assertEqual(client._conversation_info(META, pane, False)["managed_resume"], valid)
