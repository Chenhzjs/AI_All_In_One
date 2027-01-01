"""Private bodies for long, task-scoped CLI messages. Terminal receipts stay unchanged."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import tempfile

from . import task_rules
from .calls import Refused, _unescape
from .codex_history import redact_credentials

INLINE_CHARS = 600
INLINE_LINES = 8
ADDRESS = re.compile(r"task:(T-\d+):(@?[\w-]+):[0-9a-f]{16}(?P<link>[0-9a-f]{12})?(?P<roster>[0-9a-f]{12})")
REFERENCE = re.compile(r'^先用 read_member\(id="(T-\d+)",member="msg:([a-f0-9]{24})"\) 读取(派单|回复)全文。失败则暂停并说明。$', re.M)
_END = re.compile(r"^\[AIHub relay\][^\n]* Return address " + ADDRESS.pattern + r"\.(?=\n)", re.M)
_ROUTING = re.compile(r"\[AIHub\b|Return address\b|task:T-\d+:|msg:[a-f0-9]{24}\b", re.I)


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def _scope(task, row):
    # A managed restart can change the tmux pane. The native chat and task link must survive.
    return _digest([task["id"], task.get("created"), task.get("project"), row["id"],
                    row["node"], row["binding"], row.get("relay_link")])


def _prompt(text):
    return _unescape(text.replace("\r\n", "\n")).strip()


def _gemini_parts(prompt):
    """Gemini may commit a queued relay and user guidance as one native user turn.

    A line boundary proposes a split only. Callers must still verify the digest of
    the whole original relay, including the header and random return address.
    """
    if not prompt.startswith(("[AIHub reply ", "[AIHub question ")):
        return None
    end = _END.search(prompt)
    if not end:
        return None
    # Only ignore the exact same-task reminder. A second address, task note
    # or indexed message in the remaining user text is still ambiguous.
    tail = task_rules.without_lead_guidance(prompt[end.end():], end[1])
    if not tail or _ROUTING.search(_unescape(tail)):
        return None
    return prompt[:end.end()], tail


def receipt_matches(text, expected, digest, *, gemini_queue):
    """Read-only delivery evidence. Never use a partial match to authorize a keystroke."""
    for candidate in dict.fromkeys((text.replace("\r\n", "\n").strip(), _prompt(text))):
        if digest(candidate) == expected:
            return True
        if gemini_queue and (parts := _gemini_parts(candidate)) and digest(parts[0]) == expected:
            return True
    return False


@dataclass(frozen=True)
class Reference:
    tid: str
    nonce: str
    text: str
    reply: bool

    @property
    def key(self):
        # Bind the short notice to one immutable body, even if a file is overwritten.
        return _digest([self.tid, self.nonce, self.text, self.reply])[:24]

    @property
    def notice(self):
        kind = "回复" if self.reply else "派单"
        return f'先用 read_member(id="{self.tid}",member="msg:{self.key}") 读取{kind}全文。失败则暂停并说明。'


class Messages:
    def __init__(self, data: Path):
        self.root = data / "relay-messages"

    @staticmethod
    def prepare(conn, tid, agent, text, *, reply=False):
        if len(text) <= INLINE_CHARS and text.count("\n") < INLINE_LINES:
            return None
        # Private/isolated clients do not have the shared read_member tool.
        if not (conn.info.get("mcp_tools") or {}).get(agent):
            return None
        return Reference(tid, secrets.token_hex(12), redact_credentials(text), reply)

    def _path(self, tid, key):
        if (not isinstance(tid, str) or not re.fullmatch(r"T-\d+", tid)
                or not re.fullmatch(r"[0-9a-f]{24}", key) or self.root.is_symlink()):
            raise Refused("Invalid task message reference.")
        return self.root / f"{tid}-{key}.json"

    def save(self, ref, task, row, prompt):
        path = self._path(ref.tid, ref.key)
        record = {"member": row["id"], "scope": _scope(task, row), "prompt": _digest(_prompt(prompt)),
                  "nonce": ref.nonce,
                  "kind": "reply" if ref.reply else "assignment", "text": ref.text}
        self.root.mkdir(mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=self.root, encoding="utf-8", delete=False) as tmp:
            try:
                json.dump(record, tmp, ensure_ascii=False)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)

    def load(self, tid, key):
        path = self._path(tid, key)
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "r", encoding="utf-8") as stream:
                record = json.load(stream)
            fields = ("member", "scope", "prompt", "kind", "text", "nonce")
            if (isinstance(record, dict) and all(isinstance(record.get(k), str) for k in fields)
                    and record["kind"] in ("assignment", "reply")
                    and Reference(tid, record["nonce"], record["text"], record["kind"] == "reply").key == key):
                return record
        except (ValueError, OSError):
            pass
        raise Refused("Task message unavailable. Do not act on a partial assignment.")

    def discard(self, ref):
        self._path(ref.tid, ref.key).unlink(missing_ok=True)

    def forget(self, tid):
        if re.fullmatch(r"T-\d+", tid) and not self.root.is_symlink():
            for path in self.root.glob(f"{tid}-*.json"):
                if re.fullmatch(r"T-\d+-[a-f0-9]{24}\.json", path.name):
                    path.unlink(missing_ok=True)

    @staticmethod
    def verified_notice(record, task, row, text):
        if record["scope"] != _scope(task, row) or row.get("isolation_id"):
            return None
        prompt = _prompt(text)
        if record["prompt"] == _digest(prompt):
            return prompt, ""
        if row.get("agent") == "agy" and (parts := _gemini_parts(prompt)):
            if record["prompt"] == _digest(parts[0]):
                return parts
        return None

    def display(self, task, row, page, *, inline_replies=None):
        """Expand only an exact envelope in the original user's chat view, never the native log."""
        def with_guidance(m, raw, envelope):
            # Keep Markdown escapes from the user's original input.
            lines = raw.replace("\r\n", "\n").strip().split("\n", envelope.count("\n") + 1)
            return dict(m, relay_guidance=task_rules.without_lead_guidance(lines[-1], task["id"]))

        def expand(m):
            raw = m.get("text") or ""
            if m.get("role") != "user":
                return m
            if "msg:" not in raw and not (inline_replies and "AIHub reply " in raw):
                return m
            prompt = _prompt(raw)
            match = REFERENCE.search(prompt) if "msg:" in raw else None
            if not match and inline_replies and (parts := _gemini_parts(prompt)):
                expected = inline_replies.get(parts[0].partition("\n")[0])
                if expected and hashlib.sha256(parts[0].encode()).hexdigest() == expected:
                    return with_guidance(m, raw, parts[0])
            if match and match[1] == task["id"]:
                try:
                    record = self.load(match[1], match[2])
                except Refused:
                    return m
                if verified := self.verified_notice(record, task, row, raw):
                    envelope, guidance = verified
                    expanded = dict(m, text=prompt[:match.start()] + record["text"] + prompt[match.end():])
                    return with_guidance(expanded, raw, envelope) if guidance else expanded
            return m

        if not page.get("messages"):
            return page
        return dict(page, messages=[expand(m) for m in page["messages"]])
