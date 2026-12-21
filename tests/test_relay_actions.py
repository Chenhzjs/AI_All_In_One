"""Task reply actions over the real MacHub router, with synthetic terminals and no sockets."""
import asyncio
import json
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from aihub.collaboration import Collaboration
from aihub.local_mac import PORT

if __package__:
    from . import test_collaboration as fixtures
else:
    import test_collaboration as fixtures


class RelayActions(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.CollaborationTest.setUp
    turn = fixtures.CollaborationTest.turn
    rpc = fixtures.CollaborationTest.rpc
    invoke = fixtures.CollaborationTest.invoke
    ask = fixtures.CollaborationTest.ask

    async def asyncSetUp(self):
        self.base = f"/api/tasks/{self.tid}/exchanges"
        item = await self.ask()
        self.path = self.base + "/" + item["id"]
        self.logs[1] += [dict(role="assistant", phase="commentary", text="private progress"),
                         dict(role="assistant", phase="final_answer", text="schema v2 confirmed")]
        # Simulate an issue from the previous release with just routing metadata.
        old = {k: item[k] for k in ("id", "task", "born", "project", "sender", "recipient", "from", "to",
                                    "created", "source", "isolated", "updated")}
        old.update(status="blocked", detail="The sender left the original task context. Read the answer in the task.")
        self.relay.file.write_text(json.dumps([old]))
        self.hub.collaboration = self.relay = Collaboration(self.hub, self.data)
        self.x, = self.relay.items
        self.app = self.hub.app()
        self.app.freeze()

    async def request(self, path, body=None, key="web"):
        req = make_mocked_request("GET" if body is None else "POST", path, app=self.app, headers={
            "Host": f"127.0.0.1:{PORT}", "Content-Type": "application/json", "Authorization": "Bearer " + key,
        }).clone(remote="127.0.0.1")
        req._read_bytes = json.dumps(body).encode()
        try:
            return await self.app._handle(req)
        except web.HTTPException as exc:
            return exc

    async def http(self, path, body=None, *, key="web", denied=False):
        res = await self.request(path, body, key)
        if denied:
            self.assertIn(res.status, (400, 401, 403, 404, 409), res.body)
            self.assertNotIn(b"schema v2 confirmed", res.body)
            self.assertNotIn(b"secret-123", res.body)
            return
        self.assertEqual(res.status, 200, res.body)
        if body is None:
            self.assertIn("no-store", res.headers.get("Cache-Control", ""))
        return json.loads(res.body)

    async def test_legacy_issue_preview_only_reads_the_matching_turn_and_retry_is_once(self):
        self.logs[1] += [dict(role="user", text="another request"),
                         dict(role="assistant", phase="final_answer", text="unrelated answer")]
        chats = await self.http(f"/api/tasks/{self.tid}/chats")
        row, = chats["collaboration"]["exchanges"]
        self.assertEqual((row["direction"], row["dismissed"]), ("reply", False))
        for field in ("token", "question", "reply", "source"):
            self.assertNotIn(field, row)
        view = await self.http(self.path)
        self.assertEqual(view["question"], self.question["text"])
        self.assertEqual(view["reply"], "schema v2 confirmed")
        self.assertTrue(view["can_retry"], view["reason"])
        self.assertTrue(view["token"])
        self.assertNotIn("Return address", str(view))
        self.assertEqual(len(self.sent), 1)
        retry = dict(token=view["token"])
        res = await self.http(self.path + "/retry", retry)
        self.assertTrue(res["ok"])
        self.assertIn(res["status"], ("queued", "delivered"))
        await self.http(self.path + "/retry", retry, denied=True)
        for _ in range(3):
            await self.relay.advance(self.x)
        self.assertEqual(self.x["status"], "delivered")
        self.assertEqual([i for i, _ in self.sent], [1, 0])
        self.assertIn("schema v2 confirmed", self.sent[-1][1])
        for text in ("unrelated answer", "private progress", "secret-123", "schema v2 confirmed"):
            self.assertNotIn(text, self.relay.file.read_text())
        for text in ("unrelated answer", "private progress"):
            self.assertNotIn(text, self.sent[-1][1])

    async def test_web_auth_task_and_sharing_apply_to_all_actions(self):
        other = self.hub.tasks.create(dict(title="Elsewhere", project="demo"))["id"]
        token = (await self.http(self.path))["token"]
        for suffix, body in [(self.x["id"], None), (self.x["id"] + "/retry", dict(token=token)),
                             ("dismiss", dict(ids=[self.x["id"]]))]:
            await self.http(self.base + "/" + suffix, body, key="cli", denied=True)
            await self.http(f"/api/tasks/{other}/exchanges/{suffix}", body, denied=True)
        self.hub.tasks.update(self.tid, {"context_sharing": "off"})
        await self.http(self.path, denied=True)
        await self.http(self.path + "/retry", dict(token=token), denied=True)
        await self.http(self.base + "/dismiss", dict(ids=[self.x["id"]]), denied=True)
        self.assertFalse(self.x.get("dismissed"))
        self.assertEqual(len(self.sent), 1)

    async def test_retry_rechecks_the_preview_and_both_members(self):
        route = self.path + "/retry"
        token = (await self.http(self.path))["token"]
        await self.http(route, {}, denied=True)
        await self.http(route, dict(token="forged"), denied=True)
        self.logs[1][-1]["text"] = "different answer"
        await self.http(route, dict(token=token), denied=True)
        self.logs[1][-1]["text"] = "schema v2 confirmed"
        fresh = (await self.http(self.path))["token"]
        self.hub.tasks.update(self.tid, {}, task_chats=self.rows[1:])
        await self.http(route, dict(token=fresh), denied=True)
        self.assertEqual(len(self.sent), 1)

    async def test_confirmed_gemini_question_can_return_only_its_answer(self):
        # Old builds sometimes stopped after paste. A later manual Enter can leave
        # the actual answer on the original conversation with no attempt to return it.
        self.result = {"ok": False, "delivery": "unknown"}
        self.question["session"] = self.source + ":@agy"
        item = await self.invoke()
        path = self.base + "/" + item["id"]
        self.assertEqual(item["status"], "uncertain")
        self.assertFalse((await self.http(path))["can_retry"])
        self.logs[2].append(dict(role="user", text=self.sent[-1][1]))
        self.assertFalse((await self.http(path))["can_retry"])
        self.logs[2].append(dict(role="assistant", text="original agy answer"))
        self.turn(2)
        self.logs[2].append(dict(role="assistant", text="unrelated newer response"))
        view = await self.http(path)
        self.assertTrue(view["return_only"])
        self.assertEqual(view["reply"], "original agy answer")
        self.assertTrue(view["can_retry"])
        retry = dict(token=view["token"])
        self.assertTrue((await self.http(path + "/retry", retry))["ok"])
        await self.http(path + "/retry", retry, denied=True)
        # Even if the return itself becomes uncertain, it must never be retried.
        for _ in range(3):
            await self.relay.advance(self.relay.items[0])
        self.assertEqual([i for i, _ in self.sent], [1, 2, 0])
        self.assertIn("original agy answer", self.sent[-1][1])
        self.assertNotIn("unrelated newer response", self.sent[-1][1])
        self.assertEqual(self.relay.items[0]["status"], "uncertain")
        self.assertFalse((await self.http(path))["can_retry"])
        await self.http(path + "/retry", retry, denied=True)

    async def test_uncertain_delivery_cannot_be_replayed_even_with_an_old_token(self):
        token = (await self.http(self.path))["token"]
        self.relay._set(self.x, "uncertain", "Interrupted while sending.")
        preview = await self.http(self.path)
        self.assertFalse(preview["can_retry"])
        self.assertTrue(preview["reason"])
        await self.http(self.path + "/retry", dict(token=token), denied=True)
        self.assertEqual(len(self.sent), 1)

    async def test_two_tabs_retrying_the_same_answer_only_send_once(self):
        token = (await self.http(self.path))["token"]

        async def slow_rpc(method, **kw):
            await asyncio.sleep(0)  # Interleave both requests at each synthetic node call.
            return await self.rpc(method, **kw)

        with patch.object(self.hub.nodes["mac"], "call", slow_rpc):
            attempts = await asyncio.gather(*(self.request(self.path + "/retry", dict(token=token)) for _ in range(2)))
        self.assertEqual(sum(r.status == 200 for r in attempts), 1)
        for _ in range(3):
            await self.relay.advance(self.x)
        self.assertEqual([i for i, _ in self.sent], [1, 0])

    async def test_restart_invalidates_preview_but_not_an_already_queued_review(self):
        retry = self.path + "/retry"
        old = (await self.http(self.path))["token"]
        self.hub.collaboration = Collaboration(self.hub, self.data)
        await self.http(retry, dict(token=old), denied=True)
        fresh = (await self.http(self.path))["token"]
        self.state[0] = "busy"
        self.assertEqual((await self.http(retry, dict(token=fresh)))["status"], "queued")
        restarted = Collaboration(self.hub, self.data)
        item, = restarted.items
        self.state[0] = "idle"
        self.logs[1][-1]["text"] = "changed after approval"
        for _ in range(3):
            await restarted.advance(item)
        self.assertEqual(item["status"], "blocked")
        self.assertEqual(len(self.sent), 1)

    async def test_new_preview_required_if_a_retry_immediately_fails(self):
        token = (await self.http(self.path))["token"]
        route = self.path + "/retry"
        self.result = {"ok": False, "delivery": "not_attempted"}
        await self.http(route, dict(token=token))
        for _ in range(3):
            await self.relay.advance(self.x)
        self.assertEqual(self.x["status"], "blocked")
        await self.http(route, dict(token=token), denied=True)
        view = await self.http(self.path)
        self.assertTrue(view["can_retry"])
        self.assertNotEqual(view["token"], token)
        self.assertEqual(len(self.sent), 2)

    async def test_dismiss_one_then_batch_preserves_history_after_restart(self):
        for i, status in enumerate(("expired", "uncertain", "waiting"), start=1):
            item = dict(self.x, id=f"q{i:012x}")
            self.relay.items.append(item)
            self.relay._set(item, status)
        route = self.base + "/dismiss"
        ids = [x["id"] for x in self.relay.items]
        await self.http(route, dict(ids=ids), denied=True)  # One item still waiting, no partial dismissal.
        self.assertFalse(any(x.get("dismissed") for x in self.relay.items))
        await self.http(route, dict(ids=ids[:1]))
        visible = self.relay.view(self.task)["exchanges"]
        self.assertEqual([x["id"] for x in visible if x["dismissed"]], ids[:1])
        await self.http(route, dict(ids=ids[1:3]))
        restarted = Collaboration(self.hub, self.data)
        rows = restarted.view(self.task)["exchanges"]
        self.assertEqual({x["id"] for x in rows if x["dismissed"]}, set(ids[:3]))
        self.assertEqual({x["id"]: x["status"] for x in rows},
                         dict(zip(ids, ("blocked", "expired", "uncertain", "waiting"))))
        self.assertEqual(len(self.sent), 1)
