"""Run a task on an agent and decide completion from evidence, not from the agent's claim.

1. Run: the chosen agent gets the task, the machine it is on, the acceptance criteria and a required
   result block (done | blocked | failed + evidence). Its claim is recorded as `result`.
2. Self-check: the same agent reports evidence for each numbered acceptance criterion.
   A done result and complete passing evidence move the task to Done.
3. Verify remains a separate, explicitly requested independent check.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from dataclasses import dataclass

from aiohttp.web import HTTPBadGateway, HTTPException

from . import tasks as T, task_status
from .calls import Refused

log = logging.getLogger("aihub.runner")
RESULT_RE = re.compile(
    r"^[ \t]*(?:\*\*)?AIHUB-RESULT:(?:\*\*)?[ \t]*(?:\*\*)?"
    r"(done|blocked|failed)(?:\*\*)?[ \t]*\r?$", re.I | re.M,
)
HUMAN_ACTION_RE = re.compile(
    r"^AIHUB-RESULT:[ \t]*waiting_user[ \t]*\r?\n"
    r"kind:[ \t]*(manual|administrator)[ \t]*\r?\n"
    r"action:[ \t]*(\S[^\r\n]*)\r?\n"
    r"verify:[ \t]*(\S[^\r\n]*)\s*\Z", re.I | re.M,
)
VERDICT_RE = re.compile(
    r"^[ \t]*(?:[-*][ \t]+)?(?:\*\*)?(PASS|FAIL|UNKNOWN)(?:\*\*)?"
    r"[ \t]*::[ \t]*([0-9]+)[ \t]*::[ \t]*(.*)$", re.I,
)
DONE_WHEN_HEADING = "## Done when"
OS_NAME = {"macos": "macOS", "windows": "Windows", "linux": "Linux"}
CHAT_LOADING = {"starting", "waiting", "attention"}
CHAT_POLL_SECONDS = 1.5


class PreviewChanged(ValueError):
    """The server-generated message or destination no longer matches the preview."""


class ContinuationPending(ValueError):
    """The requested continuation is not ready to be updated."""


class AssignmentConflict(ValueError):
    """The task's assignment or the selected agent session changed."""


@dataclass
class ChatLoad:
    id: str
    node: str
    conversation: str
    expected: tuple[str, str, str]
    state: str = "starting"
    detail: str = "Checking the selected chat."
    job: asyncio.Task | None = None

    def public(self) -> dict:
        return {"id": self.id, "node": self.node, "conversation": self.conversation,
                "state": self.state, "detail": self.detail}


@dataclass
class ChatOpen:
    job: asyncio.Task
    confirmed: bool = False


def _run_error_detail(error: Exception) -> str:
    if isinstance(error, HTTPBadGateway) and error.content_type == "application/json":
        try:
            payload = json.loads(error.text or "")
        except (ValueError, RecursionError):
            return str(error)
        detail = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(detail, str):
            printable = "".join(char if char.isprintable() else " " for char in detail[:1000])
            return " ".join(printable.split())[:300].rstrip() or str(error)
    return str(error)


def _parse_verdicts(reply: str, numbers: set[int]) -> tuple[dict[int, tuple[str, str]], bool]:
    """Return only uniquely numbered, supported verdicts with nonblank evidence."""
    verdicts = {}
    seen = set()
    invalid = False
    for line in reply.splitlines():
        match = VERDICT_RE.fullmatch(line)
        if not match:
            continue
        verdict, number, evidence = match.groups()
        key = int(number) if len(number) <= 9 else 0
        if key not in numbers or key in seen:
            verdicts.pop(key, None)
            invalid = True
            continue
        seen.add(key)
        if not evidence.strip():
            invalid = True
            continue
        verdicts[key] = ({"PASS": "pass", "FAIL": "fail", "UNKNOWN": ""}[verdict.upper()], evidence.strip()[:400])
    return verdicts, invalid


class Runner:
    def __init__(self, hub, cfg: dict):
        self.hub = hub
        t = cfg.get("tasks") or {}
        self.run_timeout = int(t.get("run_timeout", 4 * 3600))
        self.verify_timeout = int(t.get("verify_timeout", 900))
        self.phase: dict[str, str] = {}       # task id -> "running" | "verifying"
        self.jobs: set[asyncio.Task] = set()
        self.chat_loads: dict[str, ChatLoad] = {}
        self.chat_opens: dict[tuple[str, str], ChatOpen] = {}

    # ---- helpers ----------------------------------------------------------------
    def _bg(self, coro):
        job = asyncio.create_task(coro)
        self.jobs.add(job)
        job.add_done_callback(self.jobs.discard)
        return job

    def where(self, node: str) -> str:
        info = self.hub.node(node).info
        return f'machine "{node}" ({OS_NAME.get(info.get("os"), info.get("os"))}, hostname {info.get("hostname")})'

    def phase_for(self, task: dict) -> str:
        return self.phase.get(task["id"]) or (task.get("human_action") or {}).get("state", "")

    def _require_idle_task(self, tid: str) -> dict:
        task = self.hub.tasks.get(tid)
        if phase := self.phase_for(task):
            raise ValueError(f"{tid} is already {phase.replace('_', ' ')}")
        return task

    @staticmethod
    def assignment(task: dict) -> tuple[str, str, str]:
        return (task["assignee_node"], task["assignee_session"], task["assignee_conversation"])

    def require_assignment_change(self, tid: str, expected: tuple[str, ...] | None = None,
                                  *, load: ChatLoad | None = None) -> dict:
        task = self.hub.tasks.get(tid)
        if task.get("human_action"):
            raise ContinuationPending("This task has an outstanding action in its original session.")
        own_load = load is not None and self.chat_loads.get(tid) is load and load.state in CHAT_LOADING
        if (phase := self.phase_for(task)) and not (phase == "loading_chat" and own_load):
            raise AssignmentConflict(f"{tid} is already {phase.replace('_', ' ')}.")
        if expected is not None and self.assignment(task)[:len(expected)] != expected:
            raise AssignmentConflict("The task's assigned session changed. Refresh the task and choose again.")
        return task

    def reassign(self, tid: str, node: str, session: str, agent: str, expected: tuple[str, str, str],
                 *, conversation: str = "", title: str = "", load: ChatLoad | None = None) -> dict:
        task = self.require_assignment_change(tid, expected, load=load)
        if not conversation and (node, session) == expected[:2]:
            return task
        target = (node, session, conversation)
        if target == expected and title == task["assignee_title"]:
            return task
        task.update({"assignee": agent, "assignee_node": node, "assignee_session": session,
                     "assignee_conversation": conversation, "assignee_title": title})
        if target != expected:
            event = (f"Assigned chat: {title or conversation} on {node}" if conversation
                     else f"Assigned session: {agent} on {node} ({session})")
            task["activity"].append({"ts": T.now(), "kind": "event", "text": event})
        return self.hub.tasks.save(task)

    def bound_conversation(self, task: dict, node: str, session: str) -> str:
        assigned_node, assigned_session, conversation = self.assignment(task)
        return conversation if session and (node, session) == (assigned_node, assigned_session) else ""

    def conversation_reserved(self, node: str, session: str, conversation: str, *, call_id: str | None = None) -> bool:
        return self.paused_target(node, session, conversation=conversation) or any(
            cid != call_id and call.target == (node, session) for cid, call in self.hub.calls.active.items()
        )

    async def require_conversation_pane(self, node: str, session: str, conversation: str,
                                        *, call_id: str | None = None) -> None:
        target = await self.hub.resolve_conversation(node, conversation)
        if target["session"] != session:
            raise AssignmentConflict("The assigned chat is no longer confirmed in this terminal. Open it from Task Detail.")
        if not target["ready"] or self.conversation_reserved(node, session, conversation, call_id=call_id):
            raise AssignmentConflict("The assigned chat is waiting for input or another execution to finish.")

    def conversation_load_for(self, task: dict) -> dict | None:
        load = self.chat_loads.get(task["id"])
        return load.public() if load is not None and load.expected == self.assignment(task) else None

    def start_conversation_load(self, tid: str, node: str, conversation: str, expected: tuple[str, str, str]) -> dict:
        task = self.require_assignment_change(tid, expected)
        load = ChatLoad(uuid.uuid4().hex, node, conversation, expected)
        self.chat_loads[tid] = load
        self.phase[tid] = "loading_chat"
        load.job = self._bg(self._load_conversation(tid, load))
        return task

    def cancel_conversation_load(self, tid: str, operation_id: str) -> dict:
        task = self.hub.tasks.get(tid)
        load = self.chat_loads.get(tid)
        if load is None or load.id != operation_id or load.state not in CHAT_LOADING:
            raise AssignmentConflict("This chat's loading operation is no longer waiting.")
        load.state, load.detail = "cancelled", "Stopped waiting for the chat."
        if self.phase.get(tid) == "loading_chat":
            self.phase.pop(tid)
        if load.job is not None:
            load.job.cancel()
        return task

    async def _open_conversation_once(self, key: tuple[str, str]) -> dict:
        opening = self.chat_opens.get(key)
        if opening is None:
            opening = ChatOpen(self._bg(self.hub.resolve_conversation(*key, resume=True)))
            # Cancelling a task's wait cannot cancel a launch shared by another task.
            opening.job.add_done_callback(lambda _: self._settle_chat_open(key))
            self.chat_opens[key] = opening
        return await asyncio.shield(opening.job)

    def _settle_chat_open(self, key: tuple[str, str], *, running: bool = False) -> None:
        opening = self.chat_opens.get(key)
        if opening is None:
            return
        opening.confirmed |= running
        if not opening.job.done():
            return
        if not opening.job.cancelled() and opening.job.exception() is None:
            opening.confirmed |= opening.job.result()["running"]
        if opening.confirmed and not any(
            (other.node, other.conversation) == key and other.state in CHAT_LOADING
            for other in self.chat_loads.values()
        ):
            self.chat_opens.pop(key, None)

    async def _load_conversation(self, tid: str, load: ChatLoad) -> None:
        key = (load.node, load.conversation)
        opened = seen_running = False
        try:
            target = await self.hub.resolve_conversation(*key)
            while True:
                session = target["session"]
                title = " ".join(target["title"].splitlines()).strip()
                task = self.reassign(tid, load.node, session, target["agent"], load.expected,
                                     conversation=load.conversation, title=title, load=load)
                load.expected = self.assignment(task)
                if target["running"]:
                    seen_running = True
                    self._settle_chat_open(key, running=True)
                    reserved = self.conversation_reserved(load.node, session, load.conversation)
                    if target["ready"] and not reserved:
                        load.state, load.detail = "ready", ""
                        return
                    if target["state"] == "attention":
                        load.state, load.detail = "attention", "The chat needs input in its terminal."
                    elif target["state"] in {"starting", "idle"} and not target["ready"]:
                        load.state, load.detail = "starting", "Waiting for the chat prompt to be verified."
                    else:
                        load.state, load.detail = "waiting", "Waiting for the current execution to finish."
                elif target["state"] == "absent" and self.paused_target(
                    load.node, "", conversation=load.conversation
                ):
                    load.state, load.detail = "waiting", "This chat is reserved for an existing paused task."
                elif target["state"] == "absent" and not opened and not seen_running and target["resumable"]:
                    load.state, load.detail = "starting", "Opening the selected chat."
                    opened = True
                    target = await self._open_conversation_once(key)
                    continue
                elif opened:
                    load.state, load.detail = "unknown", "The opened chat could not be confirmed. Check its terminal."
                    return
                else:
                    load.state, load.detail = "failed", "The selected chat has no available terminal."
                    return
                await asyncio.sleep(CHAT_POLL_SECONDS)
                target = await self.hub.resolve_conversation(*key)
        except (ValueError, HTTPException, OSError) as error:
            load.state = "unknown" if opened else "failed"
            load.detail = _run_error_detail(error)
        finally:
            if self.chat_loads.get(tid) is load and self.phase.get(tid) == "loading_chat":
                self.phase.pop(tid)
            self._settle_chat_open(key)

    def paused_target(self, node: str, session: str, *, conversation: str = "") -> bool:
        return any(request.get("node") == node and
                   (bool(session and request.get("session") == session)
                    or bool(conversation and task["assignee_conversation"] == conversation))
                   for task in self.hub.tasks.all() if (request := task.get("human_action")))

    @staticmethod
    def criteria(t: dict) -> list[str]:
        return [a["text"] for a in t.get("acceptance", [])] or [f"The task \"{t['title']}\" is actually complete as described"]

    @staticmethod
    def _numbered_criteria(criteria: list[str] | tuple[str, ...]) -> list[str]:
        return [f"{i}. {criterion}" for i, criterion in enumerate(criteria, 1)]

    @classmethod
    def _has_original_criteria(cls, message: str, criteria: tuple[str, ...]) -> bool:
        original = "\n".join(cls._numbered_criteria(criteria))
        lines = message.splitlines()
        original_lines = original.splitlines()
        size = len(original_lines)
        starts = [i for i in range(len(lines) - size + 1) if lines[i:i + size] == original_lines]
        if len(starts) != 1:
            return False
        start = starts[0]
        neighbors = (lines[start - 1] if start else "", lines[start + size] if start + size < len(lines) else "")
        return all(not re.match(r"^[ \t]*[0-9]+\.[ \t]+", line) for line in neighbors)

    @staticmethod
    def _paused_criteria(request: dict) -> tuple[str, ...] | None:
        criteria = request.get("criteria")
        return tuple(criteria) if isinstance(criteria, list) and criteria and all(isinstance(c, str) for c in criteria) else None

    @staticmethod
    def review_feedback(t: dict) -> str:
        if t["status"] == "done":
            return ""
        if t.get("review_feedback"):
            return t["review_feedback"]
        note = t.get("result_note") or ""
        if t.get("result") in {"blocked", "failed"} and not note.startswith("could not run:"):
            return note
        return ""

    def request_changes(self, tid: str, reason: str) -> dict:
        task = self._require_idle_task(tid)
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Describe what needs to change.")
        if task["status"] not in {"review", "done"}:
            raise ValueError("Request changes on a task in Review or Done.")
        changes = {"status": "in_progress", "review_feedback": reason, "comment": reason}
        if task["status"] == "done":
            changes.update(result="", result_note="", verified="", acceptance_source="",
                           acceptance=[{"text": item["text"]} for item in task["acceptance"]])
        return self.hub.tasks.update(tid, changes)

    # ---- run ----------------------------------------------------------------------
    async def _prepare_run(self, tid: str, node: str, session: str, preset: str, note: str) -> tuple[dict, str, str | None]:
        t = self._require_idle_task(tid)
        if t["assignee_conversation"] and not session and not preset:
            raise AssignmentConflict("Open the assigned chat from Task Detail before running it.")
        if session:
            expected = self.assignment(t)
            if self.paused_target(node, session):
                raise ValueError("This session is reserved for another paused task.")
            if conversation := self.bound_conversation(t, node, session):
                await self.require_conversation_pane(node, session, conversation)
            else:
                st = (await self.hub.read(node, session)).get("state")
                if st in ("busy", "attention"):
                    raise ValueError("that agent is busy; pick an idle one or start a new one")
            t = self.require_assignment_change(tid, expected)
        info = self.hub.node(node).info
        task_path = self.hub.from_rel(node, t["rel"])
        proj = self.hub.from_rel(node, f"projects/{t['project']}") if t.get("project") else None
        crit = self.criteria(t)
        lines = [f"Please work on task {tid}: {t['title']}.", note or "",
                 f"You are running on {self.where(node)}.",
                 "", DONE_WHEN_HEADING, *self._numbered_criteria(crit),
                 "", "Choose your own approach to achieve these outcomes. Follow any explicit task constraints and requested changes."]
        if task_path and not session.startswith("gui:"):
            lines.append(f"The task file is {task_path} (shared AIHub workspace). Read it first."
                         + (f" The project folder is {proj}." if proj else ""))
            lines.append("Tick checklist steps in that file and add short lines under '## Activity' "
                         "(format '- YYYY-MM-DD HH:MM · agent · text') as you go. Leave '## Acceptance' and 'status' alone.")
        else:
            if t.get("project"):
                lines.append(f"The project is {t['project']}.")
            if t.get("description"):
                lines += ["", t["description"]]
            if t.get("checklist"):
                lines += ["", "## Checklist"]
                lines += [f"- [{'x' if c['done'] else ' '}] {c['text']}" for c in t["checklist"]]
        if feedback := self.review_feedback(t):
            lines += ["", "Changes requested before the next review", feedback]
        lines += ["", task_status.note(t, info),
                  "", "Check each numbered outcome yourself and report what you observed. Report blocked if the "
                  "environment cannot support the task. Report done when every outcome has been confirmed.",
                  "", "If a person must act or use administrator permissions, stop before that step and end your final reply with:",
                  "AIHUB-RESULT: waiting_user",
                  "kind: manual | administrator",
                  "action: <one line describing exactly what the person needs to do on this machine>",
                  "verify: <one line describing how you will check it after they finish>",
                  "Use one kind. Keep passwords and credentials out of the report. AIHub will continue this session after the person confirms.",
                  "", "Otherwise, end your final message with:",
                  "AIHUB-RESULT: done | blocked | failed", "reason: <one line>",
                  "Then give one verdict per listed criterion, using the original numbers and concrete evidence:",
                  "PASS :: <number> :: <what you checked and saw>",
                  "FAIL :: <number> :: <what failed and how you checked>",
                  "UNKNOWN :: <number> :: <what prevented verification>"]
        prompt = "\n".join(x for x in lines if x is not None)
        cwd = proj if t.get("project") else (info.get("workspace") or "")
        return t, prompt, cwd

    def _preview(self, task: dict, node: str, session: str, preset: str, cwd: str | None, prompt: str) -> dict:
        header = self.hub.calls.call_header("<assigned on send>")
        current_assignment = self.assignment(task)
        data = json.dumps([current_assignment, node, session, preset, cwd if not session else None, header, prompt])
        return {"header": header, "message": prompt, "revision": hashlib.sha256(data.encode()).hexdigest()}

    async def preview(self, tid: str, node: str, session: str = "", preset: str = "", note: str = "") -> dict:
        task, prompt, cwd = await self._prepare_run(tid, node, session, preset, note)
        return self._preview(task, node, session, preset, cwd, prompt)

    async def start(self, tid: str, node: str, session: str = "", preset: str = "", note: str = "", *,
                    preview_revision: str | None = None, message: str | None = None) -> dict:
        if message is not None and (not isinstance(message, str) or not message.strip()):
            raise ValueError("The outgoing message must contain text.")
        t, prompt, cwd = await self._prepare_run(tid, node, session, preset, note)
        if preview_revision is not None and preview_revision != self._preview(t, node, session, preset, cwd, prompt)["revision"]:
            raise PreviewChanged("Task or target changed. Preview the message again.")
        if session and self.hub.task_chats.reserves(node, session):
            raise AssignmentConflict("Check the pending quick message in Task Detail first.")
        criteria = tuple(self.criteria(t))
        if message is not None:
            prompt = message
            # Honor exact editable content without attributing its verdicts to an omitted or edited list.
            if not self._has_original_criteria(message, criteria):
                criteria = None
        upd = {"status": "in_progress", "assignee_node": node, "assignee_session": session, "result": "",
               "result_note": "", "verified": "", "acceptance_source": "",
               "acceptance": [{"text": c, "state": ""} for c in [a["text"] for a in t.get("acceptance", [])]]}
        if feedback := self.review_feedback(t):
            upd["review_feedback"] = feedback
        conversation = self.bound_conversation(t, node, session)
        clear_conversation = bool(t["assignee_conversation"] and not conversation)
        self.hub.tasks.update(tid, upd, clear_conversation=clear_conversation)
        self.phase[tid] = "running"
        self._bg(self._run(tid, node, session, preset, prompt, cwd, criteria=criteria, conversation=conversation))
        return self.hub.tasks.get(tid)


    async def _run(self, tid, node, session, preset, prompt, cwd, *, criteria, conversation=""):
        try:
            a = {"node": node, "text": prompt, "session": session, "preset": preset, "cwd": cwd}

            async def on_start(sess_id):  # record the assignee as soon as the session exists
                agent = next((x.get("agent") for x in await self.hub.list_sessions(node) if x.get("id") == sess_id), preset)
                self.hub.tasks.update(tid, {"assignee": agent, "assignee_session": sess_id})
                self.hub.tasks.log(tid, f"Running on {agent} at {node}")

            options = {}
            if conversation:  # a task bound to one CLI conversation: it must still be open in that pane
                async def check_ready():
                    await self.require_conversation_pane(node, session, conversation)

                async def on_dispatch(call_id):
                    await self.require_conversation_pane(node, session, conversation, call_id=call_id)
                options = {"check_ready": check_ready, "on_dispatch": on_dispatch}
            res = await self.hub.calls.ask(a, None, max_timeout=self.run_timeout, on_start=on_start,
                                           task_id=tid, **options)
        except Exception as e:
            self.phase.pop(tid, None)
            detail = _run_error_detail(e)
            self.hub.tasks.update(tid, {"result": "failed", "result_note": f"could not run: {detail}"}, human_action=None)
            self.hub.tasks.log(tid, f"Run failed to start: {detail}")
            return
        await self._finish(tid, node, res, criteria)

    def _paused_request(self, tid: str, action_id: str, expected_state: str) -> dict:
        request = self.hub.tasks.get(tid).get("human_action") or {}
        if (self.phase.get(tid) or request.get("state") != expected_state
                or not action_id or request.get("id") != action_id):
            raise ContinuationPending("This task's pending operation has changed. Refresh the task.")
        return request

    def resume(self, tid: str, action_id: str) -> dict:
        request = self._paused_request(tid, action_id, "waiting_user")
        request = {**request, "state": "continuation_uncertain", "resume_id": uuid.uuid4().hex}
        task = self.hub.tasks.update(tid, {"result_note": ""}, human_action=request)
        self.phase[tid] = "running"
        self._bg(self._resume(tid, request))
        return task


    async def _resume(self, tid: str, request: dict) -> None:
        try:
            target = (request["node"], request["session"], request["call_id"])
            if request.get("mode") == "monitor":  # the user answered the agent's own prompt: just keep waiting
                res = await self.hub.calls.monitor_task(*target, self.run_timeout, guidance=request.get("guidance", ""))
            else:
                text = (f"The user confirmed the requested operation for {tid} is complete. "
                        f"Verify the expected outcome now: {request['verify']} "
                        "Then continue from the existing task in this conversation. "
                        "Use the original AIHUB-RESULT format and report a verdict with evidence for each original "
                        "numbered acceptance criterion.")
                res = await self.hub.calls.continue_task(*target, text, self.run_timeout, resume_id=request["resume_id"])
        except Refused as error:
            self.hub.tasks.update(tid, {"result_note": str(error)}, human_action={**request, "state": "waiting_user"})
        except Exception as error:
            log.warning("continuation for %s could not be confirmed: %s", tid, error)
            self._mark_continuation_uncertain(tid)
        else:
            if res["status"] == "done":
                await self._finish(tid, request["node"], res, self._paused_criteria(request))
            elif res["status"] == "needs_input" and request.get("mode") == "monitor":
                self.hub.tasks.update(tid, {"result_note": "The original terminal still needs input."},
                                      human_action={**request, "state": "waiting_user"})
            else:
                self._mark_continuation_uncertain(tid)
        finally:
            self.phase.pop(tid, None)

    def _mark_continuation_uncertain(self, tid: str) -> None:
        self.hub.tasks.update(tid, {"result_note": "The continuation has no confirmed reply yet. Check the original session."})


    async def check_continuation(self, tid: str, action_id: str) -> dict:
        request = self._paused_request(tid, action_id, "continuation_uncertain")
        self.phase[tid] = "checking_continuation"
        try:
            resume_id = request.get("resume_id", "") if request.get("mode") != "monitor" else ""
            res = await self.hub.calls.peek(request["node"], request["session"], request["call_id"], resume_id,
                                            guidance=request.get("guidance", ""))
            if res["status"] != "done":
                raise ContinuationPending("The original session has no confirmed reply to this continuation yet.")
            await self._finish(tid, request["node"], res, self._paused_criteria(request))
            return self.hub.tasks.get(tid)
        finally:
            self.phase.pop(tid, None)

    async def _finish(self, tid: str, node: str, res: dict, criteria: tuple[str, ...] | None) -> None:
        reply = res.get("reply", "")
        waiting = HUMAN_ACTION_RE.search(reply)
        direct_prompt = res["status"] == "needs_input" and res.get("waiting_on_prompt")
        # Either the agent stopped on its own prompt (answer it there, AIHub keeps watching), or it asked for a
        # manual/administrator step in its reply (AIHub sends a continuation once the user confirms).
        if direct_prompt or (res["status"] == "done" and waiting):
            kind, action, verify = waiting.groups() if waiting else (
                "manual",
                "Open the original terminal session and answer its pending prompt.",
                "Check that the original agent continues and reports its result.",
            )
            request = {"id": uuid.uuid4().hex, "state": "waiting_user", "kind": kind.lower(),
                       "action": action.strip(), "verify": verify.strip(), "node": node,
                       "session": res["session"], "call_id": res["call_id"],
                       "mode": "monitor" if direct_prompt else "send"}
            if direct_prompt and res.get("guidance"):
                request["guidance"] = res["guidance"]
            if criteria is not None:
                request["criteria"] = list(criteria)
            self.hub.tasks.update(tid, {"status": "in_progress", "result_note": ""}, human_action=request)
            self.hub.tasks.log(tid, f"Waiting for user action on {node}")
            self.phase.pop(tid, None)
            return
        if res["status"] != "done":
            self.phase.pop(tid, None)
            self.hub.tasks.update(tid, {"result_note": f"agent {res['status'].replace('_', ' ')}; press Verify when it is finished"})
            self.hub.tasks.log(tid, f"Agent {res['status']}: {res.get('note', '')}"[:300])
            return
        matches = list(RESULT_RE.finditer(reply))
        claim = matches[0].group(1).lower() if len(matches) == 1 else ""
        body = reply[matches[0].end():] if claim else ""
        reason_match = re.search(r"^[ \t]*reason:[ \t]*([^\r\n]+)", body, re.I | re.M)
        reason = reason_match.group(1).strip()[:300] if reason_match else ""
        try:
            task = self.hub.tasks.get(tid)
            outcome = self._self_check(task, criteria, claim, reason, body, node)
            self.hub.tasks.update(tid, outcome, human_action=None)
            self.hub.tasks.log(tid, f"Agent reported {claim or 'no result'}" + (f": {reason}" if reason else ""), "agent")
        finally:
            self.phase.pop(tid, None)

    def _self_check(self, task: dict, criteria: tuple[str, ...] | None, claim: str,
                    reason: str, body: str, node: str) -> dict:
        stopped = claim in ("blocked", "failed")
        outcome = {"result": claim, "status": "in_progress" if stopped else "review"}
        if stopped:
            outcome["result_note"] = reason or f"Agent reported {claim}."
            if reason:
                outcome["review_feedback"] = reason
        if not claim:
            return {**outcome, "result_note": "The agent did not give one complete AIHUB-RESULT."}
        if criteria is None or criteria != tuple(self.criteria(task)):
            if not stopped:
                outcome["result_note"] = ("The dispatched message did not contain the original numbered acceptance criteria."
                                          if criteria is None else "Acceptance criteria changed during the run. Review the current criteria.")
            return outcome
        verdicts, invalid = _parse_verdicts(body, set(range(1, len(criteria) + 1)))
        checks = []
        failures = []
        unresolved = []
        for number, criterion in enumerate(criteria, 1):
            state, evidence = self.hub_check(criterion) or verdicts.get(number, ("", ""))
            check = {"text": criterion, "state": state}
            if evidence:
                check["evidence"] = evidence
            checks.append(check)
            if state == "fail":
                failures.append(f"Failed: {criterion} — {evidence}")
            elif not state:
                unresolved.append(f"Could not verify: {criterion}" + (f" — {evidence}" if evidence else ""))
        passed = sum(check["state"] == "pass" for check in checks)
        agent = task.get("assignee") or node
        outcome.update({"acceptance_source": "self", "acceptance": checks,
                        "verified": f"{T.now()} · {passed}/{len(criteria)} passed · self-check by {agent} at {node}"})
        if failures:
            outcome["status"] = "in_progress"
            if not stopped or not reason:
                outcome["review_feedback"] = "\n".join(failures)
            if not stopped:
                outcome["result_note"] = failures[0]
        elif not stopped:
            if invalid:
                outcome["result_note"] = "The self-check contains duplicate, mismatched, or empty verdicts."
            elif unresolved:
                outcome["result_note"] = unresolved[0]
            else:
                outcome.update({"status": "done", "result_note": "", "review_feedback": ""})
        return outcome

    # ---- verify ---------------------------------------------------------------------
    @staticmethod
    def _can_launch_verifier(info: dict) -> bool:
        return bool(info.get("tmux") and info.get("presets"))


    def _verify_route(self, target: str, explicit_executor: str = "") -> tuple[str | None, str]:
        """The node to start the verifier on: the one asked for, else the task's machine, else the only capable one."""
        nodes = self.hub.nodes
        choice = explicit_executor or target
        if not choice:
            capable = [name for name, conn in nodes.items() if self._can_launch_verifier(conn.info)]
            if len(capable) != 1:
                return None, ("Select a verifier. More than one online machine can start one." if capable
                              else "No verifier. No online machine can start one.")
            choice = capable[0]
        if choice not in nodes:
            return None, f"No verifier. Machine {choice} is offline."
        if not self._can_launch_verifier(nodes[choice].info):
            return None, f"No verifier. Machine {choice} cannot start a verifier (needs tmux and an agent preset)."
        return choice, ""

    def hub_check(self, text: str) -> tuple[str, str] | None:
        if not text.lower().startswith("hub:"):
            return None
        q = text[4:].strip()
        m = re.match(r"node\s+(\S+)\s+(?:is\s+)?online", q, re.I)
        if m:
            on = m.group(1) in self.hub.nodes
            return ("pass" if on else "fail", f"node {m.group(1)} is {'online' if on else 'not connected'}")
        m = re.match(r"node\s+(\S+)\s+workspace\s+mounted$", q, re.I)
        if m:
            ok = self.hub.workspace_check_passed(m.group(1))
            return ("pass" if ok else "fail", f"{m.group(1)} {'reads and writes' if ok else 'has not shown it can read and write'} "
                                              "the shared workspace")
        m = re.match(r"node\s+(\S+)\s+agent\s+(\S+)$", q, re.I)
        if m:
            conn = self.hub.nodes.get(m.group(1))
            ok = bool(conn and m.group(2) in (conn.info.get("presets") or []))
            return ("pass" if ok else "fail", f"agent {m.group(2)} is {'available' if ok else 'not available'} on {m.group(1)}")
        m = re.match(r"node\s+(\S+)\s+mcp\s+(\S+)$", q, re.I)
        if m:
            conn = self.hub.nodes.get(m.group(1))
            counts = conn.info.get("mcp_tools") if conn else None
            count = counts.get(m.group(2)) if isinstance(counts, dict) else None
            if type(count) is int and count > 0:
                return ("pass", f"{m.group(2)} MCP settings verified on {m.group(1)} ({count} tools)")
            return ("fail", f"Check {m.group(2)} MCP in Setup → {m.group(1)} → Configure")
        m = re.match(r"file\s+(\S+)\s+exists", q, re.I)
        if m:
            try:
                ok = self.hub.safe_path(m.group(1)).exists()
            except Exception:
                ok = False
            return ("pass" if ok else "fail", f"{m.group(1)} {'exists' if ok else 'does not exist'} in the workspace")
        return ("", "unknown hub check (supported: 'hub: node <name> online', 'hub: node <name> workspace mounted', "
                    "'hub: node <name> agent <preset>', 'hub: node <name> mcp <agent>', 'hub: file <path> exists')")

    async def start_verify(self, tid: str, node: str = "") -> dict:
        self._require_idle_task(tid)
        self.phase[tid] = "verifying"
        self._bg(self.verify(tid, node))
        return self.hub.tasks.get(tid)

    async def verify(self, tid: str, node: str = ""):
        self.phase[tid] = "verifying"
        verifier_session = None
        executor = ""
        try:
            t = self.hub.tasks.get(tid)
            crit = self.criteria(t)
            states = [("", "not checked")] * len(crit)
            evidence_by_criterion = {}
            pending = []
            for i, c in enumerate(crit):
                hc = self.hub_check(c)
                if hc:
                    states[i] = hc
                    evidence_by_criterion[i] = hc[1]
                else:
                    pending.append(i)
            who = "hub"
            review_complete = not pending
            got = {}
            invalid = False
            if pending:
                executor, reason = self._verify_route(t.get("assignee_node") or "", node)
                if executor is None:
                    executor = ""
                    for i in pending:
                        states[i] = ("", reason)
                else:
                    info = self.hub.nodes[executor].info
                    presets = info["presets"]
                    agent = t.get("assignee") if t.get("assignee") in presets else presets[0]
                    path = self.hub.from_rel(executor, t["rel"])
                    prompt = "\n".join([
                        f"You are an independent verifier on {self.where(executor)}.",
                        f"Check whether each acceptance criterion of task {tid} (\"{t['title']}\") is ACTUALLY true right now.",
                        (f"Task file: {path}." if path else "") + " Description:", t.get("description", "")[:4000] or "(none)", "",
                        "Criteria:", *[f"{i + 1}. {crit[i]}" for i in pending], "",
                        "Gather concrete evidence (read files, run read-only commands). Do NOT change anything or try to fix "
                        "anything. If a criterion cannot be checked from this machine, answer UNKNOWN. Never answer PASS "
                        "without concrete evidence you observed yourself.",
                        "Reply with exactly one line per criterion, nothing else needed:",
                        "PASS :: <number> :: <evidence>", "FAIL :: <number> :: <evidence>", "UNKNOWN :: <number> :: <why>"])
                    cwd = (self.hub.from_rel(executor, f"projects/{t['project']}") if t.get("project") else "") or info.get("workspace") or ""
                    res = await self.hub.calls.ask({"node": executor, "preset": agent, "cwd": cwd, "text": prompt},
                                                   None, max_timeout=self.verify_timeout)
                    verifier_session = res.get("session")
                    who = f"{agent} at {executor}"
                    review_complete = res["status"] == "done"
                    if review_complete:
                        got, invalid = _parse_verdicts(res.get("reply", ""), {i + 1 for i in pending})
                    for i in pending:
                        states[i] = got.get(i + 1, ("", f"verifier gave no verdict ({res['status']})"))
                        if i + 1 in got:
                            evidence_by_criterion[i] = states[i][1]
            current = self.hub.tasks.get(tid)
            if self.criteria(current) != crit:
                self.hub.tasks.log(tid, "Acceptance criteria changed during independent verification. Run Verify again.", "verify")
                return
            if (pending and not any(states[i][0] for i in pending)
                    and not any(state == "fail" for state, _ in states)
                    and current.get("acceptance_source") == "self"):
                self.hub.tasks.log(tid, f"Independent verification did not produce a verdict. {states[pending[0]][1]}"[:400],
                                   "verify")
                return
            n = len(crit)
            passed = sum(s == "pass" for s, _ in states)
            issues = [f"{'Failed' if s == 'fail' else 'Could not verify'}: {crit[i]} — {evidence[:400]}"
                      for i, (s, evidence) in enumerate(states) if s == "fail" or (not s and review_complete)]
            status = "done" if passed == n and not invalid else "in_progress" if issues else "review"
            checks = [{"text": c, "state": states[i][0],
                       **({"evidence": evidence_by_criterion[i]} if i in evidence_by_criterion else {})}
                      for i, c in enumerate(crit)]
            upd = {"acceptance": checks, "status": status,
                   "acceptance_source": "independent" if evidence_by_criterion else "",
                   "verified": f"{T.now()} · {passed}/{n} passed · by {who}" if evidence_by_criterion else ""}
            if issues:
                upd["review_feedback"] = "\n".join(issues)
                upd["result_note"] = issues[0]
            elif status == "done":
                upd["review_feedback"] = ""
                upd["result_note"] = ""
            else:
                upd["review_feedback"] = self.review_feedback(t)
                upd["result_note"] = ("The verifier provided duplicate, mismatched, or empty verdicts." if invalid else
                                      next(evidence[:400] for s, evidence in states if not s))
            self.hub.tasks.update(tid, upd)
            for i, c in enumerate(crit):
                mark = {"pass": "✓", "fail": "✗"}.get(states[i][0], "?")
                self.hub.tasks.log(tid, f"{mark} {c} — {states[i][1]}"[:400], "verify")
        except Exception as e:
            log.warning("verify %s failed: %s", tid, e)
            self.hub.tasks.log(tid, f"Verification could not run: {e}"[:300], "verify")
        finally:
            self.phase.pop(tid, None)
            if verifier_session:
                try:
                    await self.hub.node(executor).call("kill", session=verifier_session)
                except Exception:
                    pass
