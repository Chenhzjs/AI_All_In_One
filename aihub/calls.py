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

from . import task_rules

PERMS = {"read", "send", "start", "tasks", "handoff"}
TOOL_PERMS = {
    "wake_agent": {"read", "tasks", "send", "start"},
    "start_discussion": {"read", "tasks", "send"},
    "read_discussion": {"read", "tasks"},
    "search_memory": {"read", "tasks"}, "get_memory": {"read", "tasks"}, "propose_memory": {"read", "tasks"},
    "write_memory": {"read", "tasks"},
    "track_artifact": {"read", "tasks"}, "list_tracked_artifacts": {"read", "tasks"},
    "list_nodes": {"read"}, "list_sessions": {"read"}, "read_session": {"read"},
    "search_task_replies": {"read"}, "task_brief": {"read"}, "read_member": {"read"},
    "list_linked_chats": {"read"}, "read_linked_chat": {"read"}, "search_codex_history": {"read"},
    "list_projects": {"read"}, "list_tasks": {"read"}, "get_task": {"read"},
    "send_to_session": {"send"}, "start_agent": {"start"}, "check_delivery": {"read", "send"},
    "create_task": {"tasks"}, "update_task": {"tasks"}, "assign_task": {"tasks", "send"},
    "verify_task": {"tasks", "start"},
    "handoff": {"handoff"}, "ask_agent": {"send"}, "task_files": {"read", "tasks", "send"},
}


class Refused(Exception):
    pass


def check_isolated_text(text, args=None):
    """Agent relays may carry a short question or summary, never an attachment or task prompt."""
    from .isolation import check_message

    if (not isinstance(text, str) or not text.strip() or len(text) > 2000
            or any((args or {}).get(k) for k in ("files", "attachments", "images", "context", "cwd", "handoff"))
            or re.search(r"(?im)\[AIHub\b|Return address task:|file://|https?://|/(?:Users|private|Volumes|home)/"
                         r"|(?:^|[\s('\"=:：])(?:/|~/|\.\./|[a-z]:\\)\S", text)):
        raise Refused("Send only a short plain-text question or summary. Use file review for code and files.")
    try:
        check_message(text)
    except ValueError as exc:
        raise Refused(str(exc)) from exc


def _isolated_reply(snapshot, marker):
    """Never substitute a screen, an intermediate response, or a newer user's turn."""
    blank = {"status": "pending", "reply": ""}
    if snapshot.get("state") == "attention":
        return {**blank, "status": "needs_input", "waiting_on_prompt": True}
    messages = snapshot.get("messages") or []
    if snapshot.get("state") != "idle" or not messages:
        return blank
    prompt = next((m for m in reversed(messages) if m.get("role") == "user"), {})
    if not _unescape(prompt.get("text") or "").strip().startswith(marker):
        return blank
    last = messages[-1]
    if last.get("role") != "assistant" or last.get("phase") == "commentary":
        return blank
    try:
        check_isolated_text(last.get("text"), last)
    except Refused:
        return {**blank, "status": "unconfirmed", "note": "Reply withheld. Review the isolated files in AIHub."}
    return {"status": "done", "reply": last["text"]}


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
        if tool in ("ask_agent", "start_agent") and args and (
                "source" in args or (args.get("preset") and str(args.get("session", "")).startswith("task:"))):
            need = {"read", "tasks", "send", "start"}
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
    task_id: str = ""  # assigned only after the initial Run message has been sent
    guidance: str = ""  # latest marker expected in this execution's native transcript
    guiding: bool = False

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
        if getattr(self.hub, "compact_task_notes", False) is True:
            return (f"[AIHub call {cid} from {who}, depth {depth}/{self.max_depth}] "
                    f'{task_rules.CALL_NOTE}再调 ask_agent 传 call_id="{cid}"。\n\n')
        return (f"[AIHub call {cid} from {who}, depth {depth}/{self.max_depth}] Another agent is asking you the "
                f"following. Answer in your final message; it is returned to the caller. If you use ask_agent "
                f"yourself, pass call_id=\"{cid}\".\n\n")

    def check_capacity(self, *, extra: int = 0) -> None:
        """Direct calls and tracked task questions share the same Hub limit."""
        used = extra + sum(not call.internal for call in self.active.values())
        relay = getattr(self.hub, "collaboration", None)
        if relay is not None:
            used += relay.active_count()
        if used >= self.max_concurrent:
            raise Refused(f"AIHub concurrency limit reached ({used} in flight, max_concurrent {self.max_concurrent}). "
                          "Request not sent and not queued. Retry after an outstanding call finishes.")

    def _check_fresh_target(self, node: str, session: str) -> None:
        if any(c.target == (node, session) for c in self.active.values()):
            raise Refused("that agent is already handling another call")
        paused_target = getattr(getattr(self.hub, "runner", None), "paused_target", None)
        if paused_target and paused_target(node, session):
            raise Refused("that session is reserved for a paused task. Continue that task from its card")

    def _isolated(self, node, session):
        isolation = getattr(self.hub, "isolation", None)
        return isolation is not None and isolation.identify(node, session) is not None

    def _check_saved_target(self, cid: str, target: tuple[str, str]) -> Call | None:
        if self._isolated(*target):
            raise Refused("Task runs cannot use an isolated session.")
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
    @staticmethod
    def message_text(text: str) -> str:
        """A message must never turn into a bare Enter or contain terminal control sequences."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Provide a nonempty message.")
        text = text.replace("\r\n", "\n")
        if re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", text):
            raise ValueError("Remove control characters from the message.")
        return text

    @staticmethod
    def submission(result, *, internal=False) -> dict:
        """Keep the receipt, never the input, files, screen or an arbitrary node error."""
        if not isinstance(result, dict):  # Older nodes acknowledge without a receipt.
            return {}
        receipt = {}
        ident = result.get("delivery_id")
        if isinstance(ident, str) and re.fullmatch(r"[0-9a-f]{32}", ident):
            receipt["delivery_id"] = ident
        if result.get("ok") is not False:
            return receipt
        refused = result.get("delivery") == "not_attempted"
        if refused:
            note = "The message was not sent. Check the terminal before retrying."
            if internal:
                # Only a definite refusal lets a paused task return to waiting_user.
                raise Refused(note)
        elif receipt:
            note = "Submission unconfirmed. Use check_delivery with this delivery_id. Do not resend the message."
        else:
            note = "Submission unconfirmed. Check the original terminal. Do not resend the message."
        return {**receipt, "ok": False, "delivery": "not_attempted" if refused else "unknown",
                "status": "not_attempted" if refused else "unconfirmed", "note": note}

    async def ask(self, a: dict, caller: tuple | None, max_timeout: int | None = None, on_start=None,
                  *, on_dispatch=None, check_ready=None, task_id="", launch_child=None) -> dict:
        """Send `a["text"]` to a session (or start `a["preset"]`) and wait for the reply.

        max_timeout set = internal call by the hub (task runs, verification): longer timeout, not counted against
        max_concurrent. check_ready() replaces the idle check (task chats bound to a conversation);
        on_dispatch(call_id) runs just before sending, on_start(session_id) once the target session exists.
        """
        node, session, preset = a["node"], a.get("session", ""), a.get("preset", "")
        if not session and not preset:
            raise Refused("give either session (an existing agent) or preset (start a new one)")
        if caller and self._isolated(*caller):
            raise Refused("Isolated sessions cannot delegate calls.")
        isolated = bool(session and self._isolated(node, session))
        if isolated:
            if max_timeout is not None or task_id or check_ready or on_dispatch:
                raise Refused("Use a short question instead of assigning a task run to an isolated session.")
            check_isolated_text(a["text"], a)
        cap = max_timeout or self.timeout
        timeout = min(int(a.get("timeout") or cap), cap)
        parent = self.active.get(a.get("call_id") or "")
        if launch_child and a.get("call_id") and (not parent or parent.target != caller):
            raise Refused("The parent call does not match this task member.")
        if parent is None and caller:
            parent = next((c for c in self.active.values() if c.target == caller), None)
        depth = parent.depth + 1 if parent else 1
        chain = list(parent.chain) if parent else ([caller] if caller else [])
        if depth > self.max_depth:
            raise Refused(f"call depth {depth} exceeds max_depth {self.max_depth}; do the work yourself or answer your caller")
        if not max_timeout:
            self.check_capacity()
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
            if not max_timeout:
                self.check_capacity()
        cid = self._new_id()
        who = "/".join(caller) if caller else (f"a call chain ({parent.id})" if parent else "an agent")
        call = Call(cid, depth, caller, (node, session or "?"), chain + [(node, session or "?")], a["text"],
                    internal=bool(max_timeout))
        self.active[cid] = call
        try:
            if on_dispatch:
                await on_dispatch(cid)
            if session and self._isolated(node, session) != isolated:
                raise Refused("The target's isolation changed. Check the session before sending.")
            header = (f"[AIHub call {cid} isolated] Answer with a brief plain-text summary. "
                      "Submit files through review.\n\n" if isolated else self.call_header(cid, who, depth))
            text = header + a["text"]
            receipt = {}
            if launch_child:
                # Reserve the slot and check call depth before starting a task member.
                wait = a.get("wait", True)
                child = await launch_child(cid, header if wait else "")
                session = child["session"]
                call.target = call.chain[-1] = (node, session)
                if not wait:
                    call.status = "started"
                    return {**child, "status": call.status}
            elif session:
                if isolated:
                    # The trusted call marker is part of the delivery protocol, not the message to map.
                    sent = await self.hub.send(node, session, a["text"], isolated_header=header)
                else:
                    sent = await self.hub.send(node, session, text)
                receipt = self.submission(sent, internal=call.internal)
                if "status" in receipt:
                    call.status = receipt["status"]
                    return {"call_id": cid, "node": node, "session": session, **receipt}
            else:
                launched = await self.hub.launch(node, preset, a.get("cwd", ""), text)
                session = launched["id"]
                if "launch_permissions" in launched:
                    receipt["launch_permissions"] = launched["launch_permissions"]
                call.target = call.chain[-1] = (node, session)
            if on_start:
                await on_start(session)
            call.task_id = task_id
            res = await self.wait(node, session, self._marker(cid), timeout, run=call if task_id else None,
                                  isolated=isolated)
            if launch_child:
                res = {**child, **res}
                for key in ("reply", "screen"):
                    if res.get(key):
                        res[key] = self.hub.collaboration.redact(res[key])
            call.status, call.reply = res["status"], res.get("reply", "")
            if call.guidance:
                res["guidance"] = call.guidance
            return {"call_id": cid, "node": node, "session": session, **res, **receipt}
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
        if msgs is None or (not msgs and state == "attention"):  # may be waiting before the log exists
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
        session = snapshot.get("session")
        if isinstance(session, dict) and session.get("agent") == "agy":
            replies = [m for m in replies if m.get("phase") != "commentary"]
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

    async def wait(self, node: str, session: str, marker: str, timeout: int, *, run: Call | None = None,
                   isolated=False) -> dict:
        """Poll until the reply after `marker` is settled (same result twice in a row), or time out."""
        deadline = time.monotonic() + timeout
        previous, seen_busy, result = None, False, {"status": "pending", "reply": ""}
        while time.monotonic() < deadline:
            await asyncio.sleep(2)
            if run and run.guiding:
                previous = None
                continue
            expected = run.guidance if run else ""
            snapshot = await self.hub.read(node, session, limit=3000)  # big enough to still contain the marker
            if run and (run.guiding or expected != run.guidance):
                previous = None
                continue
            seen_busy |= snapshot.get("state") == "busy"
            # In a guided run, neither the original response nor terminal text is an acceptance result.
            result = _isolated_reply(snapshot, marker) if isolated else self._reply_after(snapshot, expected or marker)
            if expected and (result["status"] == "missing" or snapshot.get("messages") is None):
                if snapshot.get("state") == "attention":
                    result = {"status": "needs_input", "waiting_on_prompt": True, "reply": ""}
                elif snapshot.get("state") == "idle":
                    result = {"status": "unconfirmed", "reply": "",
                              "note": "Guidance was not found in the chat. Check the terminal before verifying."}
                else:
                    previous = None
                    continue
            if result.pop("screenonly", False) and not seen_busy and result["status"] == "done":
                continue  # screen-only agents: wait until they were seen working
            if result["status"] in ("done", "needs_input", "unconfirmed") and result == previous:
                return result
            previous = result
        return {**result, "status": "timeout",
                "note": f"no final answer within {timeout}s; the agent may still be working. Use read_session later."}

    async def peek(self, node: str, session: str, cid: str, resume_id: str = "", *, guidance: str = "") -> dict:
        """One look at a task call's reply, without sending anything (the "check again" buttons)."""
        base = {"call_id": cid, "node": node, "session": session}
        if self._isolated(node, session):
            return {**base, "status": "unknown", "reply": "", "note": "Cannot inspect an isolated task run."}
        try:
            snapshot = await self.hub.read(node, session, limit=3000, screen=False)
        except Exception:
            return {**base, "status": "unknown", "reply": "", "note": "The saved session could not be read."}
        if guidance and snapshot.get("messages") is None:
            return {**base, "status": "unknown", "reply": "", "note": "Cannot confirm guidance from a screen."}
        result = self._reply_after(snapshot, guidance or self._marker(cid, resume_id))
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
            receipt = {}
            if self._reply_after(snapshot, marker)["status"] == "missing":
                if snapshot.get("state") != "idle":
                    raise Refused("the saved session is not idle")
                try:
                    sent = await self.hub.send(node, session, self.call_header(cid) + marker + "\n\n" + text)
                except (HTTPBadGateway, HTTPConflict) as error:
                    if _submit_not_attempted(error):
                        raise Refused("The continuation was not sent. Check the terminal before retrying.") from error
                    raise
                receipt = self.submission(sent, internal=True)
                if "status" in receipt:
                    call.status = receipt["status"]
                    return {"call_id": cid, "node": node, "session": session, **receipt}
            result = await self.wait(node, session, marker, timeout)
            call.status, call.reply = result["status"], result.get("reply", "")
            return {"call_id": cid, "node": node, "session": session, **result, **receipt}
        finally:
            self._finish(call)

    async def monitor_task(self, node: str, session: str, cid: str, timeout: int, *, guidance: str = "") -> dict:
        """Keep waiting for a task's reply after the user answered the agent's prompt in its own UI."""
        target = (node, session)
        self._check_saved_target(cid, target)
        call = Call(cid, 1, None, target, [target], "", internal=True, guidance=guidance)
        self.active[cid] = call
        try:
            result = await self.wait(node, session, self._marker(cid), timeout, run=call)
            call.status, call.reply = result["status"], result.get("reply", "")
            return {"call_id": cid, "node": node, "session": session, **result}
        finally:
            self._finish(call)


def _unescape(text: str) -> str:
    # Some TUIs log our "[AIHub call …]" header with markdown escapes (\[, \_).
    return re.sub(r"\\([\[\]_-])", r"\1", text)
