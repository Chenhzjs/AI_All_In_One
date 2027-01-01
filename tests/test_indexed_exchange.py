"""End-to-end task messages with a synthetic Mac node and private temporary storage."""
import json
import re
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from aihub import task_rules
from aihub.collaboration import Collaboration

if __package__:
    from . import test_task_child as child
else:
    import test_task_child as child


QUESTION = "对照现有接口核对这些字段。只读，不改文件。\n" + "\n".join(
    f"{i}. sample_field_{i}" for i in range(48))
ANSWER = "核对结果\n" + "\n".join(f"{i}. sample_field_{i} 已验证，类型和默认值一致。" for i in range(150))
REFERENCE = re.compile(r'read_member\(id="(T-\d+)",\s*member="(msg:[0-9a-f]+)"\)')


class IndexedExchange(unittest.IsolatedAsyncioTestCase):
    turn = child.TaskChild.turn
    invoke = child.TaskChild.invoke
    rpc = child.TaskChild.rpc
    pane = child.TaskChild.pane
    address = child.TaskChild.address
    files = child.TaskChild.files

    def setUp(self):
        child.TaskChild.setUp(self)
        self.state[0] = "idle"
        self.hub.nodes["mac"].info["mcp_tools"] = {"agy": 26, "claude": 26, "codex": 26}

    def reference(self, prompt, text):
        matches = REFERENCE.findall(prompt)
        self.assertEqual(len(matches), 1)
        tid, member = matches[0]
        self.assertEqual(tid, self.tid)
        self.assertNotIn(text[:40], prompt)
        self.assertNotIn(text[-40:], prompt)
        return dict(id=tid, member=member)

    async def read_as(self, i, args, *, error=False):
        with patch.dict(self.ctx, caller="mac/" + self.rows[i]["session"]):
            return await self.invoke("read_member", args, error=error)

    async def displayed(self, i):
        row = next(r for r in self.hub.tasks.get(self.tid)["task_chats"]
                   if r["binding"] == self.rows[i]["binding"])
        req = SimpleNamespace(match_info=dict(node="mac", session=row["session"]),
                              query=dict(task_id=self.tid, participant=row["id"], screen="0"))
        return json.loads((await self.hub.r_read(req)).text)["messages"][-1]["text"]

    async def send_question(self, text=QUESTION):
        result = await self.invoke(args=dict(self.question, text=text))
        self.assertEqual(result["status"], "waiting")
        return self.relay.items[0]

    async def answer(self, x, text):
        self.logs[1].append(dict(role="assistant", phase="final_answer", text=text))
        for _ in range(2):
            await self.relay.advance(x)
        self.assertEqual(x["status"], "delivered")

    async def test_long_messages_survive_restart_without_replacing_the_native_receipts(self):
        x = await self.send_question()
        question = self.reference(self.sent[0][1], QUESTION)
        self.relay = self.hub.collaboration = Collaboration(self.hub, self.data)
        self.assertEqual((await self.read_as(1, question))["text"], QUESTION)
        self.assertIn(QUESTION, await self.displayed(1))
        self.assertEqual(self.logs[1][0]["text"], self.sent[0][1])
        self.assertTrue((await self.invoke(args=dict(self.question, text=QUESTION)))["duplicate"])
        x = self.relay.items[0]
        await self.answer(x, ANSWER)
        self.assertEqual([i for i, _ in self.sent], [1, 0])
        reply = self.reference(self.sent[1][1], ANSWER)
        self.assertNotEqual(question, reply)
        self.assertGreater(len(ANSWER), 3500)
        self.assertLess(len(self.sent[1][1]), 600)
        self.assertIn(ANSWER, await self.displayed(0))
        self.assertEqual(self.logs[0][-1]["text"], self.sent[1][1])
        self.relay = self.hub.collaboration = Collaboration(self.hub, self.data)
        self.assertEqual((await self.read_as(0, reply))["text"], ANSWER)
        detail = await self.relay.handoff_detail(self.tid, x["id"])
        self.assertEqual((detail["question"], detail["reply"]), (QUESTION, ANSWER))
        self.assertEqual(len(self.sent), 2)

    async def test_gemini_indexed_return_has_plain_metadata_and_exact_address(self):
        source = self.turn(2)
        self.assertNotIn("@", self.logs[2][-1]["text"])
        self.question.update(session=source + ":codex")
        x = await self.send_question()
        self.assertIn("@agy → @codex", self.sent[0][1])
        self.assertEqual(x["to"], "@codex")
        await self.answer(x, ANSWER)
        reply = self.sent[1][1]
        self.assertNotIn("@", reply)
        ref = self.reference(reply, ANSWER)
        self.relay = self.hub.collaboration = Collaboration(self.hub, self.data)
        self.assertEqual(self.relay._header(self.relay.items[0], True), reply.splitlines()[0])
        self.assertEqual((await self.read_as(2, ref))["text"], ANSWER)
        self.assertIn(ANSWER, await self.displayed(2))
        address = self.relay._prompt_address(reply)[0]
        self.assertNotIn(address, self.relay.redact(reply))
        await self.files(2, "claim", source=address.replace(":agy:", ":@agy:"), error=True)
        self.assertTrue((await self.files(2, "claim", source=address))["ok"])
        await self.files(2, "release", source=address)

    async def test_gemini_merged_reply_preserves_body_guidance_and_receipt(self):
        self.question.update(session=self.turn(2) + ":codex")
        await self.answer(await self.send_question(), ANSWER)
        prompt = self.sent[-1][1]
        args = self.reference(prompt, ANSWER)
        note = "请继续检查 sample\\_name。\n不要改动文件。"
        entry = self.logs[2][-1]
        entry["text"] = prompt + "\r\n" + note
        self.relay = self.hub.collaboration = Collaboration(self.hub, self.data)
        self.assertEqual(await self.read_as(2, args), dict(kind="reply", text=ANSWER))
        await self.read_as(1, args, error=True)
        page = await self.hub._display_messages(self.tid, self.rows[2]["id"], dict(messages=[entry]))
        self.assertEqual(len(page["messages"]), 1)
        display, = page["messages"]
        self.assertIn(ANSWER, display["text"])
        self.assertEqual(display["relay_guidance"], note)
        self.assertEqual(entry["text"], prompt + "\r\n" + note)
        self.assertNotIn("relay_guidance", entry)
        self.logs[2].append(dict(role="user", text="[AIHub task T-9988] Different context"))
        await self.read_as(2, args, error=True)

    async def test_inline_gemini_reply_can_show_only_verified_merged_guidance(self):
        self.question.update(session=self.turn(2) + ":codex")
        await self.answer(await self.send_question("Check the draft."), "Reviewed.")
        prompt = self.sent[-1][1]
        self.assertNotIn("msg:", prompt)
        note = "Keep sample\\_name.\nVerify again."
        raw = prompt + "\r\n" + note + "\n" + task_rules.lead_guidance(self.tid)
        self.hub.collaboration = self.relay = Collaboration(self.hub, self.data)

        async def display(text, i=2):
            msg = dict(role="user", text=text)
            page = await self.hub._display_messages(self.tid, self.rows[i]["id"], dict(messages=[msg]))
            self.assertNotIn("relay_guidance", msg)
            self.assertEqual(page["messages"][0]["text"], text)
            return page["messages"][0].get("relay_guidance")

        self.assertEqual(await display(raw), note)
        for bad in (prompt, prompt + "\n" + task_rules.lead_guidance(self.tid),
                    raw.replace("Reviewed.", "Tampered."), raw + "\n[AIHub task T-9999] Other.",
                    raw + "\n" + self.source, "quote\n" + raw):
            self.assertIsNone(await display(bad))
        self.assertIsNone(await display(raw, 1))
        self.relay.items[0].pop("reply_digest")
        self.assertIsNone(await display(raw))

    async def test_gemini_merged_notice_requires_a_complete_unchanged_envelope(self):
        self.question.update(session=self.source + ":@agy")
        await self.send_question()
        prompt = self.sent[0][1]
        args = self.reference(prompt, QUESTION)
        entry = self.logs[2][-1]
        for changed in ("quoted\n" + prompt + "\ncontinue", prompt + " changed\ncontinue",
                        prompt[:-1] + "\ncontinue", prompt.replace("读取", "修改") + "\ncontinue",
                        prompt.replace("question q", "question x") + "\ncontinue",
                        prompt + "\n[AIHub task T-9999] changed", prompt + "\n" + prompt,
                        prompt + "\ncontinue\n" + task_rules.lead_guidance("T-9999"),
                        prompt + "\n" + task_rules.lead_guidance(self.tid),
                        prompt + "\n Return address " + self.source + ".", prompt + "\n" + args["member"]):
            entry["text"] = changed
            await self.read_as(2, args, error=True)
            self.assertNotIn(QUESTION, await self.displayed(2))
        entry["text"] = prompt + "\ncontinue"
        self.assertEqual(await self.read_as(2, args), dict(kind="assignment", text=QUESTION))
        other = self.hub.tasks.create(dict(title="Another", project="demo"))["id"]
        self.hub.tasks.update(other, {}, task_chats=self.rows)
        await self.read_as(2, args, error=True)

    async def test_gemini_merged_lead_reminder_is_hidden_and_preserves_indexed_read(self):
        self.question.update(session=self.turn(2) + ":codex")
        await self.answer(await self.send_question(), ANSWER)
        prompt = self.sent[-1][1]
        entry = self.logs[2][-1]
        old = f"[AIHub task status] {self.tid} 主控引导。执行先用 ask_agent 派本任务队友，禁内置子代理。"
        for cue in (task_rules.lead_guidance(self.tid), old):
            entry["text"] = prompt + "\n继续检查\n" + cue
            self.assertEqual((await self.read_as(2, self.reference(prompt, ANSWER)))["text"], ANSWER)
            page = await self.hub._display_messages(self.tid, self.rows[2]["id"], dict(messages=[entry]))
            self.assertEqual(page["messages"][0]["relay_guidance"], "继续检查")
        entry["text"] = prompt + "\n继续检查\n" + old.replace(self.tid, "T-9999")
        await self.read_as(2, self.reference(prompt, ANSWER), error=True)

    async def test_codex_merged_notice_is_not_a_gemini_receipt(self):
        await self.send_question()
        args = self.reference(self.sent[0][1], QUESTION)
        self.logs[1][0]["text"] += "\ncontinue"
        await self.read_as(1, args, error=True)
        self.assertNotIn(QUESTION, await self.displayed(1))

    async def test_gemini_short_assignment_preserves_user_mentions_and_old_headers(self):
        self.question.update(session=self.source + ":@agy")
        text = "Read @example.md and email-like text user@example.invalid"
        x = await self.send_question(text)
        prompt = self.sent[0][1]
        self.assertIn(text, prompt)
        self.assertNotIn("@", prompt.replace(text, ""))
        self.assertEqual(self.relay._header(x), prompt.splitlines()[0])
        x.pop("plain_question")
        self.assertIn("@claude → @agy", self.relay._header(x))
        self.logs[2][-1]["text"] = prompt.replace(prompt.splitlines()[0], self.relay._header(x))
        self.logs[2].append(dict(role="assistant", text="Reviewed."))
        for _ in range(2):
            await self.relay.advance(x)
        self.assertEqual(x["status"], "delivered")
        self.assertIn("@agy → @claude", self.sent[-1][1])

    async def test_old_gemini_address_survives_upgrade_and_new_reply(self):
        address = self.turn(2)
        original = self.logs[2][-1]["text"]
        legacy = address.replace(":agy:", ":@agy:")
        self.logs[2][-1]["text"] = original.replace(address, legacy)
        await self.files(2, "claim", source=address, error=True)
        self.assertTrue((await self.files(2, "claim", source=legacy))["ok"])
        await self.files(2, "release", source=legacy)
        self.question.update(session=legacy + ":@codex")
        x = await self.send_question()
        self.relay = self.hub.collaboration = Collaboration(self.hub, self.data)
        await self.answer(self.relay.items[0], "Done")
        self.assertEqual(len(self.sent), 2)
        self.assertNotIn("@", self.sent[-1][1])
        self.assertEqual(self.relay._header(x), self.sent[0][1].splitlines()[0])

    async def test_short_messages_and_boundary_lengths(self):
        text = "行\n" * 7 + "字" * 586
        x = await self.send_question(text)
        self.assertIn(text, self.sent[0][1])
        await self.answer(x, "检查完成。")
        self.assertIn("检查完成。", self.sent[1][1])
        for _, prompt in self.sent:
            self.assertNotRegex(prompt, REFERENCE)

    async def test_either_size_or_line_count_can_trigger_a_reference(self):
        x = await self.send_question("字" * 601)
        self.reference(self.sent[0][1], "字" * 601)
        lines = "\n".join(f"item {i}" for i in range(9))
        await self.answer(x, lines)
        args = self.reference(self.sent[1][1], lines)
        self.assertEqual((await self.read_as(0, args))["text"], lines)

    async def test_read_requires_the_same_task_member_and_sharing(self):
        await self.send_question()
        args = self.reference(self.sent[0][1], QUESTION)
        other = self.hub.tasks.create(dict(title="Other", project="demo"))["id"]
        self.hub.tasks.update(other, {}, task_chats=self.rows)
        for caller, request in ((1, dict(args, id=other)), (2, args), (1, dict(args, member="msg:../other"))):
            failure = await self.read_as(caller, request, error=True)
            self.assertNotIn("sample_field", str(failure))
        self.assertEqual((await self.read_as(1, args))["text"], QUESTION)
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        await self.read_as(1, args, error=True)
        self.hub.tasks.update(self.tid, {"context_sharing": "on"}, task_chats=self.rows[:1])
        await self.read_as(1, args, error=True)

    async def test_long_assignment_to_a_new_member_keeps_its_own_return_address(self):
        self.state[0] = "busy"
        result = await self.invoke(args=dict(self.args, text=QUESTION))
        self.assertEqual(result["session"], self.rows[3]["session"])
        args = self.reference(self.launches[0]["prompt"], QUESTION)
        self.assertNotEqual(self.address(3), self.source)
        self.assertEqual((await self.read_as(3, args))["text"], QUESTION)
        self.assertIn(QUESTION, await self.displayed(3))
        await self.read_as(2, args, error=True)

    async def test_no_index_for_a_member_without_mcp(self):
        self.hub.nodes["mac"].info["mcp_tools"]["codex"] = 0
        await self.send_question()
        self.assertIn(QUESTION, self.sent[0][1])
        self.assertNotRegex(self.sent[0][1], REFERENCE)

    async def test_private_files_do_not_put_bodies_in_the_journal_or_outlive_task_deletion(self):
        text = QUESTION + "\n" + self.source
        await self.send_question(text)
        args = self.reference(self.sent[0][1], QUESTION)
        file, = self.relay.messages.root.glob("*.json")
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(self.source, file.read_text())
        self.assertNotIn("sample_field", self.relay.file.read_text())
        self.assertIn("sample_field", (await self.invoke("read_member", args))["text"])
        record = json.loads(file.read_text())
        record["text"] = "replaced"
        file.write_text(json.dumps(record))
        await self.read_as(1, args, error=True)
        self.assertNotIn("replaced", await self.displayed(1))
        await self.hub.r_task_delete(SimpleNamespace(match_info={"tid": self.tid}))
        self.assertFalse(file.exists())

    async def test_changed_notice_or_task_context_does_not_expose_the_body(self):
        await self.send_question()
        prompt = self.sent[0][1]
        args = self.reference(prompt, QUESTION)
        self.logs[1][0]["text"] = prompt + " replaced"
        await self.read_as(1, args, error=True)
        self.assertNotIn(QUESTION, await self.displayed(1))
        self.logs[1][0]["text"] = prompt
        self.logs[1].append(dict(role="user", text="[AIHub task T-9988] Another request"))
        await self.read_as(1, args, error=True)

    async def test_new_pane_same_native_chat_can_resolve_after_many_tool_events(self):
        await self.send_question()
        args = self.reference(self.sent[0][1], QUESTION)
        self.rows[1].update(previous_sessions=["tmux:%1"], session="tmux:%11")
        self.hub.tasks.update(self.tid, {}, task_chats=self.rows)
        self.logs[1].extend(dict(role="tool", text="finished") for _ in range(500))
        async def read(method, **kw):
            result = await self.rpc(method, **kw)
            if method == "read":
                count = kw.get("limit", 500)
                result.update(messages=result["messages"][-count:], has_more=count < len(result["messages"]))
            return result
        self.hub.nodes["mac"].call = read
        self.assertEqual((await self.read_as(1, args))["text"], QUESTION)

    async def test_known_missing_tool_and_unattempted_paste_do_not_leave_bodies(self):
        self.rows[1]["mcp_missing"] = True
        x = await self.send_question()
        self.assertIn(QUESTION, self.sent[0][1])
        self.result = {"ok": False, "delivery": "not_attempted"}
        self.logs[1].append(dict(role="assistant", phase="final_answer", text=ANSWER))
        for _ in range(2):
            await self.relay.advance(x)
        self.assertEqual(x["status"], "blocked")
        self.assertFalse(list(self.relay.messages.root.glob("*.json")))
