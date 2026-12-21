"""Cross-turn MCP calls on synthetic, task-bound conversations."""
import re
import time
import unittest
from unittest.mock import patch

from aihub import transcripts
from aihub.collaboration import Collaboration

if __package__:
    from . import test_collaboration as fixtures
else:
    import test_collaboration as fixtures


class RelayOrigin(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.CollaborationTest.setUp
    rpc = fixtures.CollaborationTest.rpc
    invoke = fixtures.CollaborationTest.invoke
    turn = fixtures.CollaborationTest.turn
    ask = fixtures.CollaborationTest.ask

    def guide(self, text="Check the new edge case first.", index=0):
        self.logs[index].append(dict(role="user", text=text))

    async def files(self, action="claim", *, source=None, error=False):
        args = dict(action=action, source=source or self.source, paths=["main.py", "test_main.py"])
        return await self.invoke("task_files", args, error=error)

    async def denied(self):
        await self.files(error=True)
        await self.invoke(error=True)
        self.assertFalse(self.relay.view(self.task)["claims"])
        self.assertFalse(self.sent)

    async def test_claim_renew_and_release_after_guidance_and_new_task_message(self):
        self.source = self.turn(1)
        self.state[1] = "busy"
        self.guide(index=1)
        self.guide("[image]", index=1)
        claim = await self.files()
        self.assertTrue(claim["ok"])
        self.assertCountEqual(claim["paths"], ["main.py", "test_main.py"])
        self.turn(1)
        self.guide("Continue.", index=1)
        with patch("aihub.file_claims.time") as clock:
            clock.time.return_value = time.time() + 60
            renewal = await self.files()
        self.assertTrue(renewal["ok"])
        self.assertGreater(renewal["expires"], claim["expires"])
        self.assertEqual(len(self.relay.view(self.task)["claims"]), 1)
        self.turn(1)
        release = await self.files("release")
        self.assertTrue(release["ok"])
        self.assertCountEqual(release["paths"], claim["paths"])
        self.assertFalse(self.relay.view(self.task)["claims"])

    async def test_retained_address_still_respects_another_owners_claim(self):
        other = self.turn(1)
        self.assertTrue((await self.files(source=other))["ok"])
        self.guide()
        conflict = await self.files()
        self.assertFalse(conflict["ok"])
        self.assertEqual(conflict["conflicts"][0]["owner"], "@codex")
        self.assertEqual((await self.files("release"))["paths"], [])
        self.assertTrue((await self.files("release", source=other))["ok"])
        self.assertTrue((await self.files())["ok"])

    async def test_recover_old_origin_after_restart_and_beyond_one_page(self):
        self.logs[0].extend(dict(role="tool", text="progress") for _ in range(620))
        self.guide()

        async def paged(method, **kw):
            result = await self.rpc(method, **kw)
            if method == "read":
                result.update(transcripts.page(result["messages"], limit=kw["limit"], before=kw.get("before")))
            return result

        self.hub.nodes["mac"].call = paged
        self.relay = self.hub.collaboration = Collaboration(self.hub, self.data)
        self.assertTrue((await self.files())["ok"])
        await self.ask()
        self.assertTrue((await self.invoke())["duplicate"])
        self.assertEqual(len(self.sent), 1)

    async def test_old_and_new_addresses_deduplicate_within_a_turn_not_across_turns(self):
        self.guide()
        first = await self.ask()
        self.logs[1].append(dict(role="assistant", phase="final_answer", text="first answer"))
        for _ in range(2):
            await self.relay.advance(first)
        self.assertEqual(first["status"], "delivered")
        self.assertEqual([i for i, _ in self.sent], [1, 0])
        fresh = self.turn(0)
        self.question["text"] = "check a different file"
        second = await self.invoke()
        self.assertEqual(second["status"], "waiting")
        self.assertNotEqual(second["id"], first["id"])
        again = await self.invoke(args=dict(self.question, session=fresh + ":@codex"))
        self.assertEqual(again["id"], second["id"])
        self.assertTrue(again["duplicate"])
        self.assertEqual([i for i, _ in self.sent], [1, 0, 1])

    async def test_relay_message_cannot_delegate_using_earlier_user_address(self):
        recipient_origin = self.turn(1)
        first = await self.ask()
        await self.invoke(args=dict(self.question, session=recipient_origin + ":@agy"), error=True)
        self.logs[1].append(dict(role="assistant", phase="final_answer", text="done"))
        for _ in range(2):
            await self.relay.advance(first)
        self.assertEqual(first["status"], "delivered")
        relay_address = re.search(r"Return address (\S+)\.", self.logs[0][-1]["text"])[1]
        for source in (self.source, relay_address):
            await self.invoke(args=dict(self.question, session=source + ":@agy"), error=True)
        self.assertEqual([i for i, _ in self.sent], [1, 0])

    async def test_question_and_reply_addresses_still_coordinate_files_after_guidance(self):
        item = await self.ask()
        for index in (1, 0):
            address = re.search(r"Return address (\S+)\.", self.logs[index][-1]["text"])[1]
            if index == 1:
                self.logs[1].append(dict(role="assistant", phase="final_answer", text="done"))
            self.guide("Use the attached example.", index=index)
            self.assertTrue((await self.files(source=address))["ok"])
            self.guide("[image]", index=index)
            self.assertTrue((await self.files("release", source=address))["paths"])
            if index == 1:
                for _ in range(2):
                    await self.relay.advance(item)
                self.assertEqual(item["status"], "delivered")

    async def test_readding_the_same_native_chat_invalidates_its_previous_address(self):
        chats = self.hub.task_chats
        session = self.rows[0]["session"]
        page = await self.rpc("read", session=session)
        pane = dict(page["session"], state="idle", transcript=page["transcript"], title="claude")

        async def relink():
            await chats.remove(self.tid, self.rows[0]["id"])
            await chats.add(self.tid, "mac", session, conversation=self.rows[0]["binding"])
            self.task = self.hub.tasks.get(self.tid)
            self.rows[0] = next(row for row in self.task["task_chats"] if row["session"] == session)
            return self.turn(0)

        with patch.object(self.hub, "list_sessions", return_value=[pane]):
            # Create two real links to the same native transcript. Their member ids are identical.
            self.source = await relink()
            self.question["session"] = self.source + ":@codex"
            member = self.rows[0]["id"]
            self.assertTrue((await self.files())["ok"])
            self.assertTrue((await self.files("release"))["ok"])
            fresh = await relink()
            self.assertEqual(self.rows[0]["id"], member)
            self.guide()
            await self.denied()
            self.assertTrue((await self.files(source=fresh))["ok"])
            result = await self.invoke(args=dict(self.question, session=fresh + ":@codex"))
            self.assertEqual(result["status"], "waiting")
            self.assertEqual(len(self.sent), 1)

    async def test_explicit_switch_cannot_be_skipped_by_searching_older_turns(self):
        for text in ("[AIHub task context: T-9999] You are @claude;",
                     "[AIHub guidance abcd] Continue the same task T-9999.",
                     "[AIHub call xyz from another chat]", "[AIHub continuation other]",
                     "[AIHub handoff from a different task]"):
            with self.subTest(text=text):
                del self.logs[0][1:]
                self.guide(text)
                self.guide()
                await self.denied()

    async def test_ambiguous_plain_guidance_must_not_select_one_of_two_tasks(self):
        other = self.hub.tasks.create(dict(title="Separate", project="demo"))
        self.hub.tasks.update(other["id"], {}, task_chats=self.rows[:1])
        self.guide()
        await self.denied()

    async def test_missing_source_or_only_a_tool_echo_cannot_authorize(self):
        self.logs[0][0]["role"] = "tool"
        self.guide("I saw " + self.source)
        await self.denied()

    async def test_reused_pane_with_a_new_transcript_does_not_inherit_authority(self):
        self.guide()

        async def changed(method, **kw):
            result = await self.rpc(method, **kw)
            if method == "read" and kw["session"] == self.rows[0]["session"]:
                result["transcript"] = "/mock/01234567-1234-1234-1234-012345678999.jsonl"
            return result

        self.hub.nodes["mac"].call = changed
        await self.denied()

    async def test_shared_origin_cannot_cross_caller_node_or_isolation_boundaries(self):
        self.guide()
        with patch.dict(self.ctx, node="remote"):
            await self.denied()
        with patch.dict(self.ctx, caller="mac/wrong-pane"):
            await self.denied()
        with patch.object(self.hub.isolation, "identify", return_value={
            "task": self.tid, "id": "a" * 32, "binding": self.rows[0]["binding"],
        }):
            await self.denied()

    async def test_no_access_after_unlink_or_sharing_disabled(self):
        self.guide()
        self.hub.tasks.update(self.tid, {}, task_chats=self.rows[1:])
        await self.denied()
        self.hub.tasks.update(self.tid, {"context_sharing": "off"}, task_chats=self.rows)
        await self.denied()
