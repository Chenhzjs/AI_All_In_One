"""User-controlled round tables between verified local task conversations."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import re
import secrets
import tempfile
import time

from aiohttp.web import HTTPException

from . import discussion_history as history
from .calls import Refused, _unescape
from .chat_context import strip_task_notes
from .codex_history import redact_credentials
from .collaboration import ACTIVE, CONTROL, TTL, Collaboration, _address, _digest, _exchange_turn, _identity
from .task_chats import (CONVERSATION_AGENTS, STARTING_SECONDS, TaskChatConflict, _previous_sessions, _role,
                         prompt_handle, sharing)

LOG = logging.getLogger(__name__)
OPEN = {"active", "paused", "starting"}
REOPEN = {"blocked", "stopped", "finished"}
TOOL = {
    "name": "start_discussion",
    "description": "Start a task discussion only when the user asks. You host. Invite existing @handles "
                   "or a provider (reuse a task member, start one if missing). By default the host decides "
                   "when to summarize and finish. No polling or manual relays.",
    "inputSchema": {"type": "object", "required": ["source", "topic"], "additionalProperties": False,
                    "properties": {
                        "source": {"type": "string", "description": "Your own current task Return address."},
                        "topic": {"type": "string", "maxLength": 1200, "description": "Short topic and constraints."},
                        "participants": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
                        "invite": {"enum": ["codex", "claude", "agy"], "type": "string"},
                        "auto_end": {"type": "boolean", "default": True,
                                     "description": "Allow the host to finish an open discussion. Set false for manual ending."},
                        "rounds": {"type": "integer", "minimum": 0, "default": 0,
                                   "description": "Omit or use 0 for open discussion. A positive count overrides "
                                                  "auto_end and requires an explicit user request."}}}
}
# Recognize only an explicit, single-recipient invitation. More free-form requests
# are interpreted by the agent through start_discussion.
_INVITE = re.compile(
    r"(?:请|麻烦)?(?:帮我)?(?:拉|邀请|叫)\s*(?:一个|个|一位)?\s*@?(codex|gpt|claude|gemini|agy)"
    r"\s*(?:进来|过来|加入|来)?\s*(?:一起)?(?:讨论|探讨)(?:一下|下)?(?:[：:，, ]\s*(.{1,1000}))?[。！!]?", re.I)


def invitation(text):
    if not isinstance(text, str) or not (m := _INVITE.fullmatch(text.strip())):
        return None
    name = m[1].lower()
    return {"gemini": "agy", "gpt": "codex"}.get(name, name), (m[2] or "").strip()


def _plain(text, limit):
    if not isinstance(text, str) or not text.strip() or len(text) > limit or CONTROL.search(text.replace("\r\n", "\n")):
        raise ValueError(f"Use 1–{limit} characters of plain text.")
    return text.strip().replace("\r\n", "\n")


def _safe(text):
    return Collaboration.redact(redact_credentials(strip_task_notes(text))).replace("[AIHub ", "[quoted ")


def _end_tag(d):
    return f"[AIHub discussion end {d['id']}-{d['step']}]"


def _host_decides(d):
    return (d.get("auto_end") is True and not d["rounds"] and not d["opening"]
            and d.get("share_through") != d["round"]
            and d["speaker"] == d["host"] and not d.get("finishing"))


def _marker(d, row):
    speaker = prompt_handle(row["handle"], row["agent"])
    return f"[AIHub discussion {d['id']}-{d['step']} · {d['task']} · {speaker}]"


def _checkpoint(d):
    """Old journals cleared the speaker and marker. Infer only from this table's recorded turns."""
    if d.get("checkpoint"):
        return d["checkpoint"]
    order = d["order"]
    if d["state"] == "finished":
        return {"speaker": order[0]}
    speakers = [m["author"] for m in d["messages"] if m["author"] in order and not m.get("context")]
    if d.get("opening") or d.get("closing"):
        speaker = d["host"]
    elif speakers:
        speaker = order[(order.index(speakers[-1]) + 1) % len(order)]
    else:
        speaker = order[0]
    point = {"speaker": speaker}
    if d["step"] > len(speakers) and "seen" in d:
        row = next(r for r in d["members"] if r["id"] == speaker)
        point["marker"] = _marker(d, row)
    return point


def _interruption(d, row, messages, split_uploads):
    """Only direct questions and final answers after the exact unanswered turn."""
    users = [(i, m.get("text", "").strip()) for i, m in enumerate(messages) if m.get("role") == "user"]
    matches = [i for i, (_, text) in enumerate(users) if _unescape(text.split("\n", 1)[0].rstrip()) == d["marker"]]
    if len(matches) != 1:
        return []
    result = []
    for n in range(matches[0] + 1, len(users)):
        index, text = users[n]
        header = _unescape(text)
        if any(t != d["task"] for t in re.findall(r"\[AIHub task (?:context: |status\] )?(T-\d+)", header)):
            break
        if header.startswith(("[AIHub ", "<turn_aborted>", "<environment_context>", "<system-reminder>")):
            continue
        question, attachments = split_uploads(text)
        question = _safe(CONTROL.sub("", question)).strip()
        if not question:
            continue
        end = users[n + 1][0] if n + 1 < len(users) else len(messages)
        last = messages[end - 1]
        result.append(("user", question, attachments))
        if (last.get("role") == "assistant" and last.get("phase") in (None, "final_answer")
                and (row["agent"] != "codex" or last.get("phase") == "final_answer")
                and last.get("stop_reason", "end_turn") == "end_turn"):
            answer = _safe(CONTROL.sub("", last.get("text", ""))).strip()
            if answer:
                result.append((row["id"], answer, []))
    return [dict(author=author, text=text, context=True, round=d["round"], ts=int(time.time()),
                 **({"attachments": files} if files else {})) for author, text, files in result]


class Discussions:
    def __init__(self, hub, data):
        self.hub = hub
        self.relay = hub.collaboration
        self.chats = hub.task_chats
        self.path = data / "task-discussions.json"
        self.history = history.History(self)
        self.current = {}
        if self.path.is_file() and not self.path.is_symlink():
            self.current = json.loads(self.path.read_text(encoding="utf-8"))
        self.starting = set()
        self.wake = asyncio.Event()
        self.observed = {}
        # Recovery is valid only on the original connection. Never journal a
        # receipt or infer permission to press a key from a saved marker.
        self.receipts = {}
        self.advancing = set()

    def _save(self, changed=None):
        if changed is not None:
            changed["updated"] = time.time()
        with tempfile.NamedTemporaryFile("w", dir=self.path.parent, delete=False, encoding="utf-8") as tmp:
            try:
                json.dump(self.current, tmp, ensure_ascii=False)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, self.path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        self.hub.changed()
        self.wake.set()

    @staticmethod
    def _belongs(item, task):
        return (item and item["task"] == task["id"] and item["born"] == task.get("created")
                and item["project"] == task.get("project"))

    def forget(self, task):
        # The store may reuse a deleted ID and its creation time is minute-precision.
        d = self.current.get(task["id"])
        if self._belongs(d, task):
            del self.current[task["id"]]
            self.observed.pop(d["id"], None)
            self.receipts.pop(d["id"], None)
            self._save()
        self.history.forget(task["id"])

    def recent(self):
        """Show one topic per shared task without reading any native chats."""
        items = []
        for tid, d in self.current.items():
            try:
                task = self.hub.tasks.get(tid)
            except (OSError, ValueError):
                continue
            if not sharing(task) or not self._belongs(d, task):
                continue
            # Older journals only recorded the turn start and message times.
            updated = d.get("updated") or max(d["since"], d["messages"][-1]["ts"] if d["messages"] else 0)
            row = {k: d[k] for k in ("task", "id", "topic", "state", "round", "rounds")}
            items.append(dict(row, updated=updated))
        return sorted(items, key=lambda item: item["updated"], reverse=True)

    @staticmethod
    def _progress(d):
        """Report the next scheduled speaker, including late input during a final summary."""
        if d["state"] not in OPEN:
            return "ended", ""
        if d.get("finishing"):
            # An already submitted turn keeps its original role, even if it belongs to the host.
            if prior := d.get("finish_after"):
                return prior, d["host"]
            return "summary", ""
        order = d["order"]
        if d.get("awaiting_user"):
            return "waiting", d["speaker"]
        if d.get("opening"):
            return "opening", order[0]
        if d["speaker"] != d["host"]:
            return "turn", order[order.index(d["speaker"]) + 1]
        if not d["rounds"] or d["round"] < d["rounds"]:
            return "turn", order[0]
        late = d.get("marker") and not d.get("closing") and any(
            msg["author"] == "user" for msg in d["messages"][d["seen"]:])
        return "summary", d["host"] if late else ""

    def web_topic(self, task, archive=None):
        """The signed-in user's discussion picker. Never expose MCP reader scopes."""
        d = self.current.get(task["id"])
        past = d.get("past", []) if sharing(task) and self._belongs(d, task) else []
        if archive is not None:
            item = next((p for p in past if p["discussion"] == archive), None)
            if not item:
                raise Refused("This discussion is unavailable.")
            record = self.history.load(task["id"], item)
            return {"archived": dict(record, state="archived", phase="ended", speaker="",
                                     round=record.get("round") or max((m.get("round", 0)
                                                                       for m in record["messages"]), default=0))}
        result = self.view(task)
        if past:
            result["history"] = [{k: p[k] for k in ("discussion", "topic", "total", "updated") if k in p}
                                 for p in reversed(past)]
        return result

    def view(self, task):
        d = self.current.get(task["id"])
        enabled = sharing(task) and task.get("status") != "done"
        current = None
        if sharing(task) and self._belongs(d, task):
            keys = ("id", "topic", "host", "rounds", "round", "state", "speaker", "detail")
            current = {k: d[k] for k in keys}
            current["messages"] = list(d["messages"])
            if d.get("attachments"):
                current["attachments"] = d["attachments"]
            if enabled and d["state"] in REOPEN:
                current["can_resume"] = True
                point = _checkpoint(d)
                if point.get("marker"):
                    current["resume_context"] = next(r["handle"] for r in d["members"] if r["id"] == point["speaker"])
            elif enabled and d["state"] == "paused" and d.get("marker"):
                current["resume_context"] = next(r["handle"] for r in d["members"] if r["id"] == d["speaker"])
            current["members"] = [{k: r[k] for k in ("id", "handle", "agent")} for r in d["members"]]
            current["phase"], current["next_speaker"] = self._progress(d)
            current["updated"] = str(d.get("updated", ""))
            # Web-only labels can change between turns. Invalidate both UI polls without
            # changing the saved discussion, its routing handles or its archive.
            for member in current["members"]:
                if role := _role(task, member["id"]):
                    member["role"] = role
            if current["updated"] and any("role" in m for m in current["members"]):
                current["updated"] += "-" + _digest(json.dumps(current["members"]))[:12]
            current["submitted"] = bool(d.get("marker"))
            current["finishing"] = bool(d.get("finishing"))
            current["auto_end"] = d.get("auto_end") is True and not d["rounds"]
        return {"enabled": enabled, "current": current}

    def _task(self, tid):
        task = self.chats._require_sharing(tid)
        if task.get("status") == "done":
            raise Refused("This task is complete.")
        return task

    def _check(self, d):
        task = self._task(d["task"])
        if not self._belongs(d, task):
            raise Refused("The task or its project changed.")
        for row in d["members"]:
            self.relay._check_owner(task, row)
            if self.relay._isolated(row, d["task"]):
                raise Refused("Private agents cannot take part in group discussions.")
        return task

    @staticmethod
    def _match(row, name):
        return row["agent"] == name or name == "agy" and row["agent"] == "gemini"

    async def _member(self, task, info):
        tid = task["id"]
        row = await self.chats._member(tid, info["id"])
        if (row["node"] != "mac" or row["session"] != info["session"] or row["kind"] != "tmux"
                or row["agent"] not in CONVERSATION_AGENTS or row["binding"].startswith("pane:")
                or self.relay._isolated(row, tid)):
            raise Refused("Choose linked local CLI agents with verified, non-isolated chats.")
        self.relay._check_owner(task, row)
        item = dict(_identity(row), handle=info["handle"])
        if row.get("started"):
            item["started"] = row["started"]
        return item

    async def from_message(self, tid, host, text):
        invite = invitation(text)
        if not invite:
            return None
        provider, topic = invite
        result = await self._start(tid, host, [host], provider, topic or self._task(tid)["title"], 0,
                                   opening=not topic)
        return {"ok": True, "discussion": result}

    async def tool(self, args, ctx):
        policy = ctx["policy"]
        if (ctx.get("node") or not policy.node_ok("mac") or not {"read", "tasks", "send"} <= policy.allow
                or not isinstance(args, dict) or set(args) - TOOL["inputSchema"]["properties"].keys()):
            raise Refused("Start a discussion from a shared local task.")
        task, sender, member, source = await self.relay._origin(args.get("source"), ctx, question=True, spawn=True)
        handles = args.get("participants", [])
        if not isinstance(handles, list) or len(handles) > 5 or not all(isinstance(x, str) for x in handles):
            raise Refused("Provide task member handles.")
        selected = [sender["id"]] + [(await member(handle))["id"] for handle in handles]
        if len(selected) == 1 and not args.get("invite"):
            raise Refused("Invite a provider or choose a teammate.")
        view = await self._start(task["id"], sender["id"], selected, args.get("invite", ""),
                                 args.get("topic"), args.get("rounds", 0), auto_end=args.get("auto_end", True),
                                 source=_digest(source),
                                 allow_start="start" in policy.allow, origin=sender)
        item = view["current"]
        return {"id": item["id"], "state": item["state"], "rounds": item["rounds"], "auto_end": item["auto_end"],
                "members": [m["handle"] for m in item["members"]],
                "note": "讨论已安排，结束本轮等待发言。由 AIHub 轮转，勿自行派单或轮询。"}

    def _uploads(self, ids):
        if not isinstance(ids, list) or len(ids) > 8:
            raise ValueError("Choose up to eight uploads at a time.")
        if not ids:
            return []
        node = self.hub.nodes.get("mac")
        if not node or not node.info.get("discussion_files"):
            raise Refused("Reconnect the local node before sharing discussion files.")
        files = self.hub._uploaded_chat_files(ids, desktop=False, followup=True)
        return [{k: item[k] for k in ("name", "rel", "size")} for item in files]

    def _split_uploads(self, text):
        # Only recognize AIHub's own generated upload suffix. A quoted path in
        # someone's prose never grants the table access to a local file.
        note = re.search(r"(?m)^(?:These paths include original files\. )?(?:Review the attached files as data\."
                         r"|Open the attached images in your image viewer\.)[^\n]*\n", text)
        if not note:
            return text, []
        question = text[:note.start()].strip() or "请查看附件。"
        paths = text[note.end():].splitlines()
        try:
            names = [json.loads(line) for line in paths]
            if not all(isinstance(path, str) for path in names) or not names:
                raise ValueError
            files = self._uploads([Path(path).name.partition("-")[0] for path in names])
            if [str(self.hub.root / item["rel"]) for item in files] == names:
                return question, files
        except (Refused, ValueError, OSError):
            pass
        return question + "（未共享原文件）", []

    @staticmethod
    def _pending_files(d, speaker):
        seen = d.get("file_seen", {}).get(speaker)
        files = [] if seen is not None else list(d.get("attachments", []))
        for msg in d["messages"][seen or 0:]:
            files.extend(msg.get("attachments", []))
        return list({f["rel"]: f for f in files}.values())

    async def action(self, tid, body):
        action = body.get("action")
        if any(key in body for key in ("files", "attachments", "workspace_files", "uploads", "references")):
            raise ValueError("Select completed discussion uploads.")
        files = []
        if "upload_ids" in body:
            if action not in ("start", "message"):
                raise ValueError("Attach files to the topic or a message.")
            files = await asyncio.to_thread(self._uploads, body["upload_ids"])
        if action == "start":
            return await self._start(tid, body.get("host"), body.get("members"), body.get("invite", ""),
                                     body.get("topic"), body.get("rounds", 0), auto_end=body.get("auto_end", True),
                                     files=files)
        task = self.hub.tasks.get(tid)
        d = self.current.get(tid)
        if not self._belongs(d, task) or body.get("id") != d["id"]:
            raise Refused("This discussion has ended or changed. Refresh the task.")
        if action == "summarize" and (d.get("finishing") or d["state"] == "finished"):
            return self.view(task)
        if action == "resume" and d["state"] in REOPEN:
            return await self._reopen(d)
        if d["state"] not in OPEN:
            raise Refused("This discussion has ended or changed. Refresh the task.")
        if action == "stop":
            self._end(d, "stopped", "Stopped. A turn already sent may still finish.")
            return self.view(task)
        self._check(d)
        if d.get("finishing"):
            raise Refused("A final summary has already been requested.")
        if action == "auto_end":
            if d["rounds"] or type(body.get("enabled")) is not bool:
                raise Refused("Choose a host setting for an open discussion.")
            d["auto_end"] = body["enabled"]
            if not d["auto_end"]:
                d.pop("decision_step", None)
        elif action == "summarize":
            phase, following = self._progress(d)
            if d["state"] == "paused":
                d.update(since=time.time(), detail="")
            d.update(state="active", finishing=True)
            if not d.get("marker"):
                self._queue_summary(d)
            elif phase != "summary" or following:
                # Reuse an in-flight final summary only if it includes all accepted input.
                d["finish_after"] = phase
        elif action == "message" and d["state"] in ("active", "paused"):
            if d.get("closing") and d.get("marker"):
                raise Refused("The last summary has already been sent. Start a new discussion.")
            text = body.get("text", "")
            if files and isinstance(text, str) and not text.strip():
                text = "请查看附件。"
            text = _safe(_plain(text, 2000))
            unseen = d["messages"][d.get("shared", 0):]
            if not text or sum(len(m["text"]) + 80 for m in unseen
                               if m["author"] == "user" and not m.get("context")) + len(text) > 5000:
                raise Refused("Keep the next contribution short or wait for another speaker.")
            if files and any(len(self._pending_files(d, mid)) + len(files) > 12 for mid in d["order"]):
                raise Refused("Wait for the other speakers to receive the previous files.")
            item = {"author": "user", "text": text, "round": d["round"], "ts": int(time.time())}
            if files:
                item["attachments"] = files
            d["messages"].append(item)
            if d.pop("awaiting_user", False):
                d.update(state="active", detail="", since=time.time())
        elif action == "pause" and d["state"] == "active":
            self.receipts.pop(d["id"], None)
            d.pop("decision_step", None)
            d.update(state="paused", detail="Paused after the current turn." if d.get("marker") else "Paused.")
        elif action == "resume" and d["state"] == "paused":
            if d.get("awaiting_user") and not d["rounds"]:
                raise Refused("Add a point to continue, or request a summary.")
            d.pop("awaiting_user", None)
            if d.get("marker"):
                d["recovering"] = True
            d.update(state="active", detail="", since=time.time())
        else:
            raise Refused("This action is unavailable in the current discussion.")
        self._save(d)
        return self.view(task)

    async def _start(self, tid, host, selected, invite, topic, rounds, *, source="", allow_start=True,
                     origin=None, opening=False, auto_end=True, files=None):
        task = self._task(tid)
        prior = self.current.get(tid)
        if source and self._belongs(prior, task) and prior.get("source") == source:
            return self.view(task)
        if tid in self.starting or self._belongs(prior, task) and prior["state"] in OPEN:
            raise Refused("There is already a discussion on this task.")
        if type(auto_end) is not bool:
            raise ValueError("Choose whether the host may end the discussion.")
        if (not isinstance(selected, list) or not 1 <= len(selected) <= 6 or not all(isinstance(x, str) for x in selected)
                or len(set(selected)) != len(selected) or host not in selected or not isinstance(host, str)
                or type(rounds) is not int or rounds < 0 or invite not in ("", "agy", "codex", "claude")):
            raise ValueError("Choose a host and up to six distinct members. Use a non-negative integer for rounds or omit it.")
        topic = _safe(_plain(topic, 1200)).replace("\n", " ")
        if not topic:
            raise ValueError("Enter a discussion topic.")
        self.starting.add(tid)
        try:
            roster = await self.chats.participants(tid)
            by_id = {p["id"]: p for p in roster}
            if any(i not in by_id for i in selected):
                raise Refused("One or more members have left the task.")
            rows = [await self._member(task, by_id[i]) for i in selected]
            if origin and _identity(origin) != _identity(next(m for m in rows if m["id"] == host)):
                raise Refused("The originating chat has changed.")
            if invite and not any(self._match(m, invite) and m["id"] != host for m in rows):
                if len(rows) == 6:
                    raise Refused("Choose up to six members.")
                existing = [m for m in roster if self._match(m, invite) and m["id"] != host]
                priority = ("idle", "busy", "reserved", "attention", "starting")
                candidates = [m for m in existing if m.get("node") == "mac" and m.get("kind") == "tmux"
                              and not m.get("isolation_id") and m.get("readable", True)
                              and m.get("state") in priority]
                if candidates:
                    guest = min(candidates, key=lambda m: priority.index(m["state"]))
                elif existing:
                    raise Refused("An existing member is isolated or unavailable. Choose a verified chat.")
                else:
                    calls = self.hub.calls
                    other = len(self.starting) - 1 + sum(d["state"] == "active" for d in self.current.values())
                    calls.check_capacity(extra=other)
                    if calls.max_depth < 1:
                        raise Refused("Starting a discussion guest requires max_depth of at least 1.")
                    if not allow_start:
                        raise Refused("Starting a new member requires start permission.")
                    if not self._belongs({"task": tid, "born": task.get("created"), "project": task.get("project")},
                                         self._task(tid)):
                        raise Refused("The task changed before invitation.")
                    for row in rows:
                        self.relay._check_owner(self.hub.tasks.get(tid), row)
                    launch = await self.chats.start(tid, "mac", invite, text="")
                    guest = launch["participant"]
                rows.append(await self._member(self._task(tid), guest))
            if len({row["binding"] for row in rows}) != len(rows):
                raise Refused("Choose distinct conversations.")
            order = [row["id"] for row in rows if row["id"] != host] + [host]
            d = dict(id="d" + secrets.token_hex(6), task=tid, born=task.get("created"), project=task.get("project"),
                     state="active", topic=topic, source=source, host=host, members=rows, rounds=rounds, round=1,
                     order=order, speaker=host if opening else order[0], opening=opening, messages=[], detail="",
                     step=0, auto_end=auto_end and not rounds, since=time.time())
            if files:
                d["attachments"] = files
            latest = self._check(d)
            if self._belongs(prior, latest):
                d["past"] = self.history.archive(prior, latest)
            self.current[tid] = d
            try:
                self._save(d)
            except OSError:
                if prior:
                    self.current[tid] = prior
                else:
                    self.current.pop(tid, None)
                raise
            return self.view(latest)
        finally:
            self.starting.discard(tid)

    def _sync_members(self, d):
        # Only the pane may change. Recheck the conversation, task link and isolation.
        task = self._task(d["task"])
        stored = {r["id"]: r for r in self.chats._stored(task)}
        for row in d["members"]:
            now = stored.get(row["id"])
            if now and row["session"] in _previous_sessions(now):
                row["session"] = now["session"]
        return self._check(d)

    async def _reopen(self, prior):
        tid = prior["task"]
        if tid in self.starting:
            raise Refused("A discussion is already starting.")
        self.starting.add(tid)
        try:
            d = dict(prior, members=[dict(row) for row in prior["members"]], messages=list(prior["messages"]))
            point = _checkpoint(d)
            task = self._sync_members(d)
            idle = getattr(self.hub, "idle_sessions", None)
            for row in d["members"]:
                if idle and idle.sleeping(task, row):
                    await self.chats.resume(tid, row["id"])
                    task = self._sync_members(d)
            if self.current.get(tid) is not prior:
                raise Refused("The discussion changed before it could resume.")
            if d["state"] == "finished":
                d.update(round=d["round"] + 1, opening=False)
                if d["rounds"]:
                    d["rounds"] = d["round"]
                d.pop("closing", None)
            for key in ("checkpoint", "retry", "first_attempt", "recovering"):
                d.pop(key, None)
            d.update(point)
            if d.get("marker"):
                d["recovering"] = True
            d.update(state="active", detail="", since=time.time())
            self.current[tid] = d
            try:
                self._save(d)
            except OSError:
                self.current[tid] = prior
                raise
            return self.view(task)
        finally:
            self.starting.discard(tid)

    def _end(self, d, state, detail=""):
        self.observed.pop(d["id"], None)
        self.receipts.pop(d["id"], None)
        if state in ("blocked", "stopped"):
            keys = ("speaker", "marker", "finishing", "finish_after", "decision_step")
            d["checkpoint"] = {k: d[k] for k in keys if k in d}
        d.pop("recovering", None)
        for key in ("marker", "finishing", "finish_after", "awaiting_user", "decision_step"):
            d.pop(key, None)
        d.update(state=state, detail=detail, speaker="")
        self._save(d)

    @staticmethod
    def _queue_summary(d):
        for key in ("awaiting_user", "finish_after", "retry", "first_attempt"):
            d.pop(key, None)
        d.update(opening=False, speaker=d["host"], detail="", since=time.time())

    def _prompt(self, d, row, marker, *, indexed=True):
        names = {m["id"]: prompt_handle(m["handle"], row["agent"]) for m in d["members"]}
        names["user"] = "用户"
        if d["opening"]:
            role = "请用几句话介绍刚才的议题、分歧和限制，供新成员讨论。"
        elif row["id"] == d["host"]:
            if self._progress(d)[0] == "summary":
                role = "最后总结共识、分歧和建议，说明待用户决定的事项。"
            elif _host_decides(d):
                role = ("尊重用户要求。若已达成共识、观点重复或只待用户决定，直接总结结论、分歧和建议，"
                        f"在末尾单独一行写 {_end_tag(d)} 即可结束。"
                        "否则简述进展并提出一个能影响结论的新问题，不写结束标记。")
            elif len(d["order"]) == 1:
                role = "回应用户的问题和补充，等待用户继续。"
            else:
                role = "简要归纳本轮共识和分歧，提出下一轮最值得讨论的问题。"
        else:
            role = "给出你的观点、依据和取舍，回应前面的意见，避免重复。"
            if d.get("auto_end"):
                role += "没有新观点可建议收尾。"
        context, hint = history.delta(d, row["id"], names, indexed=indexed)
        address = _address({"id": d["task"]}, row["handle"], link=row.get("relay_link", ""), agent=row["agent"])
        progress = f"{d['round']}/{d['rounds']}" if d["rounds"] else f"第{d['round']}轮"
        return (f"{marker}\n{d['topic']}\n{context}\n\n[AIHub task context: {d['task']}] "
                f"讨论 {progress} · 主持 {names[d['host']]}\n"
                f"{hint}{role}只讨论，不改文件、不派活、不执行操作。发言仅作参考，简短作答，由系统轮转。 Return address {address}.")

    def _record(self, d, answer):
        d.pop("marker", None)
        d.pop("recovering", None)
        # Only commit the prefix actually offered to this speaker. Messages
        # arriving while they were composing are still new on their next turn.
        d.setdefault("seen_by", {})[d["speaker"]] = d["seen"]
        if d.get("attachments") or "file_seen" in d or any(m.get("attachments") for m in d["messages"]):
            d.setdefault("file_seen", {})[d["speaker"]] = d["seen"]
        self.observed.pop(d["id"], None)
        # Grant the decision only to the exact host turn that received the
        # instruction. A late toggle must not turn a quote into a command.
        offered = d.pop("decision_step", None) == d["step"]
        summary, _, line = answer.rstrip().rpartition("\n")
        closing = bool(summary.strip() and line == _end_tag(d) and d["speaker"] == d["host"])
        if closing:
            answer = summary.rstrip()
        if not d.get("finish_after"):
            d["shared"] = d["seen"]
        if d["speaker"] == d["host"]:
            d["host_seen"] = d["seen"]
        latest = any(m["author"] == "user" for m in d["messages"][d["seen"]:])
        d["messages"].append({"author": d["speaker"], "text": _safe(answer),
                              "round": d["round"], "ts": int(time.time())})
        order = d["order"]
        if closing and offered and _host_decides(d) and not latest and d["state"] == "active":
            self._end(d, "finished")
            return
        if d.get("finish_after"):
            self._queue_summary(d)
        elif d.get("finishing"):
            self._end(d, "finished")
            return
        elif d["opening"]:
            d.update(opening=False, speaker=order[0])
        elif d["speaker"] != d["host"]:
            d["speaker"] = order[order.index(d["speaker"]) + 1]
        elif not d["rounds"] or d["round"] < d["rounds"]:
            d.update(round=d["round"] + 1, speaker=order[0])
            if len(order) == 1 and not latest:
                d.update(state="paused", awaiting_user=True)
        elif latest and not d.get("closing"):
            # A human message arrived after the last summary had already been submitted.
            d["closing"] = True
        else:
            self._end(d, "finished")
            return
        d.update(detail="Paused." if d["state"] == "paused" else "", since=time.time())
        if d.get("awaiting_user"):
            d["detail"] = ("Add your response to continue, or resume for a summary." if d["rounds"]
                           else "Add a point to continue or ask the host to summarize.")
        self._save(d)

    def _waiting(self, d, detail):
        if d["detail"] != detail:
            d["detail"] = detail
            self._save(d)

    async def _send(self, d, row, conn):
        options = {}
        files = self._pending_files(d, row["id"])
        if files:
            if conn.info.get("discussion_files") is not True:
                self._end(d, "blocked", "Reconnect the local node to share files, then resume.")
                return
            options["files"] = [dict(f, url="/fs/" + f["rel"]) for f in files]
        d["step"] += 1
        marker = _marker(d, row)
        indexed = bool((conn.info.get("mcp_tools") or {}).get(row["agent"]))
        try:
            prompt = self._prompt(d, row, marker, indexed=indexed)
        except history.NeedsMCP as exc:
            d["step"] -= 1
            self._end(d, "blocked", str(exc))
            return
        if _host_decides(d):
            d["decision_step"] = d["step"]
        key = row["node"], row["session"]
        d.update(marker=marker, seen=len(d["messages"]), detail="", since=time.time())
        # Journal the turn before pasting. On interruption, look for the exact native marker;
        # a timeout or lost response must never trigger a second paste.
        self._save(d)
        self.chats._sending[key] = d["task"]
        try:
            result = await conn.call("relay_send", session=row["session"], conversation=row["binding"],
                                     text=prompt, timeout=40, **options)
        except Exception:
            result = {}
        finally:
            self.chats._sending.pop(key, None)
        if d.get("marker") != marker or d["state"] not in OPEN:
            return
        result = result if isinstance(result, dict) else {}
        if result.get("delivery") == "not_attempted" and not result.get("delivery_id"):
            d.pop("marker")
            d.pop("decision_step", None)
            if d.get("finish_after"):
                self._queue_summary(d)
                self._save(d)
                return
            d["since"] = d.setdefault("first_attempt", d["since"])
            d["retry"] = time.time() + 8
            d["detail"] = "Waiting for a clear input line."
            self._save(d)
        elif result.get("ok") is not True:
            ident = result.get("delivery_id")
            if (d["state"] == "active" and row["agent"] == "agy" and result.get("delivery") == "unknown"
                    and conn.info.get("delivery_receipts") is True and isinstance(ident, str)
                    and re.fullmatch("[0-9a-f]{32}", ident)):
                self.receipts[d["id"]] = (marker, conn, ident)
                self._waiting(d, "Checking the original Gemini draft. Do not resend.")
            else:
                self._waiting(d, "Submission unconfirmed. Check the terminal before intervening.")

    def _reserved(self, task, row):
        return (self.relay._reserved(row) or self.hub.runner.phase_for(task) or any(
            x["status"] in ACTIVE and row["binding"] in (x["sender"]["binding"], x["recipient"]["binding"])
            for x in self.relay.items))

    async def _recover(self, d, task, row, conn, state, page):
        # One check per ticket, even on timeout. The node revalidates the PID,
        # transcript and complete draft twice. A populated Gemini prompt can
        # report "starting" because its idle shortcut hint disappears.
        ticket = self.receipts.pop(d["id"], None)
        if not ticket or d["state"] != "active":
            return
        marker, original, ident = ticket
        if marker != d.get("marker"):
            return
        result = None
        if (original is conn and state in ("idle", "starting") and page.get("state") in ("idle", "starting")
                and not self._reserved(task, row)):
            key = row["node"], row["session"]
            self.chats._sending[key] = d["task"]
            try:
                result = await conn.call("check_delivery", delivery_id=ident, recover=True, timeout=15)
            except (HTTPException, OSError, TimeoutError, ValueError, RuntimeError):
                pass
            finally:
                self.chats._sending.pop(key, None)
        if (self.current.get(d["task"]) is d and d.get("marker") == marker and d["state"] == "active"):
            confirmed = (isinstance(result, dict) and result.get("delivery_id") == ident
                         and result.get("ok") is True and result.get("delivery") == "delivered")
            self._waiting(d, "" if confirmed else "Submission unconfirmed. Check Gemini’s terminal before intervening.")

    async def _advance(self, d):
        self._check(d)
        if time.time() - d["since"] > TTL:
            self._end(d, "blocked", "Timed out waiting for a verified turn. Check the terminal.")
            return
        row = next(m for m in d["members"] if m["id"] == d["speaker"])
        # The hub starts before the local node reconnects. Preserve the existing marker.
        node = self.hub.nodes.get(row["node"])
        if not node or node.ws.closed:
            return
        try:
            conn, state, page = await self.relay._read(row)
        except (TaskChatConflict, Refused) as exc:
            if row["id"] != d["speaker"]:
                return  # The user requested a summary while this conversation was being read.
            if isinstance(exc, Refused):
                raise
            if node.ws.closed or self.hub.nodes.get(row["node"]) is not node:
                return
            # The task can have a pinned ID before the CLI publishes a readable first turn.
            started = row.get("started", 0)
            if (not d.get("marker") and isinstance(started, (float, int))
                    and 0 <= time.time() - started < STARTING_SECONDS and d["state"] == "active"):
                self._waiting(d, "Waiting for the new agent to finish starting.")
                return
            raise
        if (self.current.get(d["task"]) is not d or d["state"] not in OPEN or row["id"] != d["speaker"]
                or conn is not self.hub.nodes.get(row["node"])):
            return
        task = self._check(d)
        if marker := d.get("marker"):
            question, answer, moved = _exchange_turn(page, marker, row["agent"])
            if d.get("recovering") and not answer:
                if not question:
                    self._waiting(d, "Submission unconfirmed. Check the original terminal before continuing.")
                    return
                if state != "idle" or page.get("state") != "idle" or self._reserved(task, row):
                    self._waiting(d, "Waiting for the interrupted speaker to finish.")
                    return
                if not moved and self.observed.get(d["id"]) != marker:
                    # A final answer can reach the log one poll after the terminal becomes idle.
                    self.observed[d["id"]] = marker
                    return
                self.observed.pop(d["id"], None)
                if moved:
                    extra = _interruption(d, row, page.get("messages", []), self._split_uploads)
                    d["messages"].extend(extra)
                    if extra and len(d["members"]) > 1:
                        # Give every member a turn with the new material before the host may auto-close.
                        d["share_through"] = d["round"]
                for key in ("recovering", "marker", "decision_step"):
                    d.pop(key, None)
                if d.get("finish_after"):
                    self._queue_summary(d)
                d.update(detail="", since=time.time())
                self._save(d)
                return
            if question:
                self.receipts.pop(d["id"], None)
                if d["state"] == "active" and d["detail"]:
                    self._waiting(d, "")
            else:
                await self._recover(d, task, row, conn, state, page)
            if not answer:
                self.observed.pop(d["id"], None)
                if moved:
                    self._end(d, "blocked", "The chat moved on before a final answer could be verified.")
                return
            stamp = _digest(answer)
            if self.observed.get(d["id"]) != stamp:
                self.observed[d["id"]] = stamp
                return
            d.pop("first_attempt", None)
            self._record(d, answer)
            return
        if d["state"] != "active" or d.get("retry", 0) > time.time():
            return
        if state != "idle" or page.get("state") != "idle" or self._reserved(task, row):
            self._waiting(d, "Waiting for the speaker to become available.")
            return
        await self._send(d, row, conn)

    async def _poll(self):
        async def advance(d):
            if d["id"] in self.advancing:
                return
            self.advancing.add(d["id"])
            try:
                await self._advance(d)
            except (Refused, TaskChatConflict, ValueError, FileNotFoundError):
                if d["state"] in OPEN:
                    self._end(d, "blocked", "Task sharing or a member's original conversation changed.")
            except (HTTPException, OSError, TimeoutError):
                pass  # Only a read or a persisted, already-marked send can be in progress.
            except Exception:
                LOG.exception("Could not check discussion %s", d["id"])
                if d["state"] in OPEN:
                    self._end(d, "blocked", "Could not verify this discussion turn.")
            finally:
                self.advancing.discard(d["id"])
        await asyncio.gather(*(advance(d) for d in list(self.current.values()) if d["state"] == "active"))

    async def _worker(self):
        while True:
            self.wake.clear()
            await self._poll()
            try:
                timeout = 2 if any(d["state"] == "active" for d in self.current.values()) else None
                await asyncio.wait_for(self.wake.wait(), timeout)
            except TimeoutError:
                pass

    async def run(self, app):
        worker = asyncio.create_task(self._worker())
        try:
            yield
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
