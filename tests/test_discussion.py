"""User-controlled discussions on a synthetic Mac with verifiable CLI conversations."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from aihub.calls import Policy, Refused
from aihub.local_mac import PORT
from aihub.task_chats import WAIT_NOTE

if __package__:
    from . import test_task_child as child
else:
    import test_task_child as child


class DiscussionTest(unittest.IsolatedAsyncioTestCase):
    turn = child.TaskChild.turn
    pane = child.TaskChild.pane
    rpc = child.TaskChild.rpc
    invoke = child.TaskChild.invoke

    def setUp(self):
        child.TaskChild.setUp(self)
        self.state[0] = "idle"
        self.discussions = self.hub.discussions
        self.ids = [row["id"] for row in self.rows]
        self.topic = "比较两种缓存策略，列出取舍。"

    def current(self):
        return self.discussions.view(self.hub.tasks.get(self.tid))["current"]

    async def start(self, **changes):
        args = dict(action="start", topic=self.topic, host=self.ids[0], members=self.ids[:2],
                    rounds=1, invite="")
        view = await self.discussions.action(self.tid, {**args, **changes})
        return view["current"]

    async def control(self, action, **changes):
        args = dict(action=action, id=self.current()["id"])
        view = await self.discussions.action(self.tid, {**args, **changes})
        return view["current"]

    async def poll(self, count=1):
        for _ in range(count):
            await self.discussions._poll()
            await asyncio.sleep(0)

    async def sent_turn(self, count, speaker):
        for _ in range(6):
            if len(self.sent) >= count:
                break
            await self.poll()
        self.assertEqual(len(self.sent), count, self.current())
        member, prompt = self.sent[-1]
        self.assertEqual(member, speaker)
        self.assertNotIn(self.source, prompt)
        return prompt

    def answer(self, member, text):
        self.logs[member].append(dict(role="assistant", phase="final_answer", text=text))
        self.state[member] = "idle"

    async def get(self, path, key="web"):
        app = self.hub.app()
        app.freeze()
        req = make_mocked_request("GET", path, app=app, headers={
            "Host": f"127.0.0.1:{PORT}", "Authorization": "Bearer " + key,
        }).clone(remote="127.0.0.1")
        response = await app._handle(req)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        return json.loads(response.body)

    async def test_roster_skips_only_unchanged_visible_discussion(self):
        path = f"/api/tasks/{self.tid}/chats"
        d = await self.start()
        self.assertEqual((await self.get(path))["discussion"]["current"], d)
        versioned = path + f'?discussion_since={d["id"]}.{d["updated"]}.1'
        data = await self.get(versioned)
        self.assertEqual(data["discussion"], {"unchanged": True})
        self.assertTrue(data["participants"])
        current = await self.control("message", text="New follow-up")
        self.assertEqual((await self.get(versioned))["discussion"]["current"], current)
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        self.assertEqual((await self.get(versioned))["discussion"], {"enabled": False, "current": None})

    async def test_live_roles_refresh_without_changing_addresses_or_archives(self):
        path = f"/api/tasks/{self.tid}/discussion"
        original = await self.start()
        saved = self.discussions.path.read_bytes()
        self.hub.tasks.update(self.tid, {}, task_chat_roles={self.ids[0]: "reviewer", self.ids[2]: "other"})
        view = await self.get(path + f'?since={original["id"]}.{original["updated"]}.1')
        current = view["current"]
        self.assertEqual(current["members"], [dict(original["members"][0], role="reviewer"), original["members"][1]])
        self.assertEqual(self.discussions.path.read_bytes(), saved)
        version = f'?since={current["id"]}.{current["updated"]}.1'
        self.assertEqual(await self.get(path + version), {"unchanged": True})
        self.hub.tasks.update(self.tid, {}, task_chat_roles={self.ids[0]: "writer"})
        self.assertEqual((await self.get(path + version))["current"]["members"][0]["role"], "writer")
        await self.control("stop")
        await self.start(topic="Next topic")
        archived = (await self.get(path + "?archive=" + original["id"]))["archived"]
        self.assertEqual(archived["members"], original["members"])

    async def test_roundtable_routes_are_read_only_scoped_and_do_not_contact_agents(self):
        path = f"/api/tasks/{self.tid}/discussion"
        self.assertEqual(await self.get(path), {"enabled": True, "current": None})
        await self.start()
        await self.sent_turn(1, 1)
        current = await self.control("message", text="Message for the next speaker")
        before = self.discussions.path.read_bytes(), self.hub.revision
        with patch.object(self.hub.nodes["mac"], "call") as rpc, patch.object(self.hub.tasks, "all") as scan:
            view = await self.get(path)
            item, = (await self.get("/api/discussions"))["items"]
            for route in (path, "/api/discussions"):
                with self.assertRaises(web.HTTPUnauthorized):
                    await self.get(route, key="cli")
            rpc.assert_not_called()
            scan.assert_not_called()
        self.assertEqual(before, (self.discussions.path.read_bytes(), self.hub.revision))
        self.assertEqual(view, {"enabled": True, "current": current})
        version = f'{current["id"]}.{current["updated"]}.1'
        self.assertEqual(await self.get(path + "?since=" + version), {"unchanged": True})
        self.assertEqual(await self.get(path + "?since=older"), view)
        self.assertTrue(json.loads((await self.hub.r_tasks(None)).body)[0]["discussion_active"])
        self.assertEqual([m["agent"] for m in current["members"]], ["claude", "codex"])
        self.assertTrue(all(set(m) == {"id", "handle", "agent"} for m in current["members"]))
        self.assertTrue(current["submitted"])
        self.assertNotIn("marker", current)
        self.assertEqual(set(item), {"task", "id", "topic", "state", "round", "rounds", "updated"})
        self.assertEqual(item["id"], current["id"])
        self.assertNotIn("Message for the next speaker", str(item))
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        self.assertEqual(await self.get(path), {"enabled": False, "current": None})
        self.assertEqual(await self.get("/api/discussions"), {"items": []})
        self.assertEqual(await self.get(path + "?since=" + version), {"enabled": False, "current": None})
        self.assertNotIn("discussion_active", json.loads((await self.hub.r_tasks(None)).body)[0])

    async def test_recent_topics_filter_missing_moved_and_recreated_tasks_and_survive_restart(self):
        await self.start()
        other = self.hub.tasks.create(dict(title="Other task", project="demo"))["id"]
        self.hub.tasks.update(other, {}, task_chats=[self.rows[2]])
        await self.discussions.action(other, dict(action="start", topic="New topic",
                                                  host=self.ids[2], members=self.ids[2:]))

        def topics():
            return [row["task"] for row in self.hub.discussions.recent()]

        self.assertEqual(topics(), [other, self.tid])
        await self.control("pause")
        self.assertEqual(topics(), [self.tid, other])
        old = json.loads(self.discussions.path.read_text())
        old[other].pop("updated")
        self.discussions.path.write_text(json.dumps(old))
        self.hub.discussions = self.discussions = type(self.discussions)(self.hub, self.data)
        self.assertEqual(topics(), [self.tid, other])
        self.assertEqual(self.discussions.recent()[-1]["updated"], old[other]["since"])
        self.hub.tasks.update(other, {"project": ""})
        self.assertEqual(topics(), [self.tid])
        self.hub.tasks.update(other, {"project": "demo"})
        self.discussions.current[self.tid]["born"] = "earlier"
        self.assertEqual(topics(), [other])
        self.hub.tasks.delete(other)
        self.assertEqual(topics(), [])

    async def test_only_successful_task_deletion_forgets_its_discussion(self):
        await self.start()
        req = SimpleNamespace(match_info={"tid": self.tid})
        with patch.object(self.hub.tasks, "delete", side_effect=OSError):
            with self.assertRaises(OSError):
                await self.hub.r_task_delete(req)
        self.assertEqual(self.current()["topic"], self.topic)
        await self.hub.r_task_delete(req)
        self.assertNotIn(self.tid, self.discussions.current)
        self.assertNotIn(self.tid, json.loads(self.discussions.path.read_text()))

    async def test_guest_turns_then_host_each_round_and_no_infinite_replies(self):
        current = await self.start(members=self.ids, rounds=2)
        self.assertEqual(current["host"], self.ids[0])
        self.assertEqual(current["rounds"], 2)
        order = [1, 2, 0, 1, 2, 0]
        for number, member in enumerate(order, 1):
            prompt = await self.sent_turn(number, member)
            current = self.current()
            self.assertEqual(current["phase"], "summary" if number == len(order) else "turn")
            self.assertEqual(current["next_speaker"], self.ids[order[number]] if number < len(order) else "")
            self.assertIn(self.topic, prompt)
            if member == 2:
                self.assertNotIn("@", prompt)
            if number > 1:
                self.assertIn(f"Opinion {number - 1}", prompt)
            self.assertNotIn("Unfinished thought", prompt)
            if number == 1:
                self.logs[member].append(dict(role="assistant", phase="commentary", text="Unfinished thought"))
                await self.poll(3)
                self.assertEqual(len(self.sent), 1)
            self.answer(member, f"Opinion {number}")
        await self.poll(6)
        self.assertEqual([i for i, _ in self.sent], order)
        self.assertEqual(len({p.splitlines()[0] for _, p in self.sent}), len(order))
        current = self.current()
        self.assertEqual(current["state"], "finished")
        self.assertEqual((current["phase"], current["next_speaker"], current["submitted"]), ("ended", "", False))
        opinions = [m for m in current["messages"] if m["author"] != "user"]
        self.assertEqual([m["author"] for m in opinions], [self.ids[i] for i in order])
        self.assertEqual([m["round"] for m in opinions], [1, 1, 1, 2, 2, 2])
        self.assertEqual(opinions[-1]["text"], "Opinion 6")
        response = await self.hub.r_task_chats(SimpleNamespace(match_info={"tid": self.tid}))
        public = json.loads(response.text)["discussion"]["current"]
        self.assertEqual(public["id"], current["id"])
        for private in (self.source, "binding", "relay_link", "Unfinished thought"):
            self.assertNotIn(private, str(public))

    async def test_default_discussion_keeps_history_and_accepts_input_after_sixty_turns(self):
        view = await self.discussions.action(self.tid, dict(action="start", topic=self.topic,
                                                          host=self.ids[0], members=self.ids[:2]))
        self.assertEqual(view["current"]["rounds"], 0)
        for number in range(1, 61):
            member = number % 2
            prompt = await self.sent_turn(number, member)
            self.assertNotIn("/0 ·", prompt)
            self.assertNotIn("最后总结", prompt)
            self.assertEqual(self.current()["phase"], "turn")
            self.answer(member, f"Opinion {number}")
        await self.poll(2)
        self.assertEqual(self.current()["round"], 31)
        await self.control("message", text="Keep all previous comments")
        self.assertIn("Keep all previous comments", await self.sent_turn(61, 1))
        await self.control("stop")
        self.hub.discussions = self.discussions = type(self.discussions)(self.hub, self.data)
        self.assertEqual(len(self.current()["messages"]), 61)
        self.assertEqual(self.current()["messages"][0]["text"], "Opinion 1")
        await self.poll(2)
        self.assertEqual(len(self.sent), 61)

    async def test_unbounded_discussion_saves_host_summary_without_the_end_marker(self):
        view = await self.discussions.action(self.tid, dict(action="start", topic=self.topic,
                                                          host=self.ids[0], members=self.ids[:2]))
        current = view["current"]
        self.assertEqual(current["rounds"], 0)
        guest_tag = f"[AIHub discussion end {current['id']}-1]"
        self.assertNotIn(guest_tag, await self.sent_turn(1, 1))
        self.answer(1, f"Guest proposal\n{guest_tag}")
        host_tag = f"[AIHub discussion end {current['id']}-2]"
        self.assertIn(host_tag, await self.sent_turn(2, 0))
        summary = "共识是先试用本地缓存。\n剩余风险是跨设备同步延迟。"
        self.answer(0, f"{summary}\n\n{host_tag}")
        await self.poll(5)
        self.assertEqual(len(self.sent), 2)
        self.hub.discussions = self.discussions = type(self.discussions)(self.hub, self.data)
        saved = self.current()
        self.assertEqual((saved["state"], saved["phase"]), ("finished", "ended"))
        self.assertEqual(saved["messages"][-1]["text"], summary)

    async def test_quoted_embedded_stale_and_bare_markers_do_not_end_discussion(self):
        current = await self.start(rounds=0)
        previous = ""
        for number, template in enumerate(("Quoted\n> {tag}", "Example\n{tag}\nMore text",
                                            "Earlier\n{previous}", "{tag}"), 1):
            step = number * 2
            await self.sent_turn(step - 1, 1)
            self.answer(1, "Guest proposal")
            await self.sent_turn(step, 0)
            tag = f"[AIHub discussion end {current['id']}-{step}]"
            self.answer(0, template.format(tag=tag, previous=previous))
            previous = tag
            await self.poll(2)
            self.assertEqual((self.current()["state"], self.current()["round"]), ("active", number + 1))

    async def test_late_input_or_manual_mode_prevents_host_auto_end(self):
        for auto_end in (True, False):
            current = await self.start(rounds=0, auto_end=auto_end)
            tag = f"[AIHub discussion end {current['id']}-2]"
            start = len(self.sent)
            await self.sent_turn(start + 1, 1)
            self.answer(1, "Guest proposal")
            host = await self.sent_turn(start + 2, 0)
            if auto_end:
                self.assertIn(tag, host)
                await self.control("message", text="Please also discuss offline access")
            else:
                self.assertNotIn(tag, host)
            self.answer(0, f"Summary and recommendation\n{tag}")
            next_turn = await self.sent_turn(start + 3, 1)
            if auto_end:
                self.assertIn("Please also discuss offline access", next_turn)
            await self.control("stop")

    async def test_no_self_conversation_and_finish_from_waiting(self):
        await self.start(members=self.ids[:1], rounds=0)
        await self.sent_turn(1, 0)
        self.answer(0, "First response")
        await self.poll(5)
        self.assertEqual(self.current()["phase"], "waiting")
        with self.assertRaises(Refused):
            await self.control("resume")
        self.assertEqual(len(self.sent), 1)
        await self.control("message", text="One more question")
        self.assertIn("One more question", await self.sent_turn(2, 0))
        self.answer(0, "Second response")
        await self.poll(5)
        self.assertEqual(len(self.sent), 2)
        closing = await self.control("summarize")
        self.assertTrue(closing["finishing"])
        self.assertEqual((closing["phase"], closing["next_speaker"]), ("summary", ""))
        self.assertIn("最后总结", await self.sent_turn(3, 0))
        self.answer(0, "Summary")
        await self.poll(4)
        self.assertEqual(self.current()["state"], "finished")
        self.assertFalse(self.current()["finishing"])
        self.assertEqual(len(self.sent), 3)

    async def test_host_toggle_never_grants_permission_to_an_earlier_turn(self):
        current = await self.start(rounds=0, auto_end=False)
        self.assertFalse(current["auto_end"])
        with self.assertRaises(Refused):
            await self.control("auto_end", enabled="false")
        for n in (1, 2, 3):
            await self.sent_turn(2*n-1, 1)
            self.answer(1, "Feedback")
            prompt = await self.sent_turn(2*n, 0)
            tag = f"[AIHub discussion end {current['id']}-{2*n}]"
            self.assertEqual(tag in prompt, n != 1)
            if n == 2:
                self.assertFalse((await self.control("auto_end", enabled=False))["auto_end"])
            if n < 3:
                self.assertTrue((await self.control("auto_end", enabled=True))["auto_end"])
            self.hub.discussions = self.discussions = type(self.discussions)(self.hub, self.data)
            self.answer(0, f"Recommendation\n{tag}")
        await self.poll(4)
        self.assertEqual(self.current()["state"], "finished")
        self.assertEqual(len(self.sent), 6)

    async def test_host_receives_latest_user_constraint_after_long_guest_replies(self):
        await self.start(rounds=0)
        await self.sent_turn(1, 1)
        self.answer(1, "First response")
        await self.sent_turn(2, 0)
        note = "Build for offline use"
        await self.control("message", text=note)
        self.answer(0, "First recap")
        await self.sent_turn(3, 1)
        d = self.discussions.current[self.tid]
        d["messages"].extend(dict(author=self.ids[1], text="X"*1000, ts=1, round=2) for _ in range(7))
        d["seen"] = len(d["messages"])
        self.answer(1, "Updated response")
        self.assertIn(note, await self.sent_turn(4, 0))

    async def test_legacy_setting_manual_mode_and_explicit_rounds(self):
        await self.start(rounds=0)
        d = self.discussions.current[self.tid]
        d.pop("auto_end")
        self.discussions._save(d)
        self.hub.discussions = self.discussions = type(self.discussions)(self.hub, self.data)
        self.assertFalse(self.current()["auto_end"])
        await self.control("stop")
        with self.assertRaises(ValueError):
            await self.start(rounds=0, auto_end=1)
        current = await self.start(rounds=2)
        self.assertFalse(current["auto_end"])
        with self.assertRaises(Refused):
            await self.control("auto_end", enabled=True)

    async def test_queued_summary_waits_for_paused_guest_and_keeps_user_input(self):
        await self.start(members=self.ids, rounds=0)
        await self.control("message", text="A" * 2000)
        await self.sent_turn(1, 1)
        await self.control("pause")
        await self.control("message", text="B" * 2000)
        closing = await self.control("summarize")
        self.assertTrue(closing["finishing"] and closing["submitted"])
        self.assertEqual((closing["state"], closing["phase"], closing["next_speaker"]),
                         ("active", "turn", self.ids[0]))
        self.assertEqual(await self.control("summarize"), closing)
        for action in ("message", "resume", "pause"):
            with self.assertRaises(Refused):
                await self.control(action, text="One more")
        await self.poll(3)
        self.assertEqual(len(self.sent), 1)
        self.answer(1, "Guest response")
        final = await self.sent_turn(2, 0)
        for text in ("A" * 2000, "B" * 2000, "Guest response", "最后总结"):
            self.assertIn(text, final)
        self.assertEqual((await self.control("summarize"))["phase"], "summary")
        self.answer(0, "Summary")
        await self.poll(4)
        self.assertEqual((await self.control("summarize"))["state"], "finished")
        self.assertEqual(len(self.sent), 2)

    async def test_in_flight_host_turn_is_not_the_requested_summary_after_restart(self):
        await self.start(rounds=0)
        await self.sent_turn(1, 1)
        self.answer(1, "Guest reply")
        ordinary = await self.sent_turn(2, 0)
        self.assertNotIn("最后总结", ordinary)
        await self.control("summarize")
        self.hub.discussions = self.discussions = type(self.discussions)(self.hub, self.data)
        self.assertTrue(self.current()["finishing"])
        self.assertEqual(self.current()["phase"], "turn")
        self.answer(0, "Round recap")
        final = await self.sent_turn(3, 0)
        # The host already has its own recap. A separate summary request must not echo it.
        self.assertNotIn("Round recap", final)
        self.assertNotIn("Guest reply", final)
        self.assertEqual(self.current()["messages"][-1]["text"], "Round recap")
        self.assertIn("最后总结", final)
        self.hub.discussions = self.discussions = type(self.discussions)(self.hub, self.data)
        self.assertEqual(self.current()["phase"], "summary")
        self.answer(0, "Final answer")
        await self.poll(5)
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.current()["state"], "finished")

    async def test_start_summary_while_reading_skips_guest_and_stop_cancels_pending_summary(self):
        await self.start(rounds=0)
        read = self.relay._read

        async def finish_during_read(*args, **kwargs):
            result = await read(*args, **kwargs)
            await self.control("summarize")
            return result

        with patch.object(self.relay, "_read", finish_during_read):
            await self.poll()
        self.assertFalse(self.sent)
        self.assertIn("最后总结", await self.sent_turn(1, 0))
        await self.control("stop")
        self.answer(0, "Late summary")
        await self.poll(4)
        self.assertFalse(self.current()["messages"])
        self.assertFalse(self.current()["finishing"])
        self.assertEqual(self.current()["state"], "stopped")

    async def test_summary_replaces_an_unattempted_turn_instead_of_retrying_it(self):
        await self.start(rounds=0)
        call = self.hub.nodes["mac"].call

        async def finish_during_paste(method, **kwargs):
            if method == "relay_send":
                await self.control("summarize")
                return {"ok": False, "delivery": "not_attempted"}
            return await call(method, **kwargs)

        with patch.object(self.hub.nodes["mac"], "call", finish_during_paste):
            await self.poll()
        self.assertEqual(self.current()["phase"], "summary")
        self.assertIn("最后总结", await self.sent_turn(1, 0))

    async def test_existing_final_summary_reused_unless_later_input_would_be_lost(self):
        for late in (False, True):
            await self.start(members=self.ids[:1], rounds=1)
            count = len(self.sent) + 1
            await self.sent_turn(count, 0)
            if late:
                await self.control("message", text="An additional constraint")
            await self.control("summarize")
            self.answer(0, "Already submitted summary")
            if late:
                count += 1
                self.assertIn("An additional constraint", await self.sent_turn(count, 0))
                self.answer(0, "Revised summary")
            await self.poll(4)
            self.assertEqual(self.current()["state"], "finished")
            self.assertEqual(len(self.sent), count)

    async def test_interjection_during_an_answer_reaches_the_next_speaker_only(self):
        await self.start()
        await self.sent_turn(1, 1)
        self.state[1] = "busy"
        note = "请优先考虑离线用户。"
        await self.control("message", text=note)
        await self.poll(3)
        self.assertEqual(len(self.sent), 1)
        self.answer(1, "Proposed strategy " + self.source)
        host = await self.sent_turn(2, 0)
        self.assertIn(note, host)
        self.assertIn("Proposed strategy", host)
        self.assertNotIn(self.source, str(self.current()))
        self.assertEqual([m["text"] for m in self.current()["messages"] if m["author"] == "user"
                          and m["text"] == note], [note])

    async def test_human_and_one_agent_get_one_last_summary_for_late_input(self):
        await self.start(members=self.ids[:1])
        await self.sent_turn(1, 0)
        await self.control("message", text="Include performance implications")
        self.assertEqual(self.current()["next_speaker"], self.ids[0])
        self.answer(0, "Initial summary")
        final = await self.sent_turn(2, 0)
        self.assertEqual(self.current()["next_speaker"], "")
        self.assertIn("Include performance implications", final)
        with self.assertRaises((ValueError, Refused)):
            await self.control("message", text="Keep going forever")
        self.answer(0, "Updated summary")
        await self.poll(5)
        self.assertEqual(self.current()["state"], "finished")
        self.assertEqual(len(self.sent), 2)

    async def test_busy_approval_pause_resume_stop_and_stale_controls(self):
        self.state[1] = "busy"
        session = await self.start()
        await self.poll(2)
        self.state[1] = "attention"
        await self.poll(2)
        self.assertFalse(self.sent)
        paused = await self.control("pause")
        self.assertEqual((paused["state"], paused["phase"], paused["submitted"]), ("paused", "turn", False))
        self.state[1] = "idle"
        await self.poll(3)
        self.assertFalse(self.sent)
        await self.control("resume")
        await self.sent_turn(1, 1)
        self.assertEqual((await self.control("stop"))["state"], "stopped")
        self.answer(1, "Late answer")
        await self.poll(4)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.current()["state"], "stopped")
        second = await self.start(topic="Choose a different strategy")
        self.assertNotEqual(session["id"], second["id"])
        with self.assertRaises((ValueError, Refused)):
            await self.control("stop", id=session["id"])
        self.assertEqual(self.current()["id"], second["id"])

    async def test_restart_reads_in_flight_turn_without_reposting(self):
        first = await self.start()
        await self.sent_turn(1, 1)
        self.hub.discussions = self.discussions = type(self.discussions)(self.hub, self.data)
        self.assertEqual(self.current()["id"], first["id"])
        with patch.dict(self.hub.nodes, {}, clear=True):
            await self.poll(2)
            self.assertEqual(self.current()["state"], "active")
        await self.poll(3)
        self.assertEqual(len(self.sent), 1)
        self.answer(1, "Verified answer")
        self.logs[1].append(dict(role="user", text="Unrelated question"))
        self.answer(1, "Unrelated answer")
        reply = await self.sent_turn(2, 0)
        self.assertIn("Verified answer", reply)
        self.assertNotIn("Unrelated answer", reply)

    async def test_two_starts_and_overlapping_polls_cannot_double_send(self):
        results = await asyncio.gather(self.start(), self.start(), return_exceptions=True)
        ids = {r["id"] for r in results if isinstance(r, dict)}
        self.assertEqual(ids, {self.current()["id"]})
        self.assertTrue(all(isinstance(r, (dict, ValueError, Refused)) for r in results))
        await asyncio.gather(self.poll(3), self.poll(3))
        self.assertEqual([i for i, _ in self.sent], [1])

    async def test_late_read_cannot_use_previous_speaker_for_new_turn(self):
        await self.start()
        await self.sent_turn(1, 1)
        self.answer(1, "First response")
        await self.poll()  # First stable sample.
        read = self.relay._read

        async def overlapping_read(*args, **kwargs):
            page = await read(*args, **kwargs)
            await asyncio.sleep(0)  # Both workers have a snapshot of the same guest.
            return page

        with patch.object(self.relay, "_read", overlapping_read):
            await asyncio.gather(self.poll(), self.poll())
        await self.sent_turn(2, 0)
        self.assertEqual([i for i, _ in self.sent], [1, 0])

    async def test_unconfirmed_submit_never_reposts_or_accepts_unrelated_answer(self):
        self.result = {"ok": False, "delivery": "uncertain"}
        await self.start()
        await self.sent_turn(1, 1)
        self.logs[1].append(dict(role="user", text="Another request"))
        self.answer(1, "Other response")
        self.result = {"ok": True}
        await self.poll(4)
        self.assertEqual([i for i, _ in self.sent], [1])
        self.assertNotIn("Other response", str(self.current()))

    async def pending_gemini(self):
        conn = self.hub.nodes["mac"]
        conn.info["delivery_receipts"] = True
        self.receipt = "abcd" * 8
        self.checks = []

        async def rpc(method, **kw):
            if method != "check_delivery":
                return await self.rpc(method, **kw)
            reserved = self.hub.task_chats.reserves("mac", self.rows[2]["session"])
            self.checks.append((kw.get("delivery_id"), kw.get("recover"), reserved))
            return dict(ok=True, delivery_id=self.receipt, delivery="delivered", enter_count=1, can_recover=False)

        conn.call = rpc
        self.result = dict(ok=False, delivery="unknown", delivery_id=self.receipt)
        await self.start(members=self.ids[::2])
        prompt = await self.sent_turn(1, 2)
        self.result = {"ok": True}
        self.assertNotIn(self.receipt, self.discussions.path.read_text())
        self.assertNotIn(self.receipt, str(self.current()))
        return prompt

    async def test_gemini_recovers_original_draft_once_then_collects_its_answer(self):
        prompt = await self.pending_gemini()
        self.state[2] = "starting"  # Gemini hides the idle hint while displaying a paste.
        await asyncio.gather(self.poll(2), self.poll(2))
        self.assertEqual(self.checks, [(self.receipt, True, True)])
        self.assertFalse(self.hub.task_chats.reserves("mac", self.rows[2]["session"]))
        self.assertEqual(self.sent, [(2, prompt)])
        self.logs[2].append(dict(role="user", text=prompt))
        self.answer(2, "Gemini response")
        self.assertIn("Gemini response", await self.sent_turn(2, 0))
        self.assertEqual(len(self.checks), 1)

    async def test_gemini_skips_recovery_after_log_entry_conflict_or_restart(self):
        for case in ("logged", "busy", "attention", "reserved", "pause", "restart", "reconnect"):
            with self.subTest(case=case):
                self.state[2] = "idle"
                self.sent.clear()
                prompt = await self.pending_gemini()
                if case == "logged":
                    self.logs[2].append(dict(role="user", text=prompt))
                elif case in ("busy", "attention"):
                    self.state[2] = case
                elif case == "pause":
                    await self.control("pause")
                elif case == "restart":
                    self.hub.discussions = self.discussions = type(self.discussions)(self.hub, self.data)
                elif case == "reconnect":
                    self.hub.nodes["mac"] = SimpleNamespace(**vars(self.hub.nodes["mac"]))
                reservation = {("mac", self.rows[2]["session"]): self.tid} if case == "reserved" else {}
                with patch.dict(self.hub.task_chats._sending, reservation):
                    await self.poll()
                if case == "pause":
                    await self.control("resume")
                self.state[2] = "idle"
                await self.poll(2)  # Returning to idle cannot revive a discarded receipt.
                self.assertFalse(self.checks)
                self.assertEqual(self.sent, [(2, prompt)])
                await self.control("stop")

    async def test_never_advance_when_member_is_removed_or_task_stops_sharing(self):
        await self.start()
        await self.sent_turn(1, 1)
        self.answer(1, "Private answer")
        self.hub.tasks.update(self.tid, {}, task_chats=[self.rows[0], self.rows[2]])
        await self.poll(4)
        self.assertEqual(len(self.sent), 1)
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        self.assertNotIn(self.topic, str(self.current()))
        with self.assertRaises((ValueError, Refused)):
            await self.start(members=self.ids[::2])

    async def test_explicit_round_count_is_optional_and_not_limited_to_three(self):
        await self.start(rounds=5)
        self.assertEqual(self.current()["rounds"], 5)
        await self.control("stop")
        self.assertEqual(self.current()["state"], "stopped")

    async def test_invalid_bounds_unlinked_and_isolated_participants(self):
        for change in (dict(rounds=-1), dict(rounds=2.5), dict(rounds=True), dict(topic="  "),
                       dict(host="missing"), dict(members=[self.ids[0], "unknown"]), dict(invite="unknown")):
            with self.subTest(change=change), self.assertRaises((ValueError, Refused)):
                await self.start(**change)
        isolated = dict(self.rows[1], isolation_id="a" * 32)
        self.hub.tasks.update(self.tid, {}, task_chats=[self.rows[0], isolated])
        with self.assertRaises((ValueError, Refused)):
            await self.start()
        self.assertFalse(self.sent)
        self.assertFalse(self.launches)

    async def test_mcp_gemini_invites_existing_codex_and_moderates(self):
        listing = await self.hub.mcp_one({"id": 1, "method": "tools/list"}, self.ctx)
        schema = next(t["inputSchema"] for t in listing["result"]["tools"] if t["name"] == "start_discussion")
        self.assertNotIn("rounds", schema["required"])
        self.assertEqual(schema["properties"]["rounds"]["default"], 0)
        self.assertTrue(schema["properties"]["auto_end"]["default"])
        self.state[2] = "busy"
        args = dict(source=self.turn(2), topic=self.topic, invite="codex", rounds=1)
        reply = await self.invoke("start_discussion", args)
        self.assertFalse(reply["auto_end"])
        self.assertEqual((await self.invoke("start_discussion", args))["id"], reply["id"])
        current = self.current()
        self.assertEqual(reply["id"], current["id"])
        self.assertEqual(current["host"], self.ids[2])
        self.assertEqual({m["id"] for m in current["members"]}, {self.ids[1], self.ids[2]})
        self.assertFalse(self.launches)
        await self.sent_turn(1, 1)
        self.answer(1, "Guest response")
        await self.poll(3)
        self.assertEqual(len(self.sent), 1)
        self.state[2] = "idle"
        self.assertIn("Guest response", await self.sent_turn(2, 2))

    async def test_newly_pinned_chat_waits_for_native_log(self):
        import time
        from aihub.task_chats import TaskChatConflict
        member = dict(self.rows[1], started=int(time.time()))
        self.hub.tasks.update(self.tid, {}, task_chats=[self.rows[0], member])
        await self.start()
        with patch.object(self.relay, "_read", side_effect=TaskChatConflict("not ready")):
            await self.poll(2)
        self.assertFalse(self.sent)
        self.assertEqual(self.current()["state"], "active")
        await self.sent_turn(1, 1)

    async def test_waiting_guest_is_reused_without_starting_another(self):
        self.state[1] = "attention"
        reply = await self.invoke("start_discussion", dict(source=self.turn(2), topic=self.topic, invite="codex"))
        self.assertEqual(reply["rounds"], 0)
        await self.poll(2)
        self.assertFalse(self.launches or self.sent)
        self.state[1] = "idle"
        await self.sent_turn(1, 1)

    async def test_isolated_guest_is_never_replaced_by_an_automatic_launch(self):
        isolated = dict(self.rows[1], isolation_id="a" * 32)
        self.hub.tasks.update(self.tid, {}, task_chats=[self.rows[0], isolated])
        with self.assertRaises((ValueError, Refused)):
            await self.start(members=self.ids[:1], invite="codex")
        self.assertFalse(self.launches)

    async def test_mcp_invite_starts_and_links_one_missing_guest(self):
        self.task = self.hub.tasks.update(self.tid, {}, task_chats=[self.rows[2]])
        member, = await self.hub.task_chats.participants(self.tid)
        note = self.hub.task_chats.context_note(self.task, member, [])
        self.logs[2].append(dict(role="user", text="Discuss the design.\n\n" + note))
        source = self.relay._prompt_address(note)[0]
        args = dict(source=source, topic=self.topic, invite="codex", rounds=1)
        with patch.dict(self.ctx, policy=Policy("local-cli", {"read", "tasks", "send"}, ["mac"])):
            await self.invoke("start_discussion", args, error=True)
        with patch.object(self.hub.calls, "max_concurrent", 0):
            await self.invoke("start_discussion", args, error=True)
        self.assertFalse(self.launches)
        await self.invoke("start_discussion", args)
        await self.poll(2)
        self.assertEqual(len(self.launches), 1)
        self.assertIn(WAIT_NOTE, self.launches[0]["prompt"])
        self.assertNotIn(source, self.launches[0]["prompt"])
        self.assertFalse(self.sent)
        self.answer(3, "Ready")
        await self.sent_turn(1, 3)
        members = self.hub.tasks.get(self.tid)["task_chats"]
        self.assertEqual([r["binding"] for r in members], [self.rows[2]["binding"], self.rows[3]["binding"]])
        self.assertEqual({m["id"] for m in self.current()["members"]}, {r["id"] for r in members})

    async def test_discussion_prompt_cannot_start_another_discussion_or_delegate(self):
        await self.start()
        prompt = await self.sent_turn(1, 1)
        source = self.relay._prompt_address(prompt)[0]
        await self.control("stop")  # The active-discussion check alone would mask a recursive invitation.
        await self.invoke("start_discussion", dict(source=source, topic=self.topic, invite="agy"), error=True)
        await self.invoke("ask_agent", dict(self.args, source=source), error=True)
        self.assertEqual(self.current()["state"], "stopped")
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.launches)

    async def test_mcp_rejects_foreign_stale_or_untrusted_requests(self):
        args = dict(source=self.source, topic=self.topic, participants=["@codex"])
        for override in (dict(node="remote"), dict(caller="mac/tmux:%1"),
                         dict(policy=Policy("reader", {"read"}, ["mac"]))):
            with self.subTest(override=override), patch.dict(self.ctx, **override):
                await self.invoke("start_discussion", args, error=True)
        other = self.hub.tasks.create(dict(title="Other", project="demo"))
        altered = self.source.replace(self.tid, other["id"])
        for change in (dict(source=altered), dict(source=self.source + "x"), dict(participants=["@unknown"])):
            await self.invoke("start_discussion", dict(args, **change), error=True)
        self.turn(0)
        await self.invoke("start_discussion", args, error=True)
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        await self.invoke("start_discussion", dict(args, source=self.turn(0)), error=True)
        self.assertFalse(self.sent)
        self.assertFalse(self.launches)

    async def test_solo_discussion_waits_for_human_and_keeps_accepted_messages(self):
        await self.start(members=[self.ids[0]], rounds=2)
        await self.sent_turn(1, 0)
        self.answer(0, "Possible options")
        await self.poll(6)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.current()["state"], "paused")
        self.assertEqual(self.current()["phase"], "waiting")
        self.assertEqual(self.current()["next_speaker"], self.ids[0])
        for letter in "AB":
            await self.control("message", text=letter * 2000)
        with self.assertRaises(Refused):
            await self.control("message", text="C" * 2000)
        closing = await self.sent_turn(2, 0)
        for letter in "AB":
            self.assertIn(letter * 2000, closing)

    async def test_explicit_chat_invite_uses_selected_host_and_opens_with_context(self):
        from aihub.discussions import invitation
        from unittest.mock import AsyncMock
        for text in ("比如拉一个 Codex 进来讨论", "不要拉一个 Codex 进来讨论", "你能拉一个 Codex 进来讨论吗？",
                     "讨论这个问题", "拉一个 codex 进来讨论？"):
            self.assertIsNone(invitation(text))
        self.assertEqual(invitation("请邀请 Gemini 一起讨论：接口方案"), ("agy", "接口方案"))
        req = SimpleNamespace(match_info={"node":"mac", "session":self.rows[2]["session"]},
                              query={"task_id":self.tid, "participant":self.ids[2]},
                              content_type="application/json", json=AsyncMock(return_value={
                                  "text":"拉一个 codex 进来讨论", "upload_ids":[]}))
        result = json.loads((await self.hub.r_send(req)).body)
        self.assertTrue(result["ok"])
        self.assertFalse(self.launches)
        self.assertEqual(self.current()["host"], self.ids[2])
        self.assertEqual(self.current()["rounds"], 0)
        self.assertEqual(self.current()["phase"], "opening")
        self.assertEqual(self.current()["next_speaker"], self.ids[1])
        await self.sent_turn(1, 2)
        self.answer(2, "Compare two possible APIs")
        self.assertIn("Compare two possible APIs", await self.sent_turn(2, 1))
