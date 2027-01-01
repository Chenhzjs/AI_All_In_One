"""Per-speaker discussion delivery using synthetic native transcripts and a temporary journal."""
import json
import re
import unittest

if __package__:
    from . import test_discussion as fixture
else:
    import test_discussion as fixture


class DiscussionDelta(unittest.IsolatedAsyncioTestCase):
    turn = fixture.DiscussionTest.turn
    pane = fixture.DiscussionTest.pane
    rpc = fixture.DiscussionTest.rpc
    current = fixture.DiscussionTest.current
    start = fixture.DiscussionTest.start
    control = fixture.DiscussionTest.control
    poll = fixture.DiscussionTest.poll
    sent_turn = fixture.DiscussionTest.sent_turn
    answer = fixture.DiscussionTest.answer

    def setUp(self):
        fixture.DiscussionTest.setUp(self)
        self.hub.nodes["mac"].info["mcp_tools"] = {"agy": 28, "claude": 28, "codex": 28}

    def restart(self):
        self.hub.discussions = self.discussions = type(self.discussions)(self.hub, self.data)

    async def expect_texts(self, number, member, *texts):
        prompt = await self.sent_turn(number, member)
        entries = [json.loads(line) for line in prompt.splitlines() if line.startswith("{")]
        self.assertEqual([e.get("text") for e in entries], list(texts))
        history = self.current()["messages"]
        for entry in entries:
            self.assertGreater(entry["n"], 0)
            self.assertEqual(entry["text"], history[entry["n"] - 1]["text"])

    async def test_three_independent_read_positions_and_in_flight_user_input(self):
        await self.start(members=self.ids, rounds=0)
        await self.control("message", text="Keep the cache small")
        await self.expect_texts(1, 1, "Keep the cache small")
        await self.control("message", text="Include eviction costs")
        self.answer(1, "First proposal")
        await self.expect_texts(2, 2, "Keep the cache small", "Include eviction costs", "First proposal")
        self.restart()
        self.answer(2, "Second proposal")
        await self.expect_texts(3, 0, "Keep the cache small", "Include eviction costs", "First proposal",
                                "Second proposal")
        await self.control("message", text="No new dependencies")
        self.answer(0, "First recap")
        # The first reply was recorded after the user interjected, so a cursor
        # at that reply would lose a message.
        await self.expect_texts(4, 1, "Include eviction costs", "Second proposal", "No new dependencies", "First recap")
        self.answer(1, "Revised proposal")
        await self.expect_texts(5, 2, "No new dependencies", "First recap", "Revised proposal")
        self.restart()
        self.answer(2, "Alternative")
        await self.expect_texts(6, 0, "No new dependencies", "Revised proposal", "Alternative")

    async def test_rejected_delivery_does_not_consume_the_increment(self):
        await self.start(rounds=0)
        await self.control("message", text="Before retry")
        self.result = {"ok": False, "delivery": "not_attempted"}
        await self.expect_texts(1, 1, "Before retry")
        self.assertFalse(self.current()["submitted"])
        self.restart()
        self.discussions.current[self.tid]["retry"] = 0
        self.result = {"ok": True}
        await self.control("message", text="While waiting")
        await self.expect_texts(2, 1, "Before retry", "While waiting")
        self.answer(1, "Acknowledged")
        await self.expect_texts(3, 0, "Before retry", "While waiting", "Acknowledged")
        self.answer(0, "Continue")
        await self.expect_texts(4, 1, "Continue")

    async def test_same_text_at_a_new_position_is_delivered_once_again(self):
        await self.start(rounds=0)
        await self.control("message", text="Continue")
        await self.expect_texts(1, 1, "Continue")
        self.answer(1, "One")
        await self.expect_texts(2, 0, "Continue", "One")
        await self.control("message", text="Continue")
        self.answer(0, "Two")
        await self.expect_texts(3, 1, "Continue", "Two")

    async def test_finished_table_resumes_without_replaying_earlier_speeches(self):
        await self.start(rounds=1)
        await self.control("message", text="Initial request")
        await self.expect_texts(1, 1, "Initial request")
        self.answer(1, "Recommendation")
        await self.expect_texts(2, 0, "Initial request", "Recommendation")
        self.answer(0, "Round one summary")
        await self.poll(3)
        self.assertEqual(self.current()["state"], "finished")
        self.restart()
        await self.control("resume")
        await self.expect_texts(3, 1, "Round one summary")
        self.answer(1, "New evidence")
        await self.expect_texts(4, 0, "New evidence")

    async def test_immediate_summary_only_carries_late_input_to_the_same_host(self):
        await self.start(rounds=0)
        await self.expect_texts(1, 1)
        self.answer(1, "Guest feedback")
        await self.expect_texts(2, 0, "Guest feedback")
        await self.control("message", text="Please add costs")
        await self.control("summarize")
        self.restart()
        self.answer(0, "Host feedback")
        await self.expect_texts(3, 0, "Please add costs")
        self.answer(0, "Final summary")
        await self.poll(3)
        self.assertEqual(self.current()["state"], "finished")

    async def test_long_entries_are_indexed_and_short_updates_are_inline(self):
        question = "材料清单：" + "附录中的测量记录。" * 160
        answer = "分析意见：" + "保留延迟和吞吐量的对照数据。" * 270
        await self.start(rounds=0)
        await self.control("message", text=question)
        guest = await self.sent_turn(1, 1)
        self.assertIn("read_discussion", guest)
        self.assertIn("numbers=[1]", guest)
        self.assertNotIn(question[100:400], guest)
        self.answer(1, answer)
        await self.control("message", text="Reply in Chinese")
        host = await self.sent_turn(2, 0)
        self.assertIn("read_discussion", host)
        self.assertIn("numbers=[1,3]", host)
        self.assertIn("Reply in Chinese", host)
        self.assertNotIn(question[100:400], host)
        self.assertNotIn(answer[100:500], host)
        self.restart()
        self.assertEqual([m["text"] for m in self.current()["messages"]], [question, "Reply in Chinese", answer])
        self.answer(0, "Summary")
        await self.expect_texts(3, 1, "Reply in Chinese", "Summary")

    async def test_length_and_line_count_boundaries(self):
        exact = "行\n" * 7 + "字" * 586
        too_long = "甲" * 601
        too_many_lines = "\n".join(f"Question {i}" for i in range(9))
        await self.start(rounds=0)
        for text in (exact, too_long, too_many_lines):
            await self.control("message", text=text)
        prompt = await self.sent_turn(1, 1)
        self.assertIn(json.dumps(exact, ensure_ascii=False), prompt)
        self.assertNotIn(too_long, prompt)
        self.assertNotIn(json.dumps(too_many_lines, ensure_ascii=False), prompt)
        self.assertIn("read_discussion", prompt)
        self.assertIn("numbers=[2,3]", prompt)

    async def test_index_batches_respect_mcp_limit_without_dropping_entries(self):
        await self.start(rounds=0)
        for i in range(13):
            await self.control("message", text=f"item {i}\n" + "x\n" * 7 + "last")
        prompt = await self.sent_turn(1, 1)
        groups = [json.loads(s) for s in re.findall(r"numbers=(\[[0-9, ]+\])", prompt)]
        self.assertEqual([n for group in groups for n in group], list(range(1, 14)))
        self.assertTrue(all(len(group) <= 12 for group in groups))

    async def test_overflow_with_no_tools_waits_for_reconnection_without_losing_turn(self):
        await self.start(rounds=0)
        await self.sent_turn(1, 1)
        self.answer(1, "Large response" * 1000)
        tools = self.hub.nodes["mac"].info["mcp_tools"]
        tools["claude"] = 0
        await self.poll(4)
        self.assertEqual(self.current()["state"], "blocked")
        self.assertIn("MCP", self.current()["detail"])
        self.assertEqual(len(self.sent), 1)
        tools["claude"] = 28
        await self.control("resume")
        self.assertIn("numbers=[1]", await self.sent_turn(2, 0))

    async def test_old_in_flight_journal_keeps_late_user_input_and_converges_to_deltas(self):
        await self.start(rounds=0)
        await self.sent_turn(1, 1)
        await self.control("message", text="Important addition")
        self.answer(1, "Initial thought")
        await self.sent_turn(2, 0)
        # Only the fields from the previous release remain on disk.
        fields = set("id task born project state topic source host members rounds round order speaker opening "
                     "messages detail step auto_end since updated marker seen shared decision_step".split())
        path = self.discussions.path
        journal = json.loads(path.read_text())
        journal[self.tid] = {k: v for k, v in journal[self.tid].items() if k in fields}
        path.write_text(json.dumps(journal))
        self.restart()
        self.answer(0, "Host response")
        guest = await self.sent_turn(3, 1)
        self.assertIn("Important addition", guest)
        self.assertIn("Host response", guest)
        self.assertNotIn("Initial thought", guest)
        self.answer(1, "Second thought")
        await self.expect_texts(4, 0, "Second thought")
        self.answer(0, "New topic")
        self.restart()
        await self.expect_texts(5, 1, "New topic")
