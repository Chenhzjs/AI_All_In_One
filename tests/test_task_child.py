"""Task-scoped MCP launches using a synthetic Mac node and native chat logs."""
import asyncio
import shlex
import unittest
from pathlib import Path
from unittest.mock import patch

from aihub import tmux
from aihub.calls import Policy
from aihub.local_mac import MacHub, local_mcp

if __package__:
    from . import test_collaboration as fixtures
else:
    import test_collaboration as fixtures


class TaskChild(unittest.IsolatedAsyncioTestCase):
    turn = fixtures.CollaborationTest.turn
    invoke = fixtures.CollaborationTest.invoke

    def setUp(self):
        fixtures.CollaborationTest.setUp(self)
        self.rows = list(self.rows)
        self.project = self.hub.root / "projects" / "demo"
        self.hub.nodes["mac"].info.update(os="macos", workspace=str(self.hub.root),
                                          presets=["codex", "claude", "agy"])
        self.state[0] = "busy"
        self.args = dict(node="mac", preset="codex", text="Phase 2", source=self.source, wait=False)
        self.launches = []
        self.on_launch = None

    async def rpc(self, method, **kw):
        if method == "list_sessions":
            return [await self.pane(i) for i in range(len(self.rows))]
        if method != "launch":
            return await fixtures.CollaborationTest.rpc(self, method, **kw)
        self.launches.append(kw)
        i = len(self.rows)
        agent = kw["preset"]
        self.rows.append(dict(node="mac", agent=agent, kind="tmux", session=f"tmux:%{i}",
                              binding=f"{agent}:01234567-1234-1234-1234-01234567890{i}"))
        self.state.append("busy")
        self.logs.append([dict(role="user", text=kw["prompt"])])
        pane = await self.pane(i)
        if self.on_launch:
            await self.on_launch(pane)
        return pane

    async def pane(self, i):
        page = await fixtures.CollaborationTest.rpc(self, "read", session=self.rows[i]["session"])
        name = self.launches[i - 3]["name"] if i >= 3 else f"existing-{i}"
        return dict(page["session"], name=name + ":0.0", transcript=page["transcript"],
                    is_agent=True, state=self.state[i], cwd=str(self.project))

    def address(self, i):
        prompt = self.logs[i][0]["text"]
        self.assertIn(f"[AIHub task context: {self.tid}]", prompt)
        self.assertEqual(prompt.count("Return address "), 1)
        self.assertNotIn(self.source, prompt)
        return self.relay._prompt_address(prompt)[0]

    async def files(self, i, action, *, source=None, error=False):
        args = dict(source=source or self.address(i), action=action, paths=["src/main.py"])
        with patch.object(self, "ctx", dict(self.ctx, caller="mac/" + self.rows[i]["session"])):
            return await self.invoke("task_files", args, error=error)

    async def test_parent_can_read_launch_mode_but_not_override_it(self):
        self.hub.nodes["mac"].info.update(name="mac", codex_start_permissions=True)
        self.hub.start_permissions["codex"].save("full")
        expected = dict(mode="Full Access", sandbox="danger-full-access", approval="never")
        self.assertEqual((await self.invoke("list_nodes"))[0]["codex_launch_defaults"], expected)
        for tool in ("start_agent", "ask_agent"):
            await self.invoke(tool, dict(self.args, permissions="never"), error=True)
        self.assertFalse(self.launches)

        async def report(pane):
            pane["launch_permissions"] = expected
            self.hub.start_permissions["codex"].save("ask")

        for tool in ("ask_agent", "start_agent"):
            self.hub.start_permissions["codex"].save("full")
            self.on_launch = report
            result = await self.invoke(tool, dict(self.args, prompt="Check settings"))
            self.assertEqual(result["launch_permissions"], expected)
            self.assertNotIn("permissions", self.launches[-1])
            self.assertNotIn("Full Access", self.launches[-1]["prompt"])
            self.assertEqual((await self.invoke("list_nodes"))[0]["codex_launch_defaults"]["mode"], "Ask for approval")

    async def test_gemini_and_claude_delegation_returns_only_the_requested_launch_mode(self):
        self.hub.nodes["mac"].info.update(name="mac", permission_presets=["codex", "agy", "claude"])
        for preset in ("agy", "claude"):
            self.hub.start_permissions[preset].save("full")
        info = (await self.invoke("list_nodes"))[0]
        self.assertEqual(info["codex_launch_defaults"], {"mode": "CLI default"})
        for preset, label in [("agy", "Auto-approve tools"), ("claude", "Bypass permissions")]:
            policy = info[preset + "_launch_defaults"]
            self.assertEqual(policy, dict(mode=label, approval="auto-approve"))
            async def report(pane):
                pane["launch_permissions"] = policy
            self.on_launch = report
            result = await self.invoke("start_agent", dict(node="mac", preset=preset, prompt="Read", source=self.source))
            self.assertEqual(result["launch_permissions"], policy)
            self.assertNotIn("permissions", self.launches[-1])
            self.assertNotIn(label, self.launches[-1]["prompt"])
            await self.invoke("ask_agent", dict(self.args, preset=preset, permissions="plan"), error=True)

    async def test_cli_can_discover_spawn_arguments_and_recover_instructions(self):
        listing = await self.hub.mcp_one({"id": 1, "method": "tools/list"}, self.ctx)
        schemas = {t["name"]: t["inputSchema"] for t in listing["result"]["tools"]}
        rules = (await self.invoke("get_task", {"id": self.tid}))["agent_rules"]
        for tool in ("ask_agent", "start_agent"):
            self.assertEqual(schemas[tool]["properties"]["source"]["type"], "string")
            self.assertNotIn("source", schemas[tool]["required"])
            self.assertIn(tool, rules)
        self.assertIn("source", rules)
        self.assertNotIn(self.source, rules)

    async def test_mac_codex_header_is_scoped_to_the_configured_local_task_client(self):
        name = "t-0002-codex-0123456789abcdef"
        url = "http://127.0.0.1:8765/mcp"
        for client, endpoint, expected in ((name, url, True), ("plain", url, False),
                                            (name, "https://example.org/mcp", False), (name, "", False)):
            server = dict(url=endpoint, http_headers={"Authorization": "never-copy"}) if endpoint else {}
            with self.subTest(client=client, endpoint=endpoint), patch.object(tmux.sys, "platform", "darwin"), \
                    patch.object(tmux.agent_settings, "mac_mcp_server", return_value=server), \
                    patch.object(tmux, "run", return_value="%8") as run, patch.object(tmux, "pane_info"):
                await tmux.launch("codex", str(self.project), "review", client, "mac")
                cmd = shlex.split(run.await_args_list[0].args[-1])
                self.assertEqual(cmd[-1], "review")
                self.assertNotIn("never-copy", str(cmd))
                flag = f'mcp_servers.aihub.http_headers.X-AIHub-Caller="mac/{name}"'
                self.assertEqual(flag in cmd, expected)
                self.assertEqual("check_for_update_on_startup=false" in cmd, client == name)

    async def test_unrelated_native_prompt_never_creates_a_member(self):
        async def mismatch(pane):
            self.logs[3][0]["text"] = "Different chat on the same project"

        self.on_launch = mismatch
        await self.invoke(args=self.args, error=True)
        self.assertEqual(len(self.hub.tasks.get(self.tid)["task_chats"]), 3)
        self.assertFalse(self.relay.starting)
        self.assertFalse(self.hub.calls.active)

    async def test_parent_address_must_not_be_forwarded_or_clipped(self):
        for text in ("Use " + self.source, "X" * 20000):
            await self.invoke(args=dict(self.args, text=text), error=True)
        self.assertFalse(self.launches)

    async def test_short_assignment_and_relative_file_roundtrip_from_nested_cwd(self):
        folder = self.project / "ui"
        folder.mkdir()
        text = "排查手机上页面标题遮挡摘要的原因。只读，不联网。"
        result = await self.invoke(args=dict(self.args, cwd="ui", text=text))
        prompt = self.launches[0]["prompt"]
        self.assertEqual(prompt.count(text), 1)
        self.assertNotIn(" → ", prompt)
        self.assertNotIn(str(self.hub.root), prompt)
        self.assertIn("限本项目及本次委派", prompt)
        self.assertIn("其余自定", prompt)
        self.assertIn("task_files", prompt)
        task_file = prompt.partition("\n\nTask file: ")[2].splitlines()[0]
        self.assertEqual((folder / task_file).resolve(), self.hub.tasks.locate(self.tid).resolve())
        # Both a compact launch and an older one with an extra sender paragraph.
        for extra in ("", "@claude → @codex-old\n\n"):
            self.logs[3][0]["text"] = prompt.replace("Task file: ", extra + "Task file: ", 1)
            brief = await self.invoke("task_brief", {"id": self.tid})
            member = next(m for m in brief["members"] if m["handle"] == result["handle"])
            self.assertEqual(member["last_request"], text)

    async def test_parallel_launches_are_distinct_persistent_owners(self):
        results = await asyncio.gather(self.invoke(args=self.args),
                                       self.invoke(args=dict(self.args, text="Phase 3")))
        self.assertEqual({r["session"] for r in results}, {"tmux:%3", "tmux:%4"})
        self.assertEqual(len({launch["name"] for launch in self.launches}), 2)
        for i in (3, 4):
            launch = self.launches[i - 3]
            self.assertEqual(Path(launch["cwd"]).resolve(), self.project.resolve())
            self.assertTrue(launch["prompt"].startswith(f"[AIHub task {self.tid}] [{launch['name']}]"))
            self.assertNotIn(self.address(i), str(results))
        brief = await self.invoke("task_brief", {"id": self.tid})
        requests = {m["last_request"] for m in brief["members"] if m["handle"] in {r["handle"] for r in results}}
        self.assertEqual(requests, {"Phase 2", "Phase 3"})
        self.assertNotEqual(self.address(3).split(":")[2], self.address(4).split(":")[2])
        self.assertFalse(self.hub.calls.active)

        restored = MacHub(dict(workspace=str(self.hub.root), token="web", task_collaboration=True,
                               mcp=local_mcp("cli", {"agent_delegation": True})), self.data)
        restored.nodes["mac"] = self.hub.nodes["mac"]
        self.hub = restored
        self.relay = restored.collaboration
        self.ctx = {"policy": restored.calls.policies["cli"]}
        members = restored.tasks.get(self.tid)["task_chats"]
        self.assertEqual({m["binding"] for m in members}, {r["binding"] for r in self.rows})
        self.assertEqual(len(members), 5)
        self.assertTrue((await self.files(3, "claim"))["ok"])
        await self.files(4, "release", source=self.address(3), error=True)
        self.assertEqual((await self.files(4, "release"))["paths"], [])
        conflict = await self.files(4, "claim")
        self.assertFalse(conflict["ok"])
        self.assertEqual(conflict["conflicts"][0]["owner"], self.address(3).split(":")[2])
        self.assertEqual((await self.files(3, "release"))["paths"], ["src/main.py"])
        self.assertTrue((await self.files(4, "claim"))["ok"])
        self.assertEqual((await self.files(4, "release"))["paths"], ["src/main.py"])
        self.assertFalse(self.sent)

    async def test_old_session_argument_and_direct_start_share_same_parent_address(self):
        args = dict(self.args)
        args["session"] = args.pop("source")
        self.assertEqual((await self.invoke(args=args))["session"], "tmux:%3")
        direct = dict(node="mac", preset="claude", prompt="Phase 3", source=self.source)
        self.assertEqual((await self.invoke("start_agent", direct))["session"], "tmux:%4")
        for i in (3, 4):
            self.assertTrue((await self.files(i, "claim"))["ok"])
            self.assertEqual((await self.files(i, "release"))["paths"], ["src/main.py"])

    async def test_known_caller_inherits_scope_but_matching_cwd_alone_does_not(self):
        standalone = dict(node="mac", preset="codex", cwd=str(self.project), prompt="Review")
        pane = await self.invoke("start_agent", standalone)
        self.assertEqual(pane["id"], "tmux:%3")
        self.assertEqual(self.launches[0]["prompt"], "Review")
        self.assertEqual(len(self.hub.tasks.get(self.tid)["task_chats"]), 3)
        with patch.dict(self.ctx, caller="mac/tmux:%0"):
            result = await self.invoke(args=dict(node="mac", preset="agy", text="Review", wait=False))
        self.assertEqual(result["session"], "tmux:%4")
        self.assertNotIn("@", self.launches[-1]["prompt"])
        self.assertTrue((await self.files(4, "claim"))["ok"])

    async def test_waiting_call_returns_answer_without_exposing_child_address(self):
        async def answer(pane):
            pane["launch_permissions"] = {"mode": "CLI default"}
            self.logs[3].append(dict(role="assistant", phase="final_answer", text="Review done " + self.address(3)))

        self.on_launch = answer
        with patch("aihub.calls.asyncio.sleep"):
            result = await self.invoke(args=dict(self.args, wait=True, timeout=1))
        self.assertEqual((result["session"], result["status"]), ("tmux:%3", "done"))
        self.assertEqual(result["launch_permissions"], {"mode": "CLI default"})
        self.assertIn("Review done", result["reply"])
        self.assertIn(f"[AIHub call {result['call_id']} ", self.logs[3][0]["text"])
        self.assertNotIn(self.address(3), str(result))
        self.assertNotIn(self.address(3), str(self.hub.calls.recent[0].view()))
        self.assertFalse(self.hub.calls.active)
        self.assertTrue((await self.files(3, "claim"))["ok"])

    async def test_first_claim_during_launch_waits_for_membership(self):
        async def early(pane):
            self.claim = asyncio.create_task(self.files(3, "claim"))
            await asyncio.sleep(0)

        self.on_launch = early
        await self.invoke(args=self.args)
        self.assertTrue((await asyncio.wait_for(self.claim, 2))["ok"])

    async def test_wait_preserves_caller_chain_and_enforces_depth_before_nested_launch(self):
        async def waiting(node, session, marker, timeout, **kw):
            parent, = self.hub.calls.active.values()
            self.assertEqual(parent.chain, [("mac", "tmux:%0"), ("mac", "tmux:%3")])
            nested = dict(self.args, source=self.address(3), call_id=parent.id, text="Check the API")
            with patch.object(self.hub.calls, "max_depth", 1):
                await self.invoke(args=nested, error=True)
                self.assertEqual(len(self.launches), 1)
            self.assertEqual((await self.invoke(args=nested))["session"], "tmux:%4")
            self.assertEqual(self.hub.calls.recent[0].depth, 2)
            return dict(status="done", reply="Completed")

        with patch.object(self.hub.calls, "wait", waiting):
            result = await self.invoke(args=dict(self.args, wait=True))
        self.assertEqual(result["reply"], "Completed")
        self.assertFalse(self.hub.calls.active)

    async def test_reject_wrong_source_scope_or_sender_before_launch(self):
        outside = self.project / "outside"
        outside.symlink_to(self.data, target_is_directory=True)
        for changes in (dict(source=self.source + "x"), dict(source=self.source.replace("@claude", "@codex")),
                        dict(text="Use my address " + self.source), dict(source=None),
                        dict(session="tmux:%1"), dict(node="remote"), dict(cwd=str(self.data)),
                        dict(cwd=str(outside)), dict(preset="unknown"), dict(call_id="c999-1234")):
            with self.subTest(changes=changes):
                await self.invoke(args=dict(self.args, **changes), error=True)
        with patch.dict(self.ctx, caller="mac/tmux:%1"):
            await self.invoke(args=self.args, error=True)
        self.logs[0].append(dict(role="user", text="[AIHub call c1-test from an agent] unscoped"))
        await self.invoke(args=self.args, error=True)
        self.logs[0].pop()
        fresh = self.turn(0)
        await self.invoke(args=self.args, error=True)
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        await self.invoke(args=dict(self.args, source=fresh), error=True)
        self.hub.tasks.update(self.tid, {"context_sharing": "on", "status": "done"})
        await self.invoke(args=dict(self.args, source=fresh), error=True)
        self.assertEqual(self.launches, [])
        self.assertEqual(self.sent, [])

    async def test_relay_recipient_cannot_delegate_with_own_or_previous_address(self):
        previous = self.turn(1)
        self.assertEqual((await self.invoke())["status"], "waiting")
        relay = self.relay._prompt_address(self.logs[1][-1]["text"])[0]
        for source in (previous, relay):
            await self.invoke(args=dict(self.args, source=source), error=True)
        self.assertEqual(self.launches, [])

    async def test_source_must_not_bypass_missing_permissions(self):
        required = {"read", "tasks", "send", "start"}
        for missing in sorted(required):
            policy = Policy("cli", required - {missing}, ["mac"])
            with self.subTest(missing=missing), patch.dict(self.ctx, policy=policy):
                await self.invoke(args=self.args, error=True)
                old = dict(self.args)
                old["session"] = old.pop("source")
                await self.invoke(args=old, error=True)
                await self.invoke("start_agent", dict(node="mac", preset="codex", source=self.source,
                                                       prompt="Phase 3"), error=True)
        self.assertEqual(self.launches, [])

    async def test_parent_unlinked_during_launch_does_not_grant_child_access(self):
        async def unlink(pane):
            self.hub.tasks.update(self.tid, {}, task_chats=self.rows[1:3])

        self.on_launch = unlink
        await self.invoke(args=self.args, error=True)
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(len(self.hub.tasks.get(self.tid)["task_chats"]), 2)
        await self.files(3, "claim", error=True)

    async def test_unverified_launch_does_not_create_a_pane_only_member(self):
        async def disappear(pane):
            pane.pop("transcript")
            self.rows.pop()

        self.on_launch = disappear
        with patch("aihub.task_chats.asyncio.sleep"):
            await self.invoke(args=self.args, error=True)
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(len(self.hub.tasks.get(self.tid)["task_chats"]), 3)
        self.assertFalse(self.hub.calls.active)
