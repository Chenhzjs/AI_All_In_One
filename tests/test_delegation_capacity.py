"""Exercise task dispatch at the Mac Hub limit with simulated terminals."""
import asyncio
import unittest
from unittest.mock import patch

from aihub.calls import Call, Calls, Refused
from aihub.local_mac import local_mcp

if __package__:
    from . import test_collaboration as fixtures
else:
    import test_collaboration as fixtures


class DelegationCapacity(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.CollaborationTest.setUp
    turn = fixtures.CollaborationTest.turn
    rpc = fixtures.CollaborationTest.rpc
    invoke = fixtures.CollaborationTest.invoke

    def test_local_limit_only_imports_capacity(self):
        self.assertEqual(Calls(self.hub, {"token": "test"}).max_concurrent, 4)
        settings = {"mcp": {"max_concurrent": 2, "allow": ["start"], "tokens": [{}]}}
        cfg = local_mcp("cli", settings)
        self.assertEqual(cfg, {**local_mcp("cli", {}), "max_concurrent": 2})
        for bad in (-1, True, "8", 8.5):
            with self.assertRaisesRegex(ValueError, "max_concurrent"):
                local_mcp("cli", {"mcp": {"max_concurrent": bad}})

    async def test_task_can_take_last_slot_while_direct_call_checks_target(self):
        calls = self.hub.calls
        calls.max_concurrent = 1
        request = dict(node="mac", session="other", text="Review")
        with self.assertRaisesRegex(Refused, "1 in flight, max_concurrent 1"):
            await calls.ask(request, None, check_ready=self.invoke)
        self.assertFalse(calls.active)
        self.assertEqual(len(self.sent), 1)
        with self.assertRaisesRegex(Refused, "not queued"):
            await calls.ask(dict(node="mac", preset="codex", text="Review"), None)

    async def test_internal_work_exempt_and_direct_call_can_take_last_slot_during_read(self):
        calls = self.hub.calls
        calls.max_concurrent = 1
        calls.active["internal"] = Call("internal", 1, None, ("mac", "runner"), [], "", internal=True)
        read = self.relay._read

        async def race(row, *args, **kwargs):
            result = await read(row, *args, **kwargs)
            if row["binding"] == self.rows[1]["binding"]:
                calls.active["other"] = Call("other", 1, None, ("mac", "worker"), [], "")
            return result

        with patch.object(self.relay, "_read", race):
            rejected = await self.invoke(error=True)
        self.assertIn("1 in flight, max_concurrent 1", rejected["content"][0]["text"])
        self.assertFalse(self.sent)
        self.assertFalse(self.relay.items)
        del calls.active["other"]
        self.assertEqual((await self.invoke())["status"], "waiting")
        with self.assertRaisesRegex(Refused, "outstanding exchange"):
            self.relay._check_assignment(self.rows[2], self.rows[1])
        with self.assertRaisesRegex(Refused, "incoming assignment"):
            self.relay._check_assignment(self.rows[1], self.rows[2])

    async def test_eight_assignments_duplicate_and_retry_after_capacity_returns(self):
        self.assertEqual(self.hub.calls.max_concurrent, 8)
        # One sender, nine distinct recipients. All are idle in the simulated CLI.
        for i in range(len(self.rows), 10):
            self.rows.append(dict(self.rows[1], id=f"{i:032x}", session=f"tmux:%{i}",
                                  label=f"worker-{i}", binding=f"codex:01234567-1234-1234-1234-{i:012d}"))
            self.state.append("idle")
            self.logs.append([])
        task = self.hub.tasks.update(self.tid, {}, task_chats=self.rows)
        sender, *others = await self.hub.task_chats.participants(self.tid)
        note = self.hub.task_chats.context_note(task, sender, others)
        self.logs[0].append(dict(role="user", text="Review each module.\n\n" + note))
        address = note.rsplit(" Return address ", 1)[1].removesuffix(".")
        requests = [dict(self.question, session=address + ":" + m["handle"]) for m in others]

        accepted = await asyncio.gather(*(self.invoke(args=a) for a in requests[:8]))
        self.assertEqual([x["status"] for x in accepted], ["waiting"] * 8)
        self.assertEqual(len({x["id"] for x in accepted}), 8)
        journal = self.relay.file.read_bytes()
        rejected = await self.invoke(args=requests[8], error=True)
        message = rejected["content"][0]["text"]
        self.assertIn("max_concurrent 8", message)
        self.assertIn("not queued", message)

        duplicate = await self.invoke(args=requests[0])
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["id"], accepted[0]["id"])
        self.assertCountEqual([i for i, _ in self.sent], range(1, 9))
        self.assertEqual(len(self.relay.items), 8)
        self.assertEqual(self.relay.file.read_bytes(), journal)

        self.relay.cancel(self.tid, accepted[0]["id"])
        retried = await self.invoke(args=requests[8])
        self.assertEqual(retried["status"], "waiting")
        self.assertCountEqual([i for i, _ in self.sent], range(1, 10))
        self.assertEqual(len(self.relay.items), 9)
