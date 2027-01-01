"""Verified idle sends and native busy queues for task replies. No fallback to raw send."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass
import hashlib
import re
import secrets
import time
from pathlib import Path

from . import followups, relay_messages, tmux, transcripts
from .followups import NotReady, WaitingForPaste
from .calls import _unescape


def _check_settings(agent: str) -> None:
    if agent in ("codex", "claude"):
        followups.submit_key(agent, "steer")
    else:
        home = followups.antigravity.home()
        if followups._json(home / "keybindings.json"):
            raise NotReady("Check custom terminal shortcuts before sending.")


async def _checked_input(pane, meta, pasted, expected, **checks):
    ref, agent = pane["pane"], meta["agent"]
    try:
        owner = await tmux.claude_relay_owner(ref, meta) if agent == "claude" else None
        if not pasted and expected == "idle" and (pane.get("pin_only") or agent == "claude"):
            # Long answers can leave no matching transcript tail on screen. Only an
            # exact native registration can replace the history check, never the draft checks.
            await tmux.check_idle_input(pane, require_history=owner is None)
    except tmux.TerminalCheckError as exc:
        raise NotReady(str(exc)) from exc
    pid = await followups.check_composer(ref, agent, pasted, expected, **checks)
    if owner:
        if owner[0] != pid:
            raise NotReady("Claude's terminal process changed. Check the linked chat.")
        pane = dict(pane, relay_owner=owner)
    return pid, pane


async def _ready(node, meta: dict, session: str, pasted: str = "", *, full=False, finishing=False) -> tuple[str, dict]:
    pane = await node._conversation_pane(meta)
    agent = meta["agent"]
    # A populated Gemini input has no idle hint. check_composer below must still
    # identify the live input box and verify the exact text before allowing Enter.
    editing = pasted and pane and pane.get("conversation_state") == "starting"
    # A long paste can also push the Codex/Claude prompt beyond the state classifier's
    # last twelve rows. A pinned Codex client must still prove its native writer.
    pinned = pane and pane.get("pin_only") and not pane.get("resume_verified")
    if pinned and editing and agent == "codex" and await tmux.codex_server_owner(pane, meta):
        pinned = False
    if (not pane or pane.get("id") != session or pane.get("pane") != session.removeprefix("tmux:")
            or pane.get("agent") != agent
            or pane.get("transcript") != meta["path"] or not pane.get("conversation_alive")
            or pane.get("conversation", meta["conversation"]) != meta["conversation"]
            or (pane.get("conversation_state") != "idle" and not editing) or pane.get("native_busy")
            or pinned):
        raise NotReady("The terminal is no longer idle in the expected conversation.")
    return await _checked_input(pane, meta, pasted, "idle", require_full=full, finishing=finishing)


# Only a short-lived, random receipt can refer to a paste. Never persist the text,
# accept replacement text, or use a previous session's pending receipt for a new one.
LIFETIME = 180
REPAIR_WINDOW = 45
# A native queue can wait for the full task exchange window before its user
# message is logged. Keep only the hashes needed to observe it, never a replay.
QUEUE_LIFETIME = 30 * 60
_REPLY = re.compile(r"^\[AIHub reply q[0-9a-f]{12} · T-\d+ · (@?)[\w-]+ → \1[\w-]+\]\n")
_DISCUSSION = re.compile(r"^\[AIHub discussion d[0-9a-f]{12}-[1-9]\d* · T-\d+ · @?[\w-]+\]\n")


def _discussion_prompt(node, meta, text, files):
    """Use the same local, checked uploads as guidance. Keep the first line intact for turn recovery."""
    if (getattr(node, "name", "") != "mac" or not hasattr(node, "_private_cwd")
            or not node.cfg.get("workspace") or not meta.get("cwd") or node._private_cwd(meta["cwd"])
            or not _DISCUSSION.match(text) or not isinstance(files, list)):
        raise NotReady("Choose a local, non-isolated discussion member and completed uploads.")
    for item in files:
        followups.check_upload(item)
        if "original_id" in item:
            raise NotReady("Upload a copy to share with the discussion.")
    paths = [Path(node.cfg["workspace"]) / item["rel"] for item in files]
    return followups.attachment_message(text, followups.checked_paths(files, paths))


def _page(pane, *, queued=False):
    log = tmux.transcript_for(pane)
    if not log:
        raise NotReady("Could not verify the native conversation log.")
    return log.page(limit=transcripts.MAX_KEEP if queued else 128)


def _stamp(pane):
    try:
        stat = Path(pane["transcript"]).stat()
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns
    except OSError:
        return None


def _digest(text):
    return hashlib.sha256(text.replace("\r\n", "\n").strip().encode()).digest()


def _anchor(messages):
    return hashlib.sha256(repr(messages[-2:]).encode()).digest()


def _last_user(messages):
    return next((_digest(m["text"]) for m in reversed(messages) if m["role"] == "user"), None)


@dataclass
class Delivery:
    session: str
    meta: dict
    pid: str
    pane: dict
    text: str
    start: float
    stamp: tuple | None
    total: int
    revision: str | None
    anchor: bytes
    digest: bytes
    attempts: int = 0
    confirmed: bool = False
    recoverable: bool = False
    source_digest: bytes | None = None
    submitted: bool = False

    @property
    def lifetime(self):
        return QUEUE_LIFETIME if self.source_digest else LIFETIME

    def _matches(self, text):
        queued = bool(self.source_digest and self.submitted and self.meta["agent"] == "agy")
        return relay_messages.receipt_matches(text, self.digest, _digest, gemini_queue=queued)

    def same_target(self, pid, pane):
        # A wrapper PID alone cannot prove the same CLI survived a paste or a retry.
        return pid == self.pid and pane.get("relay_owner") == self.pane.get("relay_owner")

    def observe(self):
        """Verify only native user messages. Extra output never authorizes a key."""
        if self.confirmed:
            return "delivered"
        if self.source_digest and self.submitted:
            # After (and only after) the native queue key, guidance can precede
            # the reply and Gemini can rewrite its log. The unique reply marker
            # was absent before our paste. Require the entire exact message
            # after the original request, without ever submitting it again.
            source_seen = False
            for msg in _page(self.pane, queued=True)["messages"]:
                if msg["role"] != "user":
                    continue
                if source_seen and self._matches(msg["text"]):
                    self.confirmed = True
                    return "delivered"
                source_seen = source_seen or _digest(msg["text"]) == self.source_digest
            return "advanced"
        stamp = _stamp(self.pane)
        if self.stamp and (not stamp or stamp[:2] != self.stamp[:2] or stamp[2] < self.stamp[2]
                           or stamp[2] == self.stamp[2] and stamp[3] != self.stamp[3]):
            return "changed"
        page = _page(self.pane, queued=bool(self.source_digest))
        offset = self.total - page.get("first", 0)
        messages = page["messages"]
        if (offset < min(2, self.total) or offset > len(messages)
                or self.revision != page.get("messages_revision") or _anchor(messages[:offset]) != self.anchor
                or self.source_digest and _last_user(messages[:offset]) != self.source_digest):
            return "changed"
        for m in messages[offset:]:
            if m.get("role") == "user":
                actual = m.get("text") or ""
                if not self._matches(actual):
                    return "changed"
                self.confirmed = True
                self.text = ""
                return "delivered"
        if offset != len(messages) or stamp != self.stamp:
            return "advanced"
        return "unchanged"

    def may_recover(self):
        return (not self.source_digest and self.recoverable and not self.confirmed
                and self.attempts < 2 and self.stamp is not None
                and time.monotonic() - self.start < REPAIR_WINDOW)

    async def press(self, key="Enter"):
        # Consume the attempt before touching tmux, including interrupted or failed writes.
        self.attempts += 1
        self.recoverable = False
        await tmux.run("send-keys", "-t", self.pane["pane"], key)
        self.submitted = True
        self.recoverable = not self.source_digest and self.attempts == 1

    async def recover(self, node):
        if not self.may_recover() or self.observe() != "unchanged":
            return
        # A slow receipt, an old matching message or a collapsed paste badge alone
        # never authorize another key. Require two fresh samples of the entire draft.
        for i in range(2):
            if i:
                await asyncio.sleep(.25)
            await asyncio.to_thread(_check_settings, self.meta["agent"])
            pid, pane = await _ready(node, self.meta, self.session, self.text, full=True)
            if not self.same_target(pid, pane) or self.observe() != "unchanged" or not self.may_recover():
                self.recoverable = False
                return
        await self.press()

    async def poll(self, rounds):
        for _ in range(rounds):
            state = self.observe()
            if state in ("changed", "delivered"):
                return state
            await asyncio.sleep(.15)
        return self.observe()

    def result(self, ident):
        if self.confirmed:
            return {"ok": True, "delivery": "delivered", "delivery_id": ident}
        if self.source_digest and self.submitted:
            return {"ok": False, "delivery": "queued", "delivery_id": ident}
        return {"ok": False, "delivery": "unknown", "delivery_id": ident,
                "error": "No matching receipt yet. Use check_delivery. Do not resend the message."}


def _remember(node, receipt):
    records = vars(node).setdefault("_delivery_receipts", {})
    for old in records.values():
        if old.session == receipt.session:
            old.recoverable = False
    if len(records) >= 128:
        records.pop(next(iter(records)))
    ident = secrets.token_hex(16)
    records[ident] = receipt
    asyncio.get_running_loop().call_later(receipt.lifetime, records.pop, ident, None)
    return ident


async def check(node, delivery_id, recover=False):
    record = getattr(node, "_delivery_receipts", {}).get(delivery_id)
    if not record or time.monotonic() - record.start >= record.lifetime:
        return {"ok": False, "delivery": "expired", "delivery_id": delivery_id, "can_recover": False}
    try:
        state = record.observe()
        if state != "unchanged":
            record.recoverable = False
        elif recover and record.may_recover():
            prior = record.attempts
            await record.recover(node)
            if record.attempts != prior:
                await record.poll(14)
    except (KeyError, ValueError, OSError, RuntimeError):
        record.recoverable = False
    return {**record.result(delivery_id), "enter_count": record.attempts,
            "can_recover": record.may_recover()}


def _key(agent, queue_reply):
    _check_settings(agent)
    if not queue_reply:
        return "Enter"
    # Claude's single non-interrupting Enter mode is named "steer" in followups.
    return followups.submit_key(agent, "steer" if agent == "claude" else "queue")


async def _target(node, meta, session, queue_reply, pasted="", prior=None, *, key="", full=False):
    if not queue_reply:
        pid, pane = await _ready(node, meta, session, pasted, full=full)
        return pid, pane, None
    pane = await node._conversation_pane(meta)
    if (pasted and key == "Enter" and meta["agent"] == "agy" and pane
            and pane.get("conversation_state") in ("idle", "starting") and not pane.get("native_busy")):
        # The final answer can arrive during tmux's bracketed paste. Gemini hides the idle
        # hint while editing. Only the *initial* Enter works for both states, never M-m,
        # Codex Tab, a later recovery attempt, or a message left by an earlier process.
        pid, pane = await _ready(node, meta, session, pasted, finishing=True, full=full)
        return pid, pane, None
    writer = await followups.check_busy_turn(pane, meta, session, pasted, prior)
    if (pane.get("pane") != session.removeprefix("tmux:") or pane.get("agent") != meta["agent"]
            or pane.get("transcript") != meta["path"]
            or pane.get("conversation", meta["conversation"]) != meta["conversation"]):
        raise NotReady("The terminal changed conversations.")
    pid, pane = await _checked_input(pane, meta, pasted, "busy", require_full=full,
                                     native_busy=pane.get("native_busy", False), writer=writer)
    return pid, pane, writer


async def deliver(node, session: str, conversation: str, text: str, *,
                  queue_reply: bool = False, user_digest: str = "", discussion_files=None) -> dict:
    receipt = None
    try:
        if (not isinstance(session, str) or not re.fullmatch(r"tmux:%\d+", session)
                or not isinstance(text, str) or not text.strip() or len(text) > transcripts.MAX_TEXT
                or text.lstrip().startswith(("/", "!")) or re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", text)):
            raise NotReady("Send plain text to an existing terminal conversation.")
        agent, _ = transcripts.conversation_parts(conversation)
        if type(queue_reply) is not bool or (queue_reply and (
                not (header := _REPLY.match(text)) or (not header[1] and agent != "agy") or not isinstance(user_digest, str)
                or not re.fullmatch(r"[a-f0-9]{64}", user_digest))):
            raise NotReady("Only a task reply with a verified current request may be queued.")
        # The node's conversation lock covers this test and the entire paste.
        # A prior queue receipt outlives that lock. A second paste could merge
        # two replies into one user turn or overwrite the user's own queue.
        for old in getattr(node, "_delivery_receipts", {}).values():
            if (old.session == session and old.source_digest and old.attempts and not old.confirmed
                    and time.monotonic() - old.start < old.lifetime and old.observe() != "delivered"):
                raise NotReady("An earlier reply is still awaiting its native receipt.")
        meta = await asyncio.to_thread(transcripts.resolve_conversation, conversation)
        if meta["agent"] != agent or meta["conversation"] != conversation:
            raise NotReady("The original conversation is unavailable.")
        if discussion_files:
            text = await asyncio.to_thread(_discussion_prompt, node, meta, text, discussion_files)
            if len(text) > transcripts.MAX_TEXT:
                raise NotReady("Use fewer discussion attachments for this turn.")
        key = await asyncio.to_thread(_key, agent, queue_reply)
        pid, pane, turn = await _target(node, meta, session, queue_reply)
        if discussion_files and (not pane.get("cwd") or node._private_cwd(pane["cwd"])):
            raise NotReady("Private terminals cannot receive discussion files.")
        before = _page(pane, queued=queue_reply)
        messages = before["messages"]
        source_digest = bytes.fromhex(user_digest) if queue_reply else None
        if queue_reply:
            if _last_user(messages) != source_digest:
                raise NotReady("The task request changed. Refresh the conversation.")
            header = text.partition("\n")[0]
            if any(m["role"] == "user" and _unescape(m["text"]).partition("\n")[0] == header for m in messages):
                raise NotReady("This reply is already present in the conversation.")
        receipt = Delivery(session, meta, pid, pane, "" if queue_reply else text, time.monotonic(), _stamp(pane),
                           before.get("total", len(messages)), before.get("messages_revision"),
                           _anchor(messages), _digest(text), source_digest=source_digest)
        ident = _remember(node, receipt)
        await tmux.paste(pane["pane"], text)
        async with AsyncExitStack() as stack:
            # A busy turn can append assistant or tool output during the paste.
            # observe() still rejects any intervening user message or log change.
            allowed = ("unchanged", "advanced") if queue_reply else ("unchanged",)
            expanded = False
            require_full = False
            attempts = followups.GEMINI_PASTE_SAMPLES if agent == "agy" else 7
            for attempt in range(attempts):
                if key != await asyncio.to_thread(_key, agent, queue_reply):
                    raise NotReady("The CLI settings changed.")
                try:
                    current_pid, current_pane, _ = await _target(node, meta, session, queue_reply, text, turn,
                                                                 key=key, full=require_full or expanded)
                    break
                except followups.ClippedGeminiPaste:
                    if agent != "agy" or receipt.observe() not in allowed:
                        return receipt.result(ident)
                    if not expanded:
                        await stack.enter_async_context(followups.expand_gemini(pane["pane"], pid))
                        expanded = True
                    await asyncio.sleep(.15)
                except WaitingForPaste as exc:
                    require_full |= isinstance(exc, followups.GeminiRedraw)
                    if receipt.observe() not in allowed:
                        return receipt.result(ident)
                    await asyncio.sleep(.12)
            else:
                receipt.recoverable = not queue_reply and not expanded
                return receipt.result(ident)
            if not receipt.same_target(current_pid, current_pane) or receipt.observe() not in allowed:
                return receipt.result(ident)
            await receipt.press(key)
            if queue_reply:
                receipt.observe()
                return receipt.result(ident)
            if await receipt.poll(10) == "unchanged" and receipt.may_recover():
                try:
                    await receipt.recover(node)
                except NotReady:
                    # No longer the same complete, visible draft. Only watch for a late receipt.
                    receipt.recoverable = False
            if not receipt.confirmed:
                await receipt.poll(12)
            return receipt.result(ident)
    except (KeyError, ValueError, OSError, RuntimeError) as exc:
        if receipt:
            receipt.recoverable = False
            return receipt.result(ident)
        error = str(exc) if isinstance(exc, NotReady) else "Could not verify the conversation or terminal input."
        return {"ok": False, "delivery": "not_attempted", "error": error}
