"""Agent-to-agent calls through the hub: permissions and `ask_agent`.

Policy (hub.toml):

    [mcp]                         # applies to the main token
    allow = ["read", "send", "start", "tasks", "handoff"]
    nodes = ["*"]                 # machines MCP clients may reach
    max_depth = 3                 # A asks B asks C: depth 3
    max_concurrent = 4            # calls in flight at once
    timeout = 900                 # seconds an ask_agent call may wait

    [[mcp.tokens]]                # optional extra tokens with narrower rights
    name = "read-only"
    token = "…"
    allow = ["read", "tasks"]
    nodes = ["vps"]

Loop protection for ask_agent (does not rely on agents behaving well):
  * every call gets an id that is written into the message the target receives;
    nested calls pass it back as `call_id` (or the hub recognises the caller from
    the X-AIHub-Caller header), which gives the call depth and the chain of agents;
  * a call is refused if it would exceed max_depth, if the target is already in
    the chain, if the target is already handling a call, or if the target is
    busy (an agent waiting on its own ask_agent call shows as busy);
  * at most max_concurrent calls run at once, and each has a timeout.
"""
from __future__ import annotations

import asyncio
import fnmatch
import itertools
import json
import re
import secrets
import time
from dataclasses import dataclass, field

from aiohttp.web import HTTPBadGateway, HTTPConflict

PERMS = {"read", "send", "start", "tasks", "handoff"}
TOOL_PERMS = {
    "list_nodes": {"read"}, "list_sessions": {"read"}, "read_session": {"read"},
    "search_task_replies": {"read"}, "task_brief": {"read"}, "read_member": {"read"},
    "list_projects": {"read"}, "list_tasks": {"read"}, "get_task": {"read"},
    "send_to_session": {"send"}, "start_agent": {"start"},
    "create_task": {"tasks"}, "update_task": {"tasks"}, "assign_task": {"tasks", "send"},
    "verify_task": {"tasks", "start"},
    "handoff": {"handoff"}, "ask_agent": {"send"},
}


class Refused(Exception):
    pass


def _submit_not_attempted(error: Exception) -> bool:
    if isinstance(error, Refused):
        return True
    if not isinstance(error, (HTTPBadGateway, HTTPConflict)) or error.content_type != "application/json":
        return False
    try:
        payload = json.loads(error.text or "")
    except ValueError:
        return False
    return isinstance(payload, dict) and payload.get("delivery") == "not_attempted"


@dataclass
class Policy:
    name: str
    allow: set
    nodes: list

    @classmethod
    def from_cfg(cls, name: str, c: dict, default: "Policy | None" = None) -> "Policy":
        allow = set(c.get("allow", default.allow if default else PERMS))
        bad = allow - PERMS
        if bad:
            raise SystemExit(f"unknown MCP permission(s) {sorted(bad)}; use {sorted(PERMS)}")
        return cls(name, allow, list(c.get("nodes", default.nodes if default else ["*"])))

    def node_ok(self, node: str) -> bool:
        return any(fnmatch.fnmatch(node, pat) for pat in self.nodes)

    def tool_ok(self, tool: str, args: dict | None = None) -> bool:
        need = set(TOOL_PERMS.get(tool, {"read"}))
        if tool == "ask_agent":
            if args is None:
                return bool(self.allow & {"send", "start"})
            if not args.get("session"):
                need = {"start"}
        if tool == "assign_task" and args and not args.get("session"):
            need = {"tasks", "start"}
        return need <= self.allow

    def check(self, tool: str, args: dict) -> None:
        if not self.tool_ok(tool, args):
            raise Refused(f"token '{self.name}' may not use {tool} (allowed: {', '.join(sorted(self.allow))})")
        for key in ("node", "dst_node", "src_node"):
            if args.get(key) and not self.node_ok(args[key]):
                raise Refused(f"token '{self.name}' may not reach machine {args[key]!r}")


@dataclass
class Call:
    id: str
    depth: int
    caller: tuple | None
    target: tuple
    chain: list
    text: str
    internal: bool = False
    started: float = field(default_factory=time.time)
    status: str = "running"
    ended: float = 0
    reply: str = ""
    resume_id: str | None = None

    def view(self) -> dict:
        return {"id": self.id, "depth": self.depth, "caller": "/".join(self.caller) if self.caller else None,
                "target": "/".join(self.target), "chain": ["/".join(x) for x in self.chain],
                "text": self.text[:200], "internal": self.internal, "started": self.started, "ended": self.ended or None,
                "status": self.status, "reply": self.reply[:400]}


class Calls:
    def __init__(self, hub, cfg: dict):
        self.hub = hub
        m = cfg.get("mcp") or {}
        self.max_depth = int(m.get("max_depth", 3))
        self.max_concurrent = int(m.get("max_concurrent", 4))
        self.timeout = int(m.get("timeout", 900))
        self.default = Policy.from_cfg("main", m)
        self.policies = {cfg["token"]: self.default}
        for t in m.get("tokens", []):
            self.policies[t["token"]] = Policy.from_cfg(t.get("name", "token"), t, None)
        self.active: dict[str, Call] = {}
        self.recent: list[Call] = []
        self.ids = itertools.count(1)

    def call_header(self, cid: str, who: str = "an agent", depth: int = 1) -> str:
        return (f"[AIHub call {cid} from {who}, depth {depth}/{self.max_depth}] Another agent is asking you the "
                f"following. Answer in your final message; it is returned to the caller. If you use ask_agent "
                f"yourself, pass call_id=\"{cid}\".\n\n")

    def _check_fresh_target(self, node: str, session: str) -> None:
        if any(c.target == (node, session) for c in self.active.values()):
            raise Refused("that agent is already handling another call")
        paused_target = getattr(getattr(self.hub, "runner", None), "paused_target", None)
        if paused_target and paused_target(node, session):
            raise Refused("that session is reserved for a paused task. Continue that task from its card")

    def _check_saved_target(self, cid: str, target: tuple[str, str]) -> Call | None:
        if cid in self.active or any(c.target == target for c in self.active.values()):
            raise Refused("that agent is already handling another call")
        previous = next((c for c in self.recent if c.id == cid), None)
        if previous and (not previous.internal or previous.target != target):
            raise Refused("the task call belongs to a different session")
        return previous

    # ---- caller identity ---------------------------------------------------
    async def resolve_caller(self, header: str) -> tuple | None:
        """X-AIHub-Caller is 'node/tmux-session-name' (set by the node for agents it starts) or 'node/session-id'."""
        if not header or "/" not in header:
            return None
        node, _, ref = header.partition("/")
        for s in await self.hub.list_sessions(node) if node in self.hub.nodes else []:
            if s.get("id") == ref or str(s.get("name", "")).split(":")[0] == ref:
                return (node, s["id"])
        return None

    # ---- ask_agent ------------------------------------------------------------
    async def ask(self, a: dict, caller: tuple | None, max_timeout: int | None = None, on_start=None,
                  *, on_dispatch=None, check_ready=None) -> dict:
        """Send `a["text"]` to a session (or start `a["preset"]`) and wait for the reply.

        max_timeout set = internal call by the hub (task runs, verification): longer timeout, not counted against
        max_concurrent. check_ready() replaces the idle check (task chats bound to a conversation);
        on_dispatch(call_id) runs just before sending, on_start(session_id) once the target session exists.
        """
        node, session, preset = a["node"], a.get("session", ""), a.get("preset", "")
        if not session and not preset:
            raise Refused("give either session (an existing agent) or preset (start a new one)")
        cap = max_timeout or self.timeout
        timeout = min(int(a.get("timeout") or cap), cap)
        parent = self.active.get(a.get("call_id") or "")
        if parent is None and caller:
            parent = next((c for c in self.active.values() if c.target == caller), None)
        depth = parent.depth + 1 if parent else 1
        chain = list(parent.chain) if parent else ([caller] if caller else [])
        if depth > self.max_depth:
            raise Refused(f"call depth {depth} exceeds max_depth {self.max_depth}; do the work yourself or answer your caller")
        if not max_timeout and sum(not c.internal for c in self.active.values()) >= self.max_concurrent:
            raise Refused(f"{len(self.active)} agent calls are already running (max_concurrent {self.max_concurrent})")
        if session:
            target = (node, session)
            if target in chain or target == caller:
                raise Refused("that agent is already part of this call chain; calling it would create a loop")
            self._check_fresh_target(node, session)
            if check_ready:
                await check_ready()
            else:
                st = (await self.hub.read(node, session)).get("state")
                if st in ("busy", "attention"):
                    raise Refused(f"that agent is {'working' if st == 'busy' else 'waiting for user input'}; "
                                  "try another agent, start a new one with preset, or retry later")
            self._check_fresh_target(node, session)  # the awaits above may have let another call in
        cid = self._new_id()
        who = "/".join(caller) if caller else (f"a call chain ({parent.id})" if parent else "an agent")
        call = Call(cid, depth, caller, (node, session or "?"), chain + [(node, session or "?")], a["text"],
                    internal=bool(max_timeout))
        self.active[cid] = call
        try:
            if on_dispatch:
                await on_dispatch(cid)
            text = self.call_header(cid, who, depth) + a["text"]
            if session:
                await self.hub.send(node, session, text)
            else:
                session = (await self.hub.launch(node, preset, a.get("cwd", ""), text))["id"]
                call.target = call.chain[-1] = (node, session)
            if on_start:
                await on_start(session)
            res = await self.wait(node, session, self._marker(cid), timeout)
            call.status, call.reply = res["status"], res.get("reply", "")
            return {"call_id": cid, "node": node, "session": session, **res}
        except Exception:
            call.status = "error"
            raise
        finally:
            self._finish(call)

    def _new_id(self) -> str:
        cid = f"c{next(self.ids)}-{secrets.token_hex(2)}"
        while cid in self.active or any(c.id == cid for c in self.recent):
            cid = f"c{next(self.ids)}-{secrets.token_hex(2)}"
        return cid

    @staticmethod
    def _marker(cid: str, resume_id: str = "") -> str:
        """Text that identifies our message in the target's log (continuations add their own line)."""
        return f"[AIHub continuation {resume_id}]" if resume_id else f"[AIHub call {cid} "

    def _finish(self, call: Call) -> None:
        call.ended = time.time()
        if call.status == "running":
            call.status = "unknown"
        self.active.pop(call.id, None)
        self.recent = ([call] + [older for older in self.recent if older.id != call.id])[:50]

    # ---- reading the reply ---------------------------------------------------
    @staticmethod
    def _reply_after(snapshot: dict, marker: str) -> dict:
        """What the target answered after the last user message containing `marker`.

        status: done (idle with a reply, or a desktop final answer), needs_input (a prompt on screen),
        pending (still working), or missing (marker not in the log). Without a structured log the screen is the reply.
        """
        state = snapshot.get("state") or "idle"
        msgs = snapshot.get("messages")
        if msgs is None:  # no structured log (yet): judge by the screen
            screen = (snapshot.get("screen") or "")[-6000:]
            if state == "attention":  # e.g. Claude Code's "trust this folder?" before its log exists
                return {"status": "needs_input", "waiting_on_prompt": True, "reply": "", "screen": screen[-2000:],
                        "note": "the agent is waiting for its user on screen", "screenonly": True}
            return {"status": "done" if state == "idle" else "pending", "reply": screen,
                    "note": "screen text; no transcript", "screenonly": True}
        idx = max((i for i, m in enumerate(msgs)
                   if m["role"] == "user" and marker in _unescape(m.get("text") or "")), default=None)
        if idx is None:
            return {"status": "missing", "reply": ""}
        after = msgs[idx + 1:]
        replies = [m for m in after if m["role"] == "assistant"]
        result = {"reply": "\n\n".join(m["text"] for m in replies),
                  "tool_calls": sum(m["role"] == "tool" for m in after)}
        final = any(m.get("phase") == "final_answer" for m in replies)
        if state == "attention" and not final:
            return {**result, "status": "needs_input", "waiting_on_prompt": True,
                    "screen": (snapshot.get("screen") or "")[-2000:],
                    "note": "the agent is waiting for its user (e.g. a permission prompt); the user has been "
                            "notified in AIHub. Check back later with read_session."}
        if replies and (final or state == "idle"):
            return {**result, "status": "done"}
        return {**result, "status": "pending"}

    async def wait(self, node: str, session: str, marker: str, timeout: int) -> dict:
        """Poll until the reply after `marker` is settled (same result twice in a row), or time out."""
        deadline = time.monotonic() + timeout
        previous, seen_busy, result = None, False, {"status": "pending", "reply": ""}
        while time.monotonic() < deadline:
            await asyncio.sleep(2)
            snapshot = await self.hub.read(node, session, limit=3000)  # big enough to still contain the marker
            seen_busy |= snapshot.get("state") == "busy"
            result = self._reply_after(snapshot, marker)
            if result.pop("screenonly", False) and not seen_busy and result["status"] == "done":
                continue  # screen-only agents: wait until they were seen working
            if result["status"] in ("done", "needs_input") and result == previous:
                return result
            previous = result
        return {**result, "status": "timeout",
                "note": f"no final answer within {timeout}s; the agent may still be working. Use read_session later."}

    async def peek(self, node: str, session: str, cid: str, resume_id: str = "") -> dict:
        """One look at a task call's reply, without sending anything (the "check again" buttons)."""
        base = {"call_id": cid, "node": node, "session": session}
        try:
            snapshot = await self.hub.read(node, session, limit=3000, screen=False)
        except Exception:
            return {**base, "status": "unknown", "reply": "", "note": "The saved session could not be read."}
        result = self._reply_after(snapshot, self._marker(cid, resume_id))
        result.pop("screenonly", None)
        if result["status"] == "missing":
            return {**base, **result, "status": "unknown", "note": "The original message is missing from the session."}
        return {**base, **result}

    async def continue_task(self, node: str, session: str, cid: str, text: str, timeout: int, *,
                            resume_id: str) -> dict:
        """Send a follow-up into a paused task's session (after the user did a manual step) and wait for the reply.

        The continuation carries its own marker line, so retrying after a lost connection does not send it twice.
        """
        target = (node, session)
        self._check_saved_target(cid, target)
        marker = self._marker(cid, resume_id)
        call = Call(cid, 1, None, target, [target], text, internal=True, resume_id=resume_id)
        self.active[cid] = call
        try:
            snapshot = await self.hub.read(node, session, limit=3000, screen=False)
            if self._reply_after(snapshot, marker)["status"] == "missing":
                if snapshot.get("state") != "idle":
                    raise Refused("the saved session is not idle")
                await self.hub.send(node, session, self.call_header(cid) + marker + "\n\n" + text)
            result = await self.wait(node, session, marker, timeout)
            call.status, call.reply = result["status"], result.get("reply", "")
            return {"call_id": cid, "node": node, "session": session, **result}
        finally:
            self._finish(call)

    async def monitor_task(self, node: str, session: str, cid: str, timeout: int) -> dict:
        """Keep waiting for a task's reply after the user answered the agent's prompt in its own UI."""
        target = (node, session)
        self._check_saved_target(cid, target)
        call = Call(cid, 1, None, target, [target], "", internal=True)
        self.active[cid] = call
        try:
            result = await self.wait(node, session, self._marker(cid), timeout)
            call.status, call.reply = result["status"], result.get("reply", "")
            return {"call_id": cid, "node": node, "session": session, **result}
        finally:
            self._finish(call)


def _unescape(text: str) -> str:
    # Some TUIs log our "[AIHub call …]" header with markdown escapes (\[, \_).
    return re.sub(r"\\([\[\]_-])", r"\1", text)
