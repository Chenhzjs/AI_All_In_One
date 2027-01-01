"""Sleep verified local task terminals without deleting their native history."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time

from aiohttp.web import HTTPException

from .calls import Refused
from .collaboration import ACTIVE, _identity
from .task_chats import TaskChatConflict, _binding

LOG = logging.getLogger(__name__)
INTERVAL = 300
TOOL = {
    "name": "wake_agent",
    "description": "Resume a sleeping teammate in this task without sending a message. "
                   "Use task_brief for handles. A directed task ask_agent wakes the member automatically.",
    "inputSchema": {"type": "object", "required": ["member"], "additionalProperties": False,
                    "properties": {"source": {"type": "string", "description": "Your task Return address, or use id."},
                                   "id": {"type": "string", "description": "Shared task ID if no active task address."},
                                   "member": {"type": "string", "description": "Teammate @handle."}}},
}


class IdleSessions:
    def __init__(self, hub, data):
        self.hub = hub
        self.chats = hub.task_chats
        self.directory = data / "sleeping"

    def _receipt(self, task, row):
        # An unrelated closed CLI, a reused pane or an edited task file must not
        # grant permission to launch. Keep proof of sleep outside the workspace.
        scope = [task["id"], task.get("created"), task.get("project"), _identity(row)]
        key = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
        return self.directory / key

    def sleeping(self, task, row):
        return row["node"] == "mac" and not row.get("isolation_id") and self._receipt(task, row).is_file()

    def forget(self, task, row):
        self._receipt(task, row).unlink(missing_ok=True)

    def eligible(self, task, row):
        conn = self.hub.nodes.get("mac")
        return bool(row["node"] == "mac" and not row.get("isolation_id") and conn
                    and conn.info.get("sleep_conversation") is True and self.chats._history_capable(row)
                    and not self.hub.runner.phase_for(task) and not self.chats._busy(row))

    def _check(self, task, row):
        node, sid, binding = row["node"], row["session"], row["binding"]
        key = node, sid
        tid = task["id"]
        if (not self.eligible(task, row) or (node, binding) in self.hub.runner.chat_opens
                or any(key == call.caller or key in call.chain for call in self.hub.calls.active.values())
                or any(p["task"] == tid for p in self.hub.launch_prompts.pending.values())):
            raise TaskChatConflict("Wait until the task, terminal and agent calls are idle.")
        for t in self.hub.tasks.all():
            owner, pane, chat = self.hub.runner.assignment(t)
            if (owner == node and (chat == binding or pane == sid)
                    and (t["id"] != tid or chat != binding or pane != sid)):
                raise TaskChatConflict("Another assignment may depend on this terminal.")
            if t["id"] != tid and any(r["node"] == node and r["binding"] == binding for r in self.chats._stored(t)):
                raise TaskChatConflict("This chat is also linked to another task.")
        discussion = self.hub.discussions
        if discussion and (tid in discussion.starting or any(
                d["state"] in ("active", "starting", "paused")
                and any(m["binding"] == binding for m in d["members"]) for d in discussion.current.values())):
            raise TaskChatConflict("Finish the discussion before sleeping this member.")
        relay = self.hub.collaboration
        if relay:
            if any((item["status"] in ACTIVE or item["id"] in relay.checks)
                   and binding in (item["sender"]["binding"], item["recipient"]["binding"]) for item in relay.items):
                raise TaskChatConflict("Wait for the pending exchange to finish.")
            if relay.claims.in_use(task, row["id"]):
                raise TaskChatConflict("Release file reservations before sleeping this member.")

    async def sleep(self, tid, member, *, automatic=False, expected=None):
        task, row, conn = self.chats._stored_cli(tid, member)
        if expected is not None and _identity(row) != _identity(expected):
            return
        if self.sleeping(task, row):
            return
        self._check(task, row)
        key = row["node"], row["session"]
        self.directory.mkdir(exist_ok=True, mode=0o700)
        self.chats._sending[key] = tid
        try:
            result = await conn.call("sleep_conversation", session=row["session"], conversation=row["binding"],
                                     automatic=automatic, timeout=25)
            latest, current, online = self.chats._stored_cli(tid, member)
            if (not isinstance(result, dict) or result.get("ok") is not True or conn is not online
                    or self._receipt(latest, current) != self._receipt(task, row)):
                raise TaskChatConflict("Could not verify sleep. Check the member's session.")
            self._receipt(task, row).touch(mode=0o600)
            self.hub.changed()
        finally:
            self.chats._sending.pop(key, None)

    async def sweep(self):
        conn = self.hub.nodes.get("mac")
        if not conn or conn.ws.closed or not conn.info.get("sleep_conversation"):
            return
        snapshot = time.time_ns()
        panes = {s["id"]: s for s in await self.hub.list_sessions("mac") if s.get("state") == "idle"}
        for task in self.hub.tasks.all():
            for row in self.chats._stored(task):
                pane = panes.get(row["session"])
                if not pane or pane.get("attached") or _binding(pane) != row["binding"]:
                    continue
                try:
                    # The same chat can be resumed outside AIHub after tmux restarts.
                    if self.sleeping(task, row):
                        # A concurrent manual sleep may have made this snapshot stale.
                        if not self.chats._busy(row) and self._receipt(task, row).stat().st_mtime_ns < snapshot:
                            self.forget(task, row)
                        continue
                    # The node checks log age and input activity under its conversation lock.
                    await self.sleep(task["id"], row["id"], automatic=True, expected=row)
                except (HTTPException, TaskChatConflict, OSError, RuntimeError, ValueError, KeyError):
                    continue  # Recent activity, drafts and reservations are expected.

    async def run(self, app):
        async def worker():
            while True:
                await asyncio.sleep(INTERVAL)
                try:
                    await self.sweep()
                except Exception:
                    LOG.exception("Idle session check failed")
        job = asyncio.create_task(worker())
        try:
            yield
        finally:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)

    async def wake(self, task, row, ctx):
        policy = ctx["policy"]
        if (ctx.get("node") or not policy.node_ok("mac") or not policy.tool_ok("wake_agent")
                or not self.sleeping(task, row)):
            raise Refused("Waking this task member requires a verified sleeping chat and start permission.")
        latest = self.chats._require_sharing(task["id"])
        self.hub.collaboration._check_owner(latest, row)
        if not self.sleeping(latest, row):
            raise Refused("The sleeping task changed.")
        await self.chats.resume(task["id"], row["id"])
