"""Exercise native side questions without a live terminal or provider."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aihub import followups, side_cards, side_question as sq, tmux

if __package__:
    from . import test_relay_actions as fixtures
else:
    import test_relay_actions as fixtures


class SideRouter(unittest.IsolatedAsyncioTestCase):
    turn = fixtures.RelayActions.turn
    ask = fixtures.RelayActions.ask
    invoke = fixtures.RelayActions.invoke
    rpc = fixtures.RelayActions.rpc
    request = fixtures.RelayActions.request
    http = fixtures.RelayActions.http

    def setUp(self):
        fixtures.RelayActions.setUp(self)
        self.app = self.hub.app()
        self.app.freeze()
        self.path = f"/api/nodes/mac/sessions/tmux:%251/side-question?task_id={self.tid}&participant={self.rows[1]['id']}"
        self.calls = []

        async def fake(method, **kw):
            if method != "side_question":
                return await self.rpc(method, **kw)
            self.calls.append(kw)
            return {"ok": True, "binding": kw["binding"]}

        self.hub.nodes["mac"].call = fake

    async def test_native_route_scoped_to_one_chat(self):
        binding = self.rows[1]["binding"]
        self.assertEqual((await self.http(self.path))["binding"], binding)
        self.state[1] = "busy"
        self.assertTrue((await self.http(self.path, dict(binding=binding, question="  答案呢？  ")))["ok"])
        self.assertEqual(self.calls, [dict(session="tmux:%1", binding=binding,
                                           scope=["tmux:%1", self.tid, self.rows[1]["id"]]),
                                      dict(session="tmux:%1", binding=binding, question="答案呢？", branch="")])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.logs[1], [])

    def transfers(self, state, *, receipt="delivered"):
        conn = self.hub.nodes["mac"]
        conn.info.update(delivery_receipts=True, cli_followups=True, claude_followups=True)

        async def native(method, **kw):
            if method not in ("side_question", "followup", "relay_send"):
                return await self.rpc(method, **kw)
            self.calls.append((method, kw))
            self.assertTrue(self.hub.task_chats.reserves("mac", kw["session"]))
            if method == "side_question":
                self.assertNotIn("text", kw)
                self.state[1] = state
                return dict(ok=True, state=state)
            if method == "followup":
                return dict(ok=receipt != "unknown", followup=kw["mode"], delivery=receipt, receipt="b"*32)
            return dict(ok=receipt == "delivered", delivery=receipt, delivery_id="private")

        conn.call = native
        return dict(binding=self.rows[1]["binding"], transfer="a"*64, text="/new\n请搜索聊天「测试」")

    async def test_forwarded_copy_is_bound_and_never_treated_as_a_command(self):
        for i in range(3):
            self.calls.clear()
            row = self.rows[i]
            path = self.path.replace("%251", "%25"+str(i)).replace(self.rows[1]["id"], row["id"])
            data = dict(self.transfers("idle"), binding=row["binding"])
            result = await self.http(path, data)
            self.assertTrue(result["main"])
            self.assertNotIn("delivery_id", result)
            if row["agent"] == "agy":
                self.assertEqual(result["delivery"], "delivered")
            else:
                self.assertNotIn("delivery", result)
            self.assertEqual([name for name, _ in self.calls], ["side_question", "relay_send"])
            self.assertEqual(self.calls[0][1]["scope"], [row["session"], self.tid, row["id"]])
            sent = self.calls[1][1]
            self.assertTrue(sent["text"].startswith("旁问参考"))
            self.assertIn(data["text"], sent["text"])
            self.assertEqual(sent["conversation"], data["binding"])
            self.assertFalse(self.hub.linked_chats.requests)

    async def test_busy_transfer_uses_guidance_without_authorizing_search(self):
        data = self.transfers("busy")
        result = await self.http(self.path, data)
        self.assertTrue(result["main"])
        self.assertEqual(result["followup"], "steer")
        self.assertEqual([name for name, _ in self.calls], ["side_question", "followup"])
        self.assertEqual(self.calls[1][1]["conversation"], data["binding"])
        self.assertFalse(self.hub.linked_chats.requests)
        with self.assertRaisesRegex(ValueError, "changed"):
            await self.hub.task_chats.followup(self.tid, self.rows[1]["id"], "mac", "tmux:%1",
                                               "test", "steer", self.rows[2]["binding"], from_side=True)
        self.assertEqual(len(self.calls), 2)

    async def test_busy_gemini_passes_only_verified_receipts_and_never_resends(self):
        row = self.rows[2]
        path = self.path.replace("%251", "%252").replace(self.rows[1]["id"], row["id"])
        for receipt in ("accepted", "queued", "recorded", "unknown", None):
            with self.subTest(receipt=receipt):
                self.calls.clear()
                data = dict(self.transfers("busy", receipt=receipt), binding=row["binding"])
                result = await self.http(path, data)
                self.assertEqual([name for name, _ in self.calls], ["side_question", "followup"])
                self.assertEqual(self.calls[1][1]["side_scope"], [row["session"], self.tid, row["id"]])
                if receipt in ("accepted", "queued", "recorded"):
                    self.assertTrue(result["ok"] and result["main"])
                    self.assertEqual((result["followup"], result["delivery"]), ("steer", receipt))
                else:
                    self.assertFalse(result["ok"])
                    self.assertNotIn("main", result)
                self.assertEqual(result.get("receipt"), "b"*32 if receipt in ("accepted", "queued", "unknown") else None)

    async def test_receipt_checks_only_use_the_original_read_scope(self):
        token = "c" * 32
        row = self.rows[1]
        path = self.path + "&receipt=" + token
        await self.http(path)
        self.assertEqual(self.calls, [dict(session=row["session"], binding=row["binding"],
                                           scope=[row["session"], self.tid, row["id"]], receipt=token)])
        await self.http(path, dict(binding=row["binding"], question="bad"), denied=True)
        await self.http(path + "x", denied=True)
        self.assertEqual(len(self.calls), 1)

    async def test_standalone_transfer_and_unknown_receipt_do_not_retry(self):
        path = self.path.partition("?")[0]
        data = self.transfers("idle", receipt="unknown")
        result = await self.http(path, data)
        self.assertFalse(result["ok"])
        self.assertEqual([name for name, _ in self.calls], ["side_question", "relay_send"])
        self.assertFalse(self.hub.task_chats.reserves("mac", "tmux:%1"))

    async def test_invalid_transfer_does_not_dismiss(self):
        data = self.transfers("idle")
        for changes in (dict(text=""), dict(text="x"*4001), dict(text="bad\x1b"), dict(transfer=""),
                        dict(key="Escape"), dict(binding=self.rows[2]["binding"])):
            await self.http(self.path, dict(data, **changes), denied=True)
        self.assertFalse(self.calls)

    async def test_denied_requests_never_reach_native_endpoint(self):
        await self.http(self.path, key="cli", denied=True)
        await self.http(self.path.replace("%251", "%250"), denied=True)
        await self.http(self.path.replace("/mac/", "/remote/"), denied=True)
        b = self.rows[1]["binding"]
        for payload in [dict(binding=self.rows[2]["binding"], question="test"),
                        dict(binding=b, key="Enter"), dict(binding=b, question="test", screen="abc"),
                        dict(binding=b, question="\n"), dict(binding=b, question="x\ry"),
                        dict(binding=b, question="x" * 501), dict(binding=b, question=["what"])]:
            await self.http(self.path, payload, denied=True)
        with patch.object(self.hub.isolation, "identify", return_value=True):
            await self.http(self.path, denied=True)
        with patch.object(self.hub.task_chats, "reserves", return_value=True):
            await self.http(self.path, dict(binding=b, question="why"), denied=True)
        self.assertFalse(self.calls)

    async def test_agent_reply_waits_for_the_sender_to_exit_native_side_chat(self):
        exchange = await self.ask()
        self.logs[1].append(dict(role="assistant", phase="final_answer", text="ready"))
        self.state[0] = "busy"
        conn = self.hub.nodes["mac"]
        conn.info.update(busy_replies=True, delivery_receipts=True, cli_followups=True, claude_followups=True)

        async def side(method, **kw):
            value = await self.rpc(method, **kw)
            if method == "read" and kw["session"] == self.rows[0]["session"]:
                value["session"]["native_side"] = True
            return value

        with patch.object(conn, "call", side):
            for _ in range(3):
                await self.relay.advance(exchange)
            self.assertEqual(exchange["status"], "queued")
            self.assertIn("native side chat", exchange["detail"])
            self.assertEqual(len(self.sent), 1)
        self.state[0] = "idle"
        await self.relay.advance(exchange)
        self.assertEqual(exchange["status"], "delivered")
        self.assertEqual(len(self.sent), 2)


RULE = "─" * 80
FOOTER = "← for agents · ? for shortcuts · Side 1/1 from main · ⌃/ to cycle · ⌃c to stop & leave"
SIDE = f"› first\n\n• example\n\n  Worked for <1s • 12:16\n\n› Ask a follow-up question\n\n{FOOTER}"
CLAUDE = "▔" * 80 + "\n  /btw earlier\n  /btw latest\n\n    A\n      B\n\n  ⇧←/→ to browse · c to copy · f to fork · Esc to close"
GEMINI = f"{RULE}\n> \n{RULE}\n? for shortcuts     Gemini 0 Sample (Extra High)"
CARD = "/btw latest\nExample\nTab to expand · Press Enter/Esc to dismiss\n" + GEMINI


def frame(agent, screen, cursor=2, pid="10"):
    return sq.Frame(screen, agent, pid, cursor, False, side_cards.visible(agent, screen))


class SideQuestion(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.node = SimpleNamespace(_private_cwd=lambda path: False)
        self.live = self.enterContext(patch.object(sq, "_live", new_callable=AsyncMock))
        self.type = self.enterContext(patch.object(tmux, "type_text", new_callable=AsyncMock))
        self.capture = self.enterContext(patch.object(tmux, "capture", new_callable=AsyncMock))
        self.run = self.enterContext(patch.object(tmux, "run", new_callable=AsyncMock))
        self.enterContext(patch.object(sq.asyncio, "sleep", new_callable=AsyncMock))

    async def write(self, **action):
        return await sq.write(self.node, "tmux:%5", "binding", **action)

    async def leave(self, original, current, main):
        scope = ["tmux:%5", "task", "member"]
        token = original.view("binding", scope)["transfer"]
        self.assertTrue(token)
        self.live.side_effect = [original] + [main] * 8
        with patch.object(sq, "_frame", return_value=current):
            return await sq.leave_for_main(self.node, "tmux:%5", "binding", scope, token)

    async def test_transfer_requires_a_finished_answer_and_same_pane(self):
        for agent, screen, key in (("codex", SIDE, "C-c"), ("claude", CLAUDE, "Escape"), ("agy", CARD, "Escape")):
            self.run.reset_mock()
            active = frame(agent, screen)
            self.assertNotEqual(active.transfer("binding", ["old"]), active.transfer("binding", ["new"]))
            self.assertNotEqual(active.transfer("binding", []), active.transfer("changed", []))
            main = frame(agent, {"codex": "› \n? for shortcuts", "claude": f"{RULE}\n❯ \n{RULE}",
                                 "agy": GEMINI}[agent])
            self.assertEqual(await self.leave(active, active, main), {"ok": True, "state": "idle"})
            self.run.assert_awaited_once_with("send-keys", "-t", "%5", key)
        for agent, screen in (("codex", SIDE.replace("Ask a follow-up question", "draft")),
                              ("claude", "  /btw example\n    Answering…\n  Esc to close"),
                              ("agy", CARD.replace("Press Enter/Esc to dismiss", "(Enter/Esc to cancel)"))):
            self.assertFalse(frame(agent, screen).transfer("binding", []))

    async def test_changed_side_or_blocked_main_never_delivers(self):
        active = frame("codex", SIDE)
        with self.assertRaises(ValueError):
            await self.leave(active, frame("codex", SIDE.replace("example", "changed")), active)
        self.run.assert_not_awaited()
        with self.assertRaises(ValueError):
            await self.leave(active, active, frame("codex", "› ", pid="20"))
        self.run.reset_mock()
        self.assertFalse((await self.leave(active, active, frame("codex", "› draft")))["ok"])
        self.run.assert_awaited_once_with("send-keys", "-t", "%5", "C-c")
        self.type.assert_not_awaited()

    def test_native_card_bounds_and_actions(self):
        codex = side_cards.visible("codex", SIDE)
        self.assertEqual((codex.question, codex.answer, codex.controls), ("first", "example", ("C-c",)))
        self.assertFalse(side_cards.visible("codex", SIDE.replace("example", "Working (0s • esc to interrupt)")).answer)
        claude = side_cards.visible("claude", CLAUDE)
        self.assertEqual((claude.question, claude.answer), ("latest", "A\n  B"))
        self.assertIn("S-Left", claude.controls)
        previous = CLAUDE.replace("f to fork · ", "")
        colors = previous.replace("/btw earlier", "\x1b[1m/btw earlier\x1b[0m")
        self.assertEqual(side_cards.visible("claude", previous, colors=colors).question, "earlier")
        self.assertFalse(side_cards.visible("claude", previous).question)
        self.assertEqual(side_cards.visible("claude", "  /btw latest\n    ✶ Answering…\n  Esc to close").answer, "")
        gemini = side_cards.visible("agy", CARD)
        self.assertEqual(gemini.answer, "Example")
        self.assertIn("Tab", gemini.controls)
        self.assertNotIn("Left", gemini.controls)
        self.assertEqual(frame("agy", CARD).view("binding")["tab_action"], "expand")
        expanded = CARD.replace("expand", "collapse").replace("Example", "Tab to expand")
        self.assertEqual(frame("agy", expanded).view("binding")["tab_action"], "collapse")
        for hint in ("", "Tab to complete", "Shift+Tab to expand"):
            other = CARD.replace("Tab to expand", hint).replace("Example", "Tab to expand")
            self.assertNotIn("Tab", side_cards.visible("agy", other).controls)
            self.assertFalse(frame("agy", other).view("binding")["tab_action"])
        busy = "│\u206c /btw a question │\n│ Thinking... (Enter/Esc to cancel) │\n" + GEMINI
        self.assertEqual(side_cards.visible("agy", busy), side_cards.Card("", ("Escape",), "a question"))
        self.assertIsNone(side_cards.visible("agy", CARD.replace("/btw", "/help")))
        for agent, screen in [("agy", "/btw example\nGenerating... esc to cancel\n" + GEMINI),
                              ("claude", "❯ /btw question\nEsc to close"), ("codex", "› /side\n? for shortcuts"),
                              ("agy", "/btw test\nPress Enter/Esc to dismiss\nEnter to confirm")]:
            self.assertIsNone(side_cards.visible(agent, screen))

    async def test_exact_echo_gates_one_submit_per_provider(self):
        for agent, template, command in [
            ("agy", GEMINI, "/btw 旁问"),
            ("claude", f"{RULE}\n❯\u00a0\n{RULE}\n  ⏵⏵ auto mode on (shift+tab to cycle)", "/btw 旁问"),
            ("codex", "• Working (1s • esc to interrupt)\n› Ask Codex to do anything\n? for shortcuts", "/side 旁问"),
            ("codex", SIDE, "旁问"),
        ]:
            with self.subTest(agent=agent, command=command):
                self.type.reset_mock()
                self.run.reset_mock()
                after = template.replace("Ask Codex to do anything", command).replace("Ask a follow-up question", command)
                if agent == "claude":
                    after = template.replace("❯\u00a0", "❯\u00a0" + command)
                if agent == "agy":
                    after = template.replace("> ", "> " + command).replace("? for shortcuts", "")
                first = frame(agent, template)
                self.live.side_effect = [first, frame(agent, after, 6)]
                self.capture.return_value = after
                self.assertTrue((await self.write(question="旁问", branch=first.card.branch if first.card else ""))["submitted"])
                self.type.assert_awaited_once_with("%5", command, private_cwd=self.node._private_cwd)
                self.run.assert_awaited_once_with("send-keys", "-t", "%5", "Enter")

    async def test_reject_drafts_approval_wrong_branch_and_shortcuts(self):
        for screen, question, branch in [
            ("› unfinished\n? for shortcuts", "what", ""),
            ("› \nEnter to confirm", "what", ""),
            (SIDE, "what", "Side 2/2 from main"),
            (SIDE, "!command", "Side 1/1 from main"),
            (SIDE, "/new", "Side 1/1 from main"),
        ]:
            self.live.return_value = frame("codex", screen)
            with self.assertRaises((ValueError, followups.NotReady)):
                await self.write(question=question, branch=branch)
        self.type.assert_not_awaited()
        self.run.assert_not_awaited()

    async def test_changed_echo_pid_or_card_never_press_enter(self):
        before = frame("codex", "› \n? for shortcuts")
        expected = "› /side example\n? for shortcuts"
        for after in (frame("codex", expected, pid="11"), frame("codex", SIDE),
                      frame("codex", expected + " altered"), frame("codex", expected)):
            self.live.side_effect = [before] + [after] * 8
            self.capture.return_value = "approval"
            self.assertFalse((await self.write(question="example"))["ok"])
        self.assertEqual(self.type.await_count, 4)
        self.run.assert_not_awaited()

    async def test_controls_require_unchanged_card_and_allowlist(self):
        self.live.return_value = frame("claude", CLAUDE)
        self.capture.return_value = CLAUDE
        for key, screen in [("Enter", CLAUDE), ("Escape", "older"), ("C-c", CLAUDE)]:
            with self.assertRaises(ValueError):
                await self.write(key=key, screen=screen)
        self.capture.return_value = "changed"
        with self.assertRaises(ValueError):
            await self.write(key="Escape", screen=CLAUDE)
        self.run.assert_not_awaited()
        self.capture.return_value = CLAUDE
        await self.write(key="Escape", screen=CLAUDE)
        self.run.assert_awaited_once_with("send-keys", "-t", "%5", "Escape")

    async def test_gemini_expand_requires_the_same_card_even_while_main_redraws(self):
        expanded = CARD.replace("expand", "collapse")
        for current in (expanded, GEMINI, CARD.replace("latest", "another"), CARD.replace("Example", "new")):
            self.live.return_value = frame("agy", current)
            with self.assertRaises(ValueError):
                await self.write(key="Tab", screen=CARD)
        self.live.return_value = frame("agy", CARD + "\nWorking 3s")
        with patch.object(sq, "_frame", new_callable=AsyncMock) as latest:
            for changed in (frame("agy", expanded), frame("agy", CARD, pid="11"), frame("agy", GEMINI)):
                latest.return_value = changed
                with self.assertRaises(ValueError):
                    await self.write(key="Tab", screen=CARD)
            self.run.assert_not_awaited()
            latest.return_value = frame("agy", CARD + "\nWorking 4s")
            await self.write(key="Tab", screen=CARD)
        self.run.assert_awaited_once_with("send-keys", "-t", "%5", "Tab")

    async def test_side_cards_block_main_delivery_and_sleep(self):
        for agent, screen in [("agy", CARD), ("claude", CLAUDE), ("codex", SIDE)]:
            self.run.return_value = agent
            self.capture.return_value = screen
            with self.assertRaises(followups.NotReady):
                followups._field(screen, agent, 2, "", "idle")
            with self.assertRaises(tmux.TerminalCheckError):
                await tmux.check_idle_input(dict(pane="%5", agent=agent), require_history=False)
            with self.assertRaises(ValueError):
                await tmux.send("%5", "ordinary message")
