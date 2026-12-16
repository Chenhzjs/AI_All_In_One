"""The agents working on a task ("members", stored as `task_chats` in the task file) and messages to them.

A member is one agent on one machine with one current session:
  * Claude Code / Codex: pinned to the conversation log (`claude:<uuid>`), so it survives a restart with --resume;
  * Gemini CLI and other terminal agents: pinned to their tmux pane (`pane:tmux:%N`), read from the screen;
  * desktop apps (optional): the app's conversation id.
"New session" replaces a member's session and keeps the old conversation readable (`previous`).
The task's assignee is an implicit member.

Context sharing (on unless the task says `context_sharing: off`): every message AIHub sends to a member ends with a
short note naming the other members and the MCP tools to read them (task_brief, read_member, search_task_replies).
The agent decides itself whether it needs that context; the hub refuses those tools when sharing is off.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import PurePosixPath
import re
import secrets
import time
import uuid

from aiohttp.web import HTTPException

from .calls import _submit_not_attempted
from .runner import _run_error_detail

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_NAME_LIMIT = 48
AGENT_NAMES = {"claude": "Claude", "codex": "GPT", "gemini": "Gemini"}  # default member names; the user can rename
CONVERSATION_AGENTS = ("claude", "codex")  # agents whose conversation log AIHub can read
FIELDS = ("id", "node", "session", "kind", "binding", "agent", "label")


class TaskChatConflict(ValueError):
    """The chat can't be used right now (changed, offline, busy); nothing was sent."""


def _binding(session: dict) -> str:
    """The conversation a live session shows, or "" if it can't be identified."""
    if session.get("kind") == "gui":
        ident = session.get("conversation_id")
        ok = session.get("native_chat") is True and isinstance(ident, str) and re.fullmatch(r"[0-9a-f]{64}", ident)
        return ident if ok else ""
    agent, log = session.get("agent"), session.get("transcript")
    if session.get("kind") != "tmux":
        return ""
    if agent not in CONVERSATION_AGENTS:  # no readable log: the pane itself is the session
        return f"pane:{session['id']}" if session.get("is_agent") and agent else ""
    if not isinstance(log, str):
        return ""
    prefix = "" if agent == "claude" else r"rollout-.+-"
    match = re.fullmatch(rf"{prefix}({_UUID})\.jsonl", re.split(r"[/\\]", log)[-1])
    return f"{agent}:{match[1]}" if match else ""


def _record(tid: str, session: dict, label: str = "") -> dict | None:
    binding = _binding(session)
    if not binding:
        return None
    node, kind, sid = session["node"], session["kind"], session["id"]
    agent = session.get("agent") or session.get("name") or sid
    return {"id": uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([tid, node, kind, binding])).hex,
            "node": node, "session": sid, "kind": kind, "binding": binding, "agent": agent,
            "label": label or session.get("title") or AGENT_NAMES.get(agent) or agent}


_NOTE = re.compile(r"\n*\[AIHub task context: T-\d+\][^\n]*\n[^\n]*")
STARTING_SECONDS = 90  # a new session's log may not exist yet


def sharing(task: dict) -> bool:
    return task.get("context_sharing") != "off"


def handle(label: str) -> str:
    return "@" + (re.sub(r"[^\w-]+", "-", label.strip().lower()).strip("-") or "agent")


def context_note(task: dict, member: dict, others: list[dict]) -> str:
    """The two lines appended to every message to a member while context sharing is on."""
    names = ", ".join(o["handle"] for o in others) or "none yet"
    arguments = json.dumps({"id": task["id"]}, separators=(",", ":"))
    return (f"[AIHub task context: {task['id']}] You are {member['handle']}; other agents on this task: {names}.\n"
            f"If their work matters for this step, read it with the AIHub MCP tools task_brief / read_member / "
            f"search_task_replies ({arguments}). Decide yourself whether you need it.")


def summary_note(task: dict) -> str:
    """Appended to every message to a member: keep the task's Status (shown in the task overview) current."""
    arguments = json.dumps({"id": task["id"], "summary": "…"}, separators=(",", ":"), ensure_ascii=False)
    return (f"[AIHub task status] When this turn is done, update the task's Status for the overview with the AIHub MCP "
            f"tool update_task {arguments}: 2-4 sentences on where it stands, what is next, and any blocker.")


# Joining is not an instruction: without a first message from the user, a new member acknowledges and waits. It still
# has to answer something, because its conversation log (which pins it to the task) only appears after a first turn.
WAIT_NOTE = ("Don't start on the task yet. Reply only with \"Ready\" (no tools, no reading) and wait for the user's "
             "message.")


SUMMARY_REQUEST = ("Please update this task's Status now (AIHub MCP update_task with summary): 2-4 sentences on where "
                   "it stands, what is next, and any blocker. Only that, no other work.")


def _same_chat(a: dict, b: dict) -> bool:
    return (a["node"], a["kind"], a["binding"]) == (b["node"], b["kind"], b["binding"])


class TaskChats:
    def __init__(self, hub):
        self.hub = hub
        self._sending: dict[tuple[str, str], str] = {}  # (node, session) -> task id, while a quick message is in flight

    # ---- membership ----------------------------------------------------------------
    @staticmethod
    def _stored(task: dict) -> list[dict]:
        return [row for row in task.get("task_chats") or []
                if isinstance(row, dict) and all(isinstance(row.get(k), str) and row[k] for k in FIELDS)]

    @staticmethod
    def _assignee(task: dict, sessions: list[dict]) -> dict | None:
        node, sid = task.get("assignee_node"), task.get("assignee_session")
        match = next((s for s in sessions if s.get("node") == node and s.get("id") == sid), None)
        row = _record(task["id"], match, task.get("assignee_title") or "") if match else None
        expected = task.get("assignee_conversation")
        return row if row and (not expected or row["binding"] == expected) else None

    async def _member(self, tid: str, participant_id: str) -> dict:
        task = self.hub.tasks.get(tid)
        if row := next((r for r in self._stored(task) if r["id"] == participant_id), None):
            return row
        if task.get("assignee_node") in self.hub.nodes and task.get("assignee_session"):
            implicit = self._assignee(task, await self.hub.list_sessions(task["assignee_node"]))
            if implicit and implicit["id"] == participant_id:
                return implicit
        raise TaskChatConflict("This agent no longer belongs to the task. Refresh the group.")

    def _connection(self, node: str):
        conn = self.hub.nodes.get(node)
        if conn is None or conn.ws.closed:
            raise TaskChatConflict("The participant's machine is offline.")
        return conn

    async def _live(self, row: dict, *, sessions=None, follow_cli: bool = False) -> tuple[object, str, str]:
        """(connection, state, session id) of the participant's conversation right now.

        Terminal chats are looked up by conversation id; with `follow_cli` a chat that was reopened in another pane
        is followed, otherwise that counts as changed (the pane in the link would be wrong).
        """
        conn = self._connection(row["node"])
        if row["kind"] == "gui" or row["binding"].startswith("pane:"):
            if sessions is None:
                sessions = await self.hub.list_sessions(row["node"])
            match = next((s for s in sessions if s.get("node") == row["node"] and s.get("id") == row["session"]), None)
            if not match or _binding(match) != row["binding"]:
                raise TaskChatConflict("This agent's session is gone. Start a new session for it.")
            return conn, match.get("state") or "unavailable", row["session"]
        try:
            target = await self.hub.resolve_conversation(row["node"], row["binding"])
        except (ValueError, OSError, HTTPException) as error:
            raise TaskChatConflict("The named CLI chat could not be verified.") from error
        if target["session"] != row["session"] and not (follow_cli and target["running"]):
            raise TaskChatConflict("The named CLI chat moved or closed. Add its verified pane again.")
        state = target["state"] if target["ready"] or target["state"] != "idle" else "unavailable"
        return conn, state, target["session"]

    def _busy(self, row: dict) -> bool:
        """Another quick message or a task run is using this chat."""
        node, session = row["node"], row["session"]
        runner = self.hub.runner
        return ((node, session) in self._sending
                or runner.conversation_reserved(node, session, row["binding"] if row["kind"] == "tmux" else "")
                or any(runner.phase.get(t["id"]) and runner.assignment(t)[:2] == (node, session)
                       for t in self.hub.tasks.all()))

    def reserves(self, node: str, session: str) -> bool:
        return (node, session) in self._sending

    def reserves_task(self, tid: str) -> bool:
        return tid in self._sending.values()

    async def participants(self, tid: str, *, node_allowed=None) -> list[dict]:
        task = self.hub.tasks.get(tid)
        allowed = node_allowed or (lambda _: True)
        rows = [row for row in self._stored(task) if allowed(row["node"])]
        nodes = {row["node"] for row in rows}
        if (assigned := task.get("assignee_node")) and allowed(assigned):
            nodes.add(assigned)
        groups = await asyncio.gather(*(self.hub.list_sessions(n) for n in nodes if n in self.hub.nodes))
        sessions = [s for group in groups for s in group]
        assignee = self._assignee(task, sessions)
        if assignee and not any(_same_chat(row, assignee) for row in rows):
            rows.insert(0, assignee)

        async def describe(row):
            live = {}
            try:
                _, state, sid = await self._live(row, sessions=sessions)
                live = next((x for x in sessions if x.get("node") == row["node"] and x.get("id") == sid), {})
            except TaskChatConflict:
                state = ("offline" if row["node"] not in self.hub.nodes
                         else "starting" if time.time() - row.get("started", 0) < STARTING_SECONDS else "changed")
            if state == "idle" and self._busy(row):
                state = "reserved"
            public = self._public(row, state, task.get("task_chat_labels") or {})
            # Prefer what the session's log shows (it changes if the user switches model inside the agent), unless
            # AIHub changed the settings after the log was last written.
            if live.get("settings_seen_at", 0) > row.get("settings_at", row.get("started", 0)):
                public.update({k: live[k] for k in ("model", "effort") if live.get(k)})
            return public

        members = list(await asyncio.gather(*(describe(row) for row in rows)))
        for member in members:
            if sum(m["handle"] == member["handle"] for m in members) > 1:
                member["handle"] += "-" + re.sub(r"[^\w-]+", "-", member["node"].lower())
        return members

    def _public(self, row: dict, state: str, labels: dict) -> dict:
        custom = labels.get(row["id"]) if isinstance(labels.get(row["id"]), str) else ""
        data = {k: row[k] for k in ("id", "node", "session", "agent", "kind")}
        data.update(label=custom or row["label"], default_label=row["label"], custom_label=custom, state=state,
                    preset=row.get("preset", ""), model=row.get("model", ""), effort=row.get("effort", ""),
                    previous=len(row.get("previous") or []), readable=not row["binding"].startswith("pane:"))
        data["handle"] = handle(data["label"])
        if (row["node"], row["session"]) in self._sending:
            data["delivery"] = {"state": "pending"}
        return data

    async def list(self, tid: str) -> dict:
        return {"participants": await self.participants(tid)}

    async def request_summary(self, tid: str) -> dict:
        """Ask one idle agent on the task (the assignee first) to refresh the task's Status."""
        everyone = await self.participants(tid)
        members = [m for m in everyone if m["state"] == "idle"]
        if not everyone:
            raise TaskChatConflict("No agent is on this task yet. Add one on the task page; it writes the Status as it works.")
        if not members:
            raise TaskChatConflict("No agent on this task is idle right now; the Status updates after their next turn.")
        member = members[0]
        await self.send(tid, member["id"], SUMMARY_REQUEST)
        return {"asked": member["label"], "node": member["node"]}

    async def _roster_with(self, tid: str, row: dict) -> dict:
        data = await self.list(tid)
        chosen = next((p for p in data["participants"] if p["id"] == row["id"]), None)
        return {**data, "participant": chosen or self._public(row, "changed", {})}

    async def rename(self, tid: str, participant_id: str, name: object) -> dict:
        label = name.strip() if isinstance(name, str) else None
        if label is None or len(label) > _NAME_LIMIT or not label.isprintable():
            raise ValueError(f"Use up to {_NAME_LIMIT} printable characters for the agent name.")
        row = await self._member(tid, participant_id)
        labels = dict(self.hub.tasks.get(tid).get("task_chat_labels") or {})
        if label:
            labels[participant_id] = label
        else:
            labels.pop(participant_id, None)
        self.hub.tasks.update(tid, {}, task_chat_labels=labels)
        return await self._roster_with(tid, row)

    async def add(self, tid: str, node: str, session: str) -> dict:
        self.hub.tasks.get(tid)
        self._connection(node)
        sessions = await self.hub.list_sessions(node)
        match = next((s for s in sessions if s.get("node") == node and s.get("id") == session), None)
        row = _record(tid, match) if match else None
        if not row:
            if match and match.get("kind") == "tmux" and match.get("agent") in ("claude", "codex"):
                raise TaskChatConflict("This terminal has no verified conversation yet. "
                                       "Open a conversation in the pane and try again.")
            raise TaskChatConflict("Choose a bound desktop Codex chat or a verified Claude Code or Codex pane.")
        await self._live(row, sessions=sessions)
        rows = self._stored(self.hub.tasks.get(tid))
        prior = next((r for r in rows if r["id"] == row["id"]), None)
        if prior is None or prior["session"] != session:
            self.hub.tasks.update(tid, {}, task_chats=[r for r in rows if r is not prior] + [row])
        return await self._roster_with(tid, row)

    # ---- reading ----------------------------------------------------------------------
    async def _snapshot(self, row: dict, conn, session: str, **page) -> dict:
        native = {"view": "conversation", "conversation_id": row["binding"]} if row["kind"] == "gui" else {}
        try:
            return await conn.call("read", session=session, **native, **page)
        except (HTTPException, OSError, RuntimeError) as error:
            raise TaskChatConflict("The participant chat could not be read.") from error

    async def scope(self, tid: str, participant_id: str, node: str, session: str, *, action: str = "read",
                    conversation_id: str | None = None):
        """Check that a task chat link (node/session in the URL) still points at the participant, and may `action`."""
        try:
            row = await self._member(tid, participant_id)
        except FileNotFoundError:
            raise TaskChatConflict("This task is no longer available.") from None
        if (row["node"], row["session"]) != (node, session):
            raise TaskChatConflict("This is not the linked participant chat. Open it again from Task Detail.")
        if conversation_id is not None and row["binding"] != conversation_id:
            raise TaskChatConflict("The desktop chat binding changed. Open it again from Task Detail.")
        if action in ("keys", "kill") and row["kind"] != "tmux":
            raise TaskChatConflict("This action is available only for terminal chats.")
        conn, state, _ = await self._live(row)
        if action != "read" and action != "keys" and self._busy(row):
            raise TaskChatConflict("This participant has an active task or a message being sent.")
        if action == "send" and state != "idle":
            raise TaskChatConflict("The participant is busy or waiting for input.")
        return row, conn

    async def scoped_read(self, tid: str, participant_id: str, node: str, session: str, *,
                          conversation_id: str | None = None, **page) -> dict:
        row, conn = await self.scope(tid, participant_id, node, session, conversation_id=conversation_id)
        if row["kind"] != "tmux":
            page.pop("screen", None)
        return await self._snapshot(row, conn, session, **page)

    async def read_for_search(self, tid: str, participant_id: str, *, limit: int, node_allowed=None) -> dict:
        """Recent messages of a participant; falls back to the hub's saved copy when the CLI chat is closed."""
        row = await self._member(tid, participant_id)
        if node_allowed is not None and not node_allowed(row["node"]):
            raise TaskChatConflict("This chat is outside the caller's node policy.")
        try:
            conn, state, session = await self._live(row, follow_cli=True)
            snapshot = await self._snapshot(row, conn, session, limit=limit, screen=row["binding"].startswith("pane:"))
        except TaskChatConflict:
            saved = row["kind"] == "tmux" and await self.hub.read_saved_conversation(row["node"], row["binding"],
                                                                                      limit=limit)
            if not saved:
                raise
            return dict(saved, verified_idle=False)
        result = {k: snapshot.get(k) for k in ("messages", "first", "total", "has_more", "state", "title", "screen")}
        result["verified_idle"] = state == "idle" and snapshot.get("state") == "idle"
        return result

    # ---- sending ----------------------------------------------------------------------
    async def acknowledge(self, tid: str, participant_id: str, attempt_id: str) -> dict:
        """Kept for older clients: deliveries are no longer held after the send returns."""
        return {"ok": True, **await self.list(tid)}

    async def send(self, tid: str, participant_id: str, text: str, *, context: str = "",
                   include_task_context: bool = False, **_) -> dict:
        if not isinstance(text, str) or not text.strip():
            raise TaskChatConflict("Write a nonempty message.")
        row = await self._member(tid, participant_id)
        _, conn = await self.scope(tid, participant_id, row["node"], row["session"], action="send")
        outgoing = text + ("\n\n" + context if context else "")
        return await self.dispatch(tid, row, conn, outgoing, files=[], submit=True)

    async def dispatch(self, tid: str, row: dict, conn, text: str, *, files: list[dict], submit: bool, **_) -> dict:
        target = (row["node"], row["session"])
        if target in self._sending:
            raise TaskChatConflict("The participant is busy or has a message being sent.")
        task = self.hub.tasks.get(tid)
        if submit:
            members = await self.participants(tid)
            me = next((m for m in members if m["id"] == row["id"]), None) or {"handle": handle(row["label"])}
            stored = next((r for r in self._stored(task) if r["id"] == row["id"]), None)
            if stored is not None and not stored.get("briefed"):  # an existing chat added to the task
                text = f"{self.brief(task, row, me)}\n\n{text}"
            if sharing(task):
                text = f"{text}\n\n{context_note(task, me, [m for m in members if m['id'] != row['id']])}"
            text = f"{text}\n{summary_note(task)}"
        binding = {"conversation_id": row["binding"]} if row["kind"] == "gui" else {}
        self._sending[target] = tid
        try:
            result = await conn.call("send", timeout=180, session=row["session"], text=text, files=files,
                                     submit=submit, **binding)
        except Exception as error:
            if _submit_not_attempted(error):
                raise TaskChatConflict(_run_error_detail(error)) from error
            result = None
        finally:
            self._sending.pop(target, None)
        if isinstance(result, dict) and result.get("ok") is True:
            self._after_send(tid, row["id"])
            return result
        return {"ok": False, "delivery": "unknown",
                "error": "Could not confirm the message. Check the original chat before trying again."}

    # ---- members: start, configure, remove ---------------------------------------------
    def brief(self, task: dict, row: dict, me: dict) -> str:
        """What a member is told when it joins: the task, where its file is, and its name in the group."""
        path = self.hub.from_rel(row["node"], task["rel"])
        lines = [f"[AIHub task {task['id']}] You are {me['handle']}, one of the agents working on: {task['title']}"]
        if task.get("description"):
            lines += ["", task["description"][:4000]]
        if task.get("acceptance"):
            lines += ["", "Done when:", *(f"{i}. {a['text']}" for i, a in enumerate(task["acceptance"], 1))]
        if path:
            lines += ["", f"Task file: {path} (shared AIHub workspace). Tick its checklist and add short '## Activity' "
                          "lines as you go; leave '## Acceptance' and 'status' to the user."]
        lines += ["", self.work_scope(task, row)]
        return "\n".join(lines)

    def work_scope(self, task: dict, row: dict) -> str:
        """Where the member may work: its project's folder. Agents otherwise search the whole workspace (other
        projects) and the whole machine for anything that looks related."""
        parts = PurePosixPath(task["rel"]).parts
        folder = self.hub.from_rel(row["node"], "/".join(parts[:2])) if len(parts) > 3 and parts[0] == "projects" else ""
        where = f"this project's folder ({folder})" if folder else "the folder you were started in"
        return (f"Scope: work in {where}. Do not search or read other projects, the rest of the AIHub workspace, or "
                "the rest of this machine unless the task asks for it; if you think you need something outside, ask "
                "first. Ask before installing toolchains or downloading large things.")

    def _save_member(self, tid: str, row: dict, replacing: str = "") -> None:
        rows = [r for r in self._stored(self.hub.tasks.get(tid)) if r["id"] not in (row["id"], replacing)]
        self.hub.tasks.update(tid, {}, task_chats=rows + [row])

    def _after_send(self, tid: str, member_id: str) -> None:
        task = self.hub.tasks.get(tid)
        rows = self._stored(task)
        changed = False
        for r in rows:
            if r["id"] == member_id and not r.get("briefed"):
                r["briefed"], changed = True, True
        updates = {"status": "in_progress"} if task["status"] == "todo" else {}
        if changed or updates:
            self.hub.tasks.update(tid, updates, task_chats=rows)

    async def start(self, tid: str, node: str, preset: str, *, model: str = "", effort: str = "", name: str = "",
                    text: str = "", replace: str = "") -> dict:
        """Start a new session as a member (or as `replace`'s new session) and give it the task brief."""
        task = self.hub.tasks.get(tid)
        conn = self._connection(node)
        if preset not in (conn.info.get("presets") or []):
            raise ValueError(f"{node} has no agent preset {preset!r}.")
        old = await self._member(tid, replace) if replace else None
        if not model and not effort:  # the machine's defaults for this agent (Setup → Configure agents)
            chosen = self.hub.setup.agent_defaults(node).get(preset) or {}
            model, effort = chosen.get("model", ""), chosen.get("effort", "")
        if old and old["kind"] != "tmux":
            raise ValueError("Only terminal agents can start a new session here.")
        label = (name or "").strip() or (old["label"] if old else "")
        agent_guess = (conn.info.get("agent_options") or {}).get(preset, {}).get("agent") or preset
        label = label or AGENT_NAMES.get(agent_guess) or preset.capitalize()
        if len(label) > _NAME_LIMIT or not label.isprintable():
            raise ValueError(f"Use up to {_NAME_LIMIT} printable characters for the agent name.")
        if old:
            try:
                _, _, session = await self._live(old)
                await conn.call("kill", session=session)
            except TaskChatConflict:
                pass  # the old session is already gone
        rel = f"projects/{task['project']}" if task.get("project") else ""
        cwd = (self.hub.from_rel(node, rel) if rel else "") or conn.info.get("workspace") or ""
        members = [m for m in await self.participants(tid) if not old or m["id"] != old["id"]]
        me = {"handle": handle(label)}
        prompt = self.brief(task, {"node": node}, me) + f"\n\n{text.strip() if text.strip() else WAIT_NOTE}"
        if sharing(task):
            prompt += "\n\n" + context_note(task, me, members)
        pane = await self.hub.launch(node, preset, cwd, prompt, name=f"{tid.lower()}-{preset}-{secrets.token_hex(2)}",
                                     model=model, effort=effort)
        row = None
        deadline = time.monotonic() + 30  # Codex names its log only once it starts writing
        while row is None:
            row = _record(tid, pane, label)
            if row is None:
                if time.monotonic() > deadline:
                    raise ValueError("The agent started, but its conversation could not be identified yet.")
                await asyncio.sleep(1)
                found = [s for s in await self.hub.list_sessions(node) if s.get("id") == pane["id"]]
                pane = found[0] if found else pane
        row.update(preset=preset, model=model, effort=effort, briefed=True, started=int(time.time()))
        if old:
            row["id"] = old["id"]
            previous = list(old.get("previous") or [])
            if not old["binding"].startswith("pane:"):
                previous.append(old["binding"])
            row["previous"] = previous
        self._save_member(tid, row, replacing=old["id"] if old else "")
        if task["status"] == "todo" and text.strip():  # work was asked for; a member that only joined changes nothing
            self.hub.tasks.update(tid, {"status": "in_progress"})
        return await self._roster_with(tid, row)

    async def configure(self, tid: str, member_id: str, *, model: str = "", effort: str = "") -> dict:
        """Change a member's model / effort: restart its session with --resume, so the conversation continues."""
        row = await self._member(tid, member_id)
        if row["kind"] != "tmux" or row["agent"] not in CONVERSATION_AGENTS:
            raise ValueError("Model and effort can be changed on Claude and GPT (Codex) members; "
                             "for other agents start a new session.")
        conn, state, session = await self._live(row)
        if state != "idle" or self._busy(row):
            raise TaskChatConflict("Wait until the agent is idle, then change its settings.")
        await conn.call("kill", session=session)
        target = await conn.call("resolve_conversation", timeout=60, conversation=row["binding"], resume=True,
                                 model=model, effort=effort)
        if not target.get("session"):
            raise TaskChatConflict("The session did not restart. Open it from the Agents page.")
        row.update(session=target["session"], model=model, effort=effort, settings_at=int(time.time()))
        self._save_member(tid, row)
        return await self._roster_with(tid, row)

    async def remove(self, tid: str, member_id: str) -> dict:
        """Take an agent off the task. Its session keeps running; close it from the Agents page if wanted."""
        task = self.hub.tasks.get(tid)
        rows = self._stored(task)
        if any(r["id"] == member_id for r in rows):
            self.hub.tasks.update(tid, {}, task_chats=[r for r in rows if r["id"] != member_id])
        else:
            row = await self._member(tid, member_id)  # the implicit assignee
            if (row["node"], row["session"]) == (task.get("assignee_node"), task.get("assignee_session")):
                self.hub.tasks.update(tid, {"assignee": "", "assignee_node": "", "assignee_session": ""})
        return await self.list(tid)

    # ---- context sharing: what agents can read about each other --------------------------
    def _require_sharing(self, tid: str) -> dict:
        task = self.hub.tasks.get(tid)
        if not sharing(task):
            raise TaskChatConflict(f"Context sharing is off for {tid}; ask the user if you need the other agents' work.")
        return task

    async def _find(self, tid: str, member: str) -> dict:
        members = await self.participants(tid)
        key = (member or "").strip()
        match = [m for m in members if key in (m["id"], m["handle"], m["handle"][1:], m["label"])]
        if len(match) != 1:
            raise ValueError(f"Unknown member {member!r}; members: {', '.join(m['handle'] for m in members)}")
        return match[0]

    async def task_brief(self, tid: str) -> dict:
        """MCP task_brief: the task and, per member, its state and latest request and reply."""
        task = self._require_sharing(tid)
        out = {"id": tid, "title": task["title"], "status": task["status"], "description": task["description"][:4000],
               "done_when": [a["text"] for a in task.get("acceptance") or []], "members": []}
        for m in await self.participants(tid):
            entry = {k: m[k] for k in ("handle", "agent", "node", "state", "model", "effort")}
            try:
                page = await self.read_for_search(tid, m["id"], limit=40)
                msgs = page.get("messages") or []
                request = next((x["text"] for x in reversed(msgs) if x["role"] == "user"), "")
                request = _NOTE.sub("", request)
                if request.startswith(f"[AIHub task {tid}]"):  # the brief AIHub sent; keep only what the user added
                    request = request.split("\n\n", 1)[1] if "\n\n" in request else ""
                    request = re.sub(r"(?s)^.*?(?:\n\nTask file: [^\n]*\n?)", "", request) if "Task file:" in request else ""
                    request = request.strip() or "(the task brief)"
                entry["last_request"] = request[-1500:]
                entry["last_reply"] = next((x["text"][-2500:] for x in reversed(msgs) if x["role"] == "assistant"), "")
                if not msgs and page.get("screen"):
                    entry["screen"] = page["screen"][-2500:]
            except (ValueError, OSError, HTTPException):
                entry["unavailable"] = True
            out["members"].append(entry)
        return out

    async def read_member(self, tid: str, member: str, *, before: int | None = None, limit: int = 40,
                          session: int = 0) -> dict:
        """MCP read_member: page through a member's conversation; session=1.. reads its earlier sessions."""
        self._require_sharing(tid)
        m = await self._find(tid, member)
        limit = max(1, min(int(limit), 200))
        row = await self._member(tid, m["id"])
        if session:
            previous = list(reversed(row.get("previous") or []))
            if not 0 < session <= len(previous):
                raise ValueError(f"{m['handle']} has {len(previous)} earlier session(s).")
            page = await asyncio.to_thread(self.hub.history_store.find, row["node"], previous[session - 1],
                                           before, limit)
            if page is None:
                raise ValueError("That earlier session has not been saved by the hub.")
        else:
            conn, _, sid = await self._live(row, follow_cli=True)
            kw = {"limit": limit, "screen": row["binding"].startswith("pane:")}
            if before is not None:
                kw["before"] = before
            page = await self._snapshot(row, conn, sid, **kw)
        result = {"member": m["handle"], "session": session or "current", "earlier_sessions": m["previous"],
                  **{k: page.get(k) for k in ("messages", "first", "total", "has_more")}}
        if not page.get("messages") and page.get("screen"):
            result["screen"] = page["screen"][-6000:]
        result["hint"] = "Pass before=<first> to read older messages."
        return result
