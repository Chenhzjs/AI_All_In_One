"""Local native side questions. Only an explicit transfer can send quoted text to the main chat."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass

from aiohttp import web

from . import followups, side_cards, task_chats, tmux, transcripts

_COMMANDS = {"codex": "/side", "agy": "/btw", "claude": "/btw"}
_CHANGED = "The selected chat changed. Reopen the side panel."
_CHECK = "Check Terminal before trying again. No automatic retry."


def register(hub, app):
    async def handle(req):
        node, session = req.match_info["node"], req.match_info["session"]
        if node != "mac" or not re.fullmatch(r"tmux:%[0-9]+", session):
            raise ValueError("Choose a local CLI chat.")
        if hub.isolation.identify(node, session):
            raise ValueError("Side questions are unavailable in isolated chats.")
        post = req.method == "POST"
        params = {}
        if "receipt" in req.query:
            if post or not re.fullmatch("[a-f0-9]{32}", req.query["receipt"]):
                raise ValueError("Invalid side question receipt.")
            params["receipt"] = req.query["receipt"]
        if post:
            body = await req.json()
            if not isinstance(body, dict) or set(body) not in (
                    {"binding", "question"}, {"binding", "question", "branch"}, {"binding", "key", "screen"},
                    {"binding", "transfer", "text"}):
                raise ValueError("Provide one side question or a visible card control.")
            if not isinstance(body["binding"], str) or not body["binding"]:
                raise ValueError(_CHANGED)
            if "transfer" in body:
                if not isinstance(body["transfer"], str) or not re.fullmatch("[a-f0-9]{64}", body["transfer"]):
                    raise ValueError("Select the current side answer.")
                params["transfer"] = body["transfer"]
            elif "question" in body:
                params["question"] = _question(body["question"])
                params["branch"] = body.get("branch", "")
            else:
                if not isinstance(body["key"], str) or not isinstance(body["screen"], str):
                    raise ValueError("Choose a visible control.")
                params.update(key=body["key"], screen=body["screen"])
        participant = hub._task_chat_participant(req)
        tid = req.query.get("task_id", "")
        scope = [session, tid, participant or ""]
        if participant is not None:
            row, conn = await hub.task_chats.scope(tid, participant, node, session, action="keys")
            if row.get("isolation_id"):
                raise ValueError("Side questions are unavailable in isolated chats.")
            binding = row["binding"]
        else:
            await hub._check_task_query(req)
            binding = hub.tasks.get(tid)["assignee_conversation"] if tid else ""
            conn = hub.node(node)
        if post:
            if binding and body["binding"] != binding:
                raise ValueError(_CHANGED)
            binding = body["binding"]
            if hub.task_chats.reserves(node, session):
                raise ValueError("A message is being sent. Wait for delivery.")
        if binding and any(s.get("binding") == binding for s in hub.isolation.sessions.values()):
            raise ValueError("Side questions are unavailable in isolated chats.")
        if "transfer" in params:
            result = await _forward(hub, conn, scope, binding, params["transfer"], body["text"])
        else:
            if not post:
                params["scope"] = scope
            result = await conn.call("side_question", session=session, binding=binding, **params)
        return web.json_response(result, headers={"Cache-Control": "private, no-store"})

    url = "/api/nodes/{node}/sessions/{session}/side-question"
    app.router.add_get(url, handle)
    app.router.add_post(url, handle)


async def _forward(hub, conn, scope, binding, transfer, text):
    """Dismiss exactly one card, then route the reviewed copy to its original chat."""
    if not isinstance(text, str) or re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]", text):
        raise ValueError("Send plain text without terminal control characters.")
    if not 1 <= len(text.strip()) <= 4000:
        raise ValueError("Send between 1 and 4,000 characters.")
    session, tid, participant = scope
    node = "mac"
    chats = hub.task_chats
    if not conn.info.get("relay_send") or not conn.info.get("delivery_receipts"):
        raise ValueError("The main chat cannot verify deliveries.")
    if (chats.reserves(node, session) or hub.runner.conversation_reserved(node, session, binding)
            and "steer" not in chats.followup_modes(tid, node, session, binding, "busy")):
        raise ValueError("Another task is using this chat. Wait for it to finish.")
    # Keep other hub deliveries out of the transition. The RPC can only leave
    # the card, never paste text, and has no fallback key or second attempt.
    target = node, session
    chats._sending[target] = tid
    try:
        left = await conn.call("side_question", session=session, binding=binding, scope=scope, transfer=transfer)
    finally:
        chats._sending.pop(target, None)
    if not left.get("ok") or left.get("state") not in ("idle", "busy"):
        raise ValueError(left.get("error") or "Could not verify the main chat. Nothing was sent.")
    if conn is not hub.nodes.get(node) or hub.isolation.identify(node, session):
        raise ValueError(_CHANGED)
    # This is quoted model output, not a request to store a memory, launch a
    # discussion, run a slash command, or search unrelated chat histories.
    message = "旁问参考，请结合原任务核对，不增加授权。\n\n" + text.strip()
    if left["state"] == "busy":
        result = await chats.followup(tid, participant or None, node, session, message, "steer",
                                      expected_chat=binding, from_side=True)
    elif participant:
        row, current = await chats.scope(tid, participant, node, session, action="send", conversation_id=binding)
        if current is not conn or row.get("isolation_id"):
            raise ValueError(_CHANGED)
        if hub.linked_chats:
            hub.linked_chats.user_request(tid, "")
        result = await chats.dispatch(tid, row, conn, message, files=[], submit=True, side_binding=binding)
    else:
        if tid:
            await hub._check_task_chat(tid, node, session, sending=True)
            if hub.runner.bound_conversation(hub.tasks.get(tid), node, session) != binding:
                raise ValueError(_CHANGED)
        await hub.runner.require_conversation_pane(node, session, binding)
        if chats.reserves(node, session) or hub.isolation.identify(node, session):
            raise ValueError(_CHANGED)
        chats._sending[target] = tid
        try:
            result = await conn.call("relay_send", session=session, conversation=binding, text=message, timeout=180)
        finally:
            chats._sending.pop(target, None)
    if result.get("ok") is not True or (left["state"] == "idle" and result.get("delivery") != "delivered"):
        response = {"ok": False, "error": result.get("error") or "Delivery unconfirmed. Check the main chat."}
    else:
        response = {"ok": True, "main": True, "followup": result.get("followup", "")}
    if binding.startswith("agy:"):
        response["delivery"] = result.get("delivery", "unknown")
        if left["state"] == "busy" and result.get("receipt"):
            response["receipt"] = result["receipt"]
    return response


def _question(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 500:
        raise ValueError("Ask a single question of up to 500 characters.")
    tmux.validate_terminal_text(value)
    return value.strip()


@dataclass
class Frame:
    screen: str
    agent: str
    pid: str
    cursor: int
    native_busy: bool
    card: side_cards.Card | None
    position: tmux.PaneCursor | None = None

    def check(self, draft=""):
        """Allow a follow-up only in an already identified Codex side chat."""
        if self.card and self.agent != "codex":
            raise followups.NotReady("Dismiss the current side question first.")
        screen = self.screen
        if self.card:
            screen = screen.replace("› Ask a follow-up question", "› ") if not draft else screen
        expected = (tmux._agy_state(screen, self.native_busy, self.position) if self.agent == "agy"
                    else tmux.conversation_terminal_state(self.agent, screen))
        if expected == "starting" and draft and self.agent == "agy":
            expected = "idle"
        if expected not in ("busy", "idle") or (self.card and expected == "busy"):
            raise followups.NotReady("Wait for the native chat or review its prompt.")
        state = followups._field(screen, self.agent, self.cursor, draft, expected,
                                  native_busy=self.native_busy, side=True, position=self.position)
        if state != ("full" if draft else "empty"):
            raise followups.NotReady(_CHECK)
        return expected

    def transfer(self, binding, scope):
        """Match the displayed answer across redraws, excluding the running main task's output."""
        card = self.card
        if not card or not card.answer.strip() or not card.question.strip():
            return ""
        if self.agent == "codex":
            if "C-c" not in card.controls:
                return ""
            try:
                self.check()
            except followups.NotReady:
                return ""
        elif "Escape" not in card.controls or (self.agent == "agy" and "(Enter/Esc to cancel)" in self.screen):
            return ""
        elif self.agent == "claude" and "c to copy" not in self.screen.rstrip().splitlines()[-1]:
            return ""
        data = [scope, binding, self.pid, self.agent, card.branch, card.question, card.answer]
        return hashlib.sha256(json.dumps(data).encode()).hexdigest()

    def view(self, binding, scope=None):
        try:
            self.check()
            reason = ""
        except followups.NotReady as exc:
            reason = str(exc)
        return dict(agent=self.agent, binding=binding, screen=self.screen, active=bool(self.card),
                    transfer=self.transfer(binding, scope),
                    branch=self.card.branch if self.card else "",
                    tab_action=self.card.tab_action if self.card else "",
                    answer=self.card.answer if self.card else "", question=self.card.question if self.card else "",
                    controls=self.card.controls if self.card else [], ready=not reason, reason=reason)


async def _frame(pane):
    ref = pane["pane"]
    props = await tmux.run("display-message", "-p", "-t", ref,
                           "#{pane_id} #{pane_pid} #{cursor_x} #{pane_in_mode} #{pane_dead} #{synchronize-panes}")
    ident, pid, x, mode, dead, sync = props.split()
    if ident != ref or mode != "0" or dead != "0" or sync not in ("0", "off") or not pid.isdigit():
        raise ValueError("Check the terminal mode, process and pane synchronization.")
    agent = pane["agent"]
    position = tmux.PaneCursor(pid, int(x)) if agent == "agy" else None
    if agent == "claude":
        screen, colors = await tmux._terminal_snapshot(ref, lines=0)
    elif position:
        screen, colors = await tmux.capture(ref, 0, position), None
        x = position.x
    else:
        screen, colors = await tmux.capture(ref, 0), None
    return Frame(screen, agent, pid, int(x), pane.get("native_busy", False),
                 side_cards.visible(agent, screen, colors=colors), position)


def _verify(node, pane, session, binding):
    if (not pane or pane.get("id") != session or pane.get("pane") != session.removeprefix("tmux:")
            or pane.get("agent") not in _COMMANDS or not pane.get("is_agent")
            or not pane.get("cwd") or node._private_cwd(pane["cwd"]) or pane.get("isolation_id")
            or not binding or task_chats._binding(pane) != binding):
        raise ValueError(_CHANGED)


async def _live(node, session, binding):
    meta = await asyncio.to_thread(transcripts.resolve_conversation, binding)
    pane = await node._conversation_pane(meta)
    _verify(node, pane, session, binding)
    if (not pane.get("conversation_alive") or pane.get("transcript") != meta["path"]
            or pane.get("conversation", binding) != binding):
        raise ValueError(_CHANGED)
    if pane.get("pin_only") and not pane.get("resume_verified") and not await tmux.codex_server_owner(pane, meta):
        raise ValueError(_CHANGED)
    frame = await _frame(pane)
    if frame.agent == "codex" and not await tmux._pin_codex(pane["pane"], frame.pid, meta["path"]):
        raise ValueError(_CHANGED)
    if frame.agent == "claude":
        owner = await tmux.claude_relay_owner(pane["pane"], meta)
        if not owner or owner[0] != frame.pid:
            raise ValueError(_CHANGED)
    return frame


async def read(node, session, binding, *, scope=None):
    pane = await tmux.pane_info(session.removeprefix("tmux:"))
    binding = binding or task_chats._binding(pane)
    _verify(node, pane, session, binding)
    return (await _frame(pane)).view(binding, scope)


async def leave_for_main(node, session, binding, scope, transfer):
    """Verify the selected card immediately before exiting and wait for a verified main prompt."""
    ref = session.removeprefix("tmux:")
    before = await _live(node, session, binding)
    if not transfer or before.transfer(binding, scope) != transfer:
        raise ValueError("The side answer changed. Review the current answer.")
    key = "C-c" if before.agent == "codex" else "Escape"
    # Recheck the card after any slower owner checks. A redraw of the main
    # task must not invalidate the transfer, but a switch of answers must.
    current = await _frame(dict(pane=ref, agent=before.agent))
    if current.transfer(binding, scope) != transfer:
        raise ValueError("The side answer changed. Nothing was sent.")
    await tmux.run("send-keys", "-t", ref, key)
    for _ in range(8):
        await asyncio.sleep(.12)
        main = await _live(node, session, binding)
        if (main.pid, main.agent) != (before.pid, before.agent):
            raise ValueError(_CHANGED)
        if main.card:
            continue
        try:
            return {"ok": True, "state": main.check()}
        except followups.NotReady:
            continue
    return {"ok": False, "error": "Check the main terminal for a draft or approval. Nothing was sent."}


async def write(node, session, binding, *, question=None, key=None, screen=None, branch=""):
    """Type the literal slash command once. Only a complete echo permits one Enter."""
    ref = session.removeprefix("tmux:")
    before = await _live(node, session, binding)
    if key is not None:
        if question is not None or not before.card or key not in before.card.controls or not screen:
            raise ValueError("The native card changed. Check it and try again.")
        if key == "Tab" and before.agent == "agy":
            # The main task timer redraws below /btw. Compare the entire side
            # card, including the direction of the toggle, right before Tab.
            if not before.card.tab_action or side_cards.visible("agy", screen) != before.card:
                raise ValueError("The side answer changed. Review the current answer.")
            current = await _frame(dict(pane=ref, agent=before.agent))
            if current.pid != before.pid or current.card != before.card:
                raise ValueError("The side answer changed. Nothing was sent.")
        elif screen != before.screen or await tmux.capture(ref, 0, before.position) != screen:
            raise ValueError("The native card changed. Check it and try again.")
        await tmux.run("send-keys", "-t", ref, key)
        return {"ok": True}
    question = _question(question)
    before.check()
    if (before.card.branch if before.card else "") != branch:
        raise ValueError("The native side conversation changed. Check the current question.")
    if before.card and question.startswith(("/", "!")):
        raise ValueError("Write a follow-up question without a command.")
    command = question if before.card else _COMMANDS[before.agent] + " " + question
    await tmux.type_text(ref, command, private_cwd=node._private_cwd)
    try:
        for _ in range(8):
            await asyncio.sleep(.1)
            after = await _live(node, session, binding)
            if (after.pid != before.pid or after.agent != before.agent or bool(after.card) != bool(before.card)):
                break
            if after.card and after.card.branch != branch:
                break
            try:
                expected = after.check(command)
            except followups.NotReady:
                continue
            # No intervening card switch, approval or edited draft while checking the writer.
            if after.position and after.position.y is not None:
                # A timer or a panel can redraw while the actual input stays intact.
                latest = await _frame(dict(pane=ref, agent="agy", native_busy=after.native_busy))
                if latest.pid != after.pid or latest.card or latest.check(command) != expected:
                    break
            elif await tmux.capture(ref, 0) != after.screen:
                continue
            await tmux.run("send-keys", "-t", ref, "Enter")
            return {"ok": True, "submitted": True}
    except (ValueError, RuntimeError, KeyError, OSError):
        pass
    return {"ok": False, "error": "Could not verify submission. " + _CHECK}
