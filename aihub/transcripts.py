"""Read model output from the agents' own session logs.

Native agents already persist their conversations; we only parse them:
  * Claude Code: $CLAUDE_CONFIG_DIR|~/.claude/projects/<cwd-encoded>/<session>.jsonl
  * Codex CLI:   $CODEX_HOME|~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl
Parsing is incremental (byte offset per file) so polling stays cheap.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from functools import lru_cache
from itertools import islice, zip_longest
from pathlib import Path
from uuid import UUID

MAX_TEXT = 20000
MAX_MESSAGES = 300   # default page size callers get when they don't ask for more
MAX_KEEP = 5000      # messages kept in memory per transcript (older ones are re-read from disk on demand)
PAGE = 150
_SKIP_USER_PREFIXES = ("<command-", "<local-command", "<system-reminder>", "<bash-", "Caveat:", "<task-notification>")
CODEX_WITNESS_LIMIT = 24
CODEX_WITNESS_RECENT_BYTES = 4 * 1024 * 1024
_AIHUB_CALL_ENVELOPE = re.compile(r"^\s*\\?\[AIHub call c\d+\\?-[0-9a-f]{4}\s")


def claude_home() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _is_canonical_uuid(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


@lru_cache(maxsize=1)
def _read_codex_title_index(path: Path, _signature: tuple[int, ...]) -> dict[str, str]:
    titles = {}
    with path.open("rb") as stream:
        for record in _loads(stream):
            if not isinstance(record, dict):
                continue
            thread_id, title = record.get("id"), record.get("thread_name")
            if _is_canonical_uuid(thread_id) and isinstance(title, str) and title.strip():
                titles[thread_id] = title
    return titles


def _codex_title_index() -> dict[str, str]:
    path = codex_home() / "session_index.jsonl"
    try:
        stat = path.stat()
        return _read_codex_title_index(
            path, (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns),
        )
    except OSError:
        return {}


def codex_conversation_title(thread_id: str | None) -> str | None:
    """Read one exact native conversation title without resuming the conversation."""
    return _codex_title_index().get(thread_id) if _is_canonical_uuid(thread_id) else None


def require_unique_codex_title(thread_id: str, title: str) -> None:
    """Verify a configured title against the current native conversation index."""
    if not _is_canonical_uuid(thread_id):
        raise ValueError("The bound Codex conversation ID is invalid.")
    expected = " ".join(title.split()) if isinstance(title, str) else ""
    if not expected:
        raise ValueError("The bound Codex conversation needs a nonempty title.")
    titles = _codex_title_index()
    if thread_id not in titles:
        raise ValueError("The bound conversation is missing from the local Codex title index.")
    if " ".join(titles[thread_id].split()) != expected:
        raise ValueError("The bound Codex title changed. Update the desktop binding to the current title.")
    if any(other_id != thread_id and " ".join(other_title.split()) == expected
           for other_id, other_title in titles.items()):
        raise ValueError("More than one Codex conversation uses the bound title. Give the bound chat a unique title.")


def claude_project_dir(cwd: str) -> Path:
    return claude_home() / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd)


def latest_claude_transcript(cwd: str, newer_than: float = 0) -> Path | None:
    d = claude_project_dir(cwd)
    try:
        files = [p for p in d.glob("*.jsonl") if p.stat().st_mtime >= newer_than]
    except OSError:
        return None
    return max(files, key=lambda p: p.stat().st_mtime, default=None)


def latest_codex_transcript(cwd: str, newer_than: float = 0) -> Path | None:
    root = codex_home() / "sessions"
    if not root.is_dir():
        return None
    # newest day directories first; only look at a bounded number of files
    files = sorted(root.glob("*/*/*/rollout-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in files[:200]:
        if p.stat().st_mtime < newer_than:
            break
        try:
            with open(p, encoding="utf-8") as f:
                first = json.loads(f.readline() or "{}")
        except (OSError, ValueError):
            continue
        payload = first.get("payload") or {}
        if first.get("type") == "session_meta" and _same_path(payload.get("cwd", ""), cwd):
            return p
    return None


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a or "")) == os.path.normcase(os.path.normpath(b or ""))


_PASTE_RE = re.compile(r"^\s*<pasted_content id=\"([^\"]+)\">\n?(.*?)\n?</pasted_content id=\"\1\">\s*$", re.S)


def _unwrap(s: str) -> str:
    """Claude Code wraps bracketed pastes (how AIHub types) in <pasted_content>; show the text itself."""
    m = _PASTE_RE.match(s)
    return m.group(2) if m else s


def _clip(s: str) -> str:
    return s if len(s) <= MAX_TEXT else s[:MAX_TEXT] + f"\n… [{len(s) - MAX_TEXT} more chars]"


def _tool_summary(name: str, inp) -> str:
    if isinstance(inp, dict):
        for k in ("command", "file_path", "path", "pattern", "url", "query", "description"):
            if k in inp:
                return f"{name}: {str(inp[k])[:200]}"
    return name


def parse_claude_record(d: dict) -> list[dict]:
    t = d.get("type")
    if t not in ("user", "assistant") or d.get("isSidechain"):
        return []
    ts = d.get("timestamp")
    content = (d.get("message") or {}).get("content")
    out = []
    if t == "user":
        if d.get("isMeta"):
            return []
        if isinstance(content, str):
            if not content.lstrip().startswith(_SKIP_USER_PREFIXES):
                out.append({"role": "user", "text": _clip(_unwrap(content)), "ts": ts})
            return out
        for b in content or []:
            if b.get("type") == "text" and not b.get("text", "").lstrip().startswith(_SKIP_USER_PREFIXES):
                out.append({"role": "user", "text": _clip(_unwrap(b["text"])), "ts": ts})
            elif b.get("type") == "image":
                out.append({"role": "user", "text": "[image]", "ts": ts})
        return out
    for b in content or []:
        if b.get("type") == "text" and b.get("text", "").strip():
            out.append({"role": "assistant", "text": _clip(b["text"]), "ts": ts})
        elif b.get("type") == "tool_use":
            out.append({"role": "tool", "text": _tool_summary(b.get("name", "tool"), b.get("input")), "ts": ts})
    return out


def parse_codex_record(d: dict) -> list[dict]:
    t, p, ts = d.get("type"), d.get("payload"), d.get("timestamp")
    if not isinstance(p, dict):
        return []
    if t == "event_msg":
        if p.get("type") == "user_message" and p.get("message"):
            return [{"role": "user", "text": _clip(p["message"]), "ts": ts}]
        if p.get("type") == "agent_message" and p.get("message"):
            return [{"role": "assistant", "text": _clip(p["message"]), "ts": ts}]
    elif t == "response_item" and p.get("type") in ("function_call", "custom_tool_call", "local_shell_call"):
        args = p.get("arguments") or p.get("input") or p.get("action")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {"command": args}
        if isinstance(args, dict) and isinstance(args.get("command"), list):
            args = {"command": " ".join(map(str, args["command"]))}
        return [{"role": "tool", "text": _tool_summary(p.get("name") or "shell", args), "ts": ts}]
    return []


def parse_codex_desktop_record(d: dict) -> list[dict]:
    """Read the user and assistant text carried by newer Codex desktop rollouts."""
    payload = d.get("payload")
    if d.get("type") != "response_item" or not isinstance(payload, dict) or payload.get("type") != "message":
        return []
    role = payload.get("role")
    if role not in ("user", "assistant"):
        return []
    content_type = "input_text" if role == "user" else "output_text"
    content = payload.get("content")
    if not isinstance(content, list):
        return []
    text = "\n".join(part["text"] for part in content
                     if isinstance(part, dict) and part.get("type") == content_type
                     and isinstance(part.get("text"), str) and part["text"])
    image_count = sum(isinstance(part, dict) and part.get("type") == "input_image" for part in content) if role == "user" else 0
    if not text and not image_count:
        return []
    message = {"role": role, "text": text or "[image]", "ts": d.get("timestamp"), "phase": payload.get("phase")}
    if image_count:
        message["image_count"] = image_count
    return [message]


def _codex_tui_source(meta: object) -> bool:
    return isinstance(meta, dict) and meta.get("source") == "vscode" and meta.get("originator") == "codex-tui"


def _parse_codex_tui_record(record: dict) -> list[dict]:
    # The app-server-backed terminal records chat as response items. Event
    # messages can mirror the same turns, so use just one message carrier.
    if record.get("type") != "response_item":
        return []
    messages = parse_codex_desktop_record(record)
    if not messages:
        return parse_codex_record(record)
    return [dict(message, text=_clip(message["text"])) for message in messages
            if message["role"] != "user" or (not _codex_context_record(message["text"])
                                              and not message["text"].lstrip().startswith(_SKIP_USER_PREFIXES))]


PARSERS = {"claude": parse_claude_record, "codex": parse_codex_record,
           "codex_desktop": parse_codex_desktop_record}


class Transcript:
    """Incrementally parsed JSONL session log."""

    def __init__(self, path: Path, kind: str):
        self.path, self.kind = Path(path), kind
        self._parse = PARSERS[kind]
        self.offset, self.messages, self.title = 0, [], None
        self.base = 0  # number of older messages dropped from memory (absolute index of messages[0])
        self._tail = b""
        self.source_identity: tuple[int, int] | None = None

    def refresh(self) -> list[dict]:
        try:
            stat = self.path.stat()
        except OSError:
            if self.source_identity is not None:
                raise
            return self.messages
        size = stat.st_size
        self._check_source(stat)
        if size < self.offset:  # rewritten
            self.offset, self.messages, self._tail, self.base = 0, [], b"", 0
            self._parse = PARSERS[self.kind]
        if size > self.offset:
            with open(self.path, "rb") as f:
                self._check_source(os.fstat(f.fileno()))
                f.seek(self.offset)
                new_bytes = f.read(size - self.offset)
                if self.source_identity is not None and len(new_bytes) != size - self.offset:
                    raise RuntimeError("The configured Codex rollout was replaced or truncated")
                chunk = self._tail + new_bytes
                self.offset = size
            lines = chunk.split(b"\n")
            self._tail = lines.pop()  # incomplete last line (or b"")
            for record in _loads(lines):
                if isinstance(record, dict):
                    self._append_record(record)
            if len(self.messages) > MAX_KEEP * 1.2:
                drop = len(self.messages) - MAX_KEEP
                self.messages, self.base = self.messages[drop:], self.base + drop
        return self.messages

    def _check_source(self, stat) -> None:
        if self.source_identity is not None and (
            (stat.st_dev, stat.st_ino) != self.source_identity or stat.st_size < self.offset
        ):
            raise RuntimeError("The configured Codex rollout was replaced or truncated")

    def _append_record(self, record: dict) -> None:
        if record.get("type") == "ai-title":
            self.title = record.get("aiTitle")
        if self.kind == "codex" and record.get("type") == "session_meta":
            self._parse = _parse_codex_tui_record if _codex_tui_source(record.get("payload")) else parse_codex_record
        self.messages.extend(self._parse(record))

    def page(self, **kw) -> dict:
        return page(self.messages, self.base, **kw)


class CodexConversation(Transcript):
    """The display-only cursor for a single verified Codex rollout."""

    def __init__(self, path: Path, identity: tuple[int, int]):
        super().__init__(path, "codex_desktop")
        self.source_identity = identity
        self.active_turn: str | None = None

    def _append_record(self, record: dict) -> None:
        payload = record.get("payload")
        if record.get("type") == "event_msg" and isinstance(payload, dict):
            event, turn = payload.get("type"), payload.get("turn_id")
            if isinstance(turn, str) and turn:
                if event == "task_started":
                    self.active_turn = turn
                elif event in ("task_complete", "turn_aborted") and turn == self.active_turn:
                    self.active_turn = None
        for message in parse_codex_desktop_record(record):
            if message["role"] != "user" or not _codex_context_record(message["text"]):
                self.messages.append(message)


def _codex_context_record(text: str) -> bool:
    """Omit standalone context records delivered as user items by the native client."""
    prefix, marker, environment = text.strip().partition("<environment_context>")
    if (not marker or not environment.endswith("</environment_context>")
            or environment.count("</environment_context>") != 1 or "<current_date>" not in environment):
        return False
    prefix = prefix.strip()
    return not prefix or (prefix.startswith("# AGENTS.md instructions for ")
                          and "<INSTRUCTIONS>" in prefix and prefix.endswith("</INSTRUCTIONS>"))


def page(messages: list, base: int = 0, since: int | None = None, before: int | None = None,
         limit: int = PAGE) -> dict:
    """Window over an append-only message list with absolute indices.
    since=N  -> messages N.. (new ones); before=N -> up to `limit` messages before N; neither -> the last `limit`.
    The client keeps `first`/`total`; if `first` != the since it asked for, it must replace its list."""
    total = base + len(messages)
    limit = max(1, min(int(limit), 5000))
    if since is not None and base <= int(since) <= total and total - int(since) <= 2 * limit:
        start, end = int(since), total
    elif before is not None:
        end = max(base, min(int(before), total))
        start = max(base, end - limit)
    else:
        end, start = total, max(base, total - limit)
    return {"messages": messages[start - base:end - base], "first": start, "total": total, "has_more": start > base}


_cache: dict[str, Transcript] = {}


def read(path: Path, kind: str) -> Transcript:
    key = str(path)
    tr = _cache.get(key)
    if tr is None:
        tr = _cache[key] = Transcript(path, kind)
    tr.refresh()
    return tr


def _codex_rollout(thread_id: str) -> tuple[Path, int, tuple[int, int]]:
    if not _is_canonical_uuid(thread_id):
        raise ValueError("Expected a canonical Codex thread ID")
    matches = list((codex_home() / "sessions").glob(f"*/*/*/rollout-*-{thread_id}.jsonl"))
    if len(matches) != 1:
        raise RuntimeError("Could not identify exactly one native rollout for the configured Codex thread")
    path = matches[0]
    with path.open("rb") as stream:
        try:
            meta = json.loads(stream.readline(262144))
        except ValueError:
            raise RuntimeError("The native rollout does not identify the configured Codex thread") from None
        payload = meta.get("payload") if isinstance(meta, dict) else None
        if not isinstance(payload, dict) or meta.get("type") != "session_meta" or payload.get("id") != thread_id:
            raise RuntimeError("The native rollout does not identify the configured Codex thread")
        offset = stream.seek(0, 2)
        stat = os.fstat(stream.fileno())
    return path, offset, (stat.st_dev, stat.st_ino)


def follow_codex_thread(thread_id: str) -> Transcript:
    """Start reading only new messages in one verified native rollout."""
    path, offset, identity = _codex_rollout(thread_id)
    transcript = Transcript(path, "codex_desktop")
    transcript.offset = offset
    transcript.source_identity = identity
    return transcript


def open_codex_conversation(thread_id: str) -> CodexConversation:
    """Open a separate, pinned cursor that also includes the existing history."""
    path, _, identity = _codex_rollout(thread_id)
    return CodexConversation(path, identity)

def recover_codex_exchange(thread_id: str, call_id: str, turn_id: str, prompt_sha256: str, *,
                           include_commentary: bool = False) -> list[dict]:
    """Read only a previously verified AIHub prompt and its completed Codex reply."""
    if not re.fullmatch(r"c\d+-[0-9a-f]{4}", call_id) or str(UUID(turn_id)) != turn_id:
        raise ValueError("Expected a valid AIHub call ID and native Codex turn ID")
    if not re.fullmatch(r"[0-9a-f]{64}", prompt_sha256):
        raise ValueError("Expected the SHA-256 of the verified native prompt")
    if not isinstance(include_commentary, bool):
        raise ValueError("include_commentary must be a boolean")
    transcript = follow_codex_thread(thread_id)
    in_turn = False
    prompt = reply = None
    commentary = []
    with transcript.path.open("rb") as stream:
        stat = os.fstat(stream.fileno())
        if (stat.st_dev, stat.st_ino) != transcript.source_identity:
            raise RuntimeError("The configured Codex rollout was replaced")
        for record in _loads(stream):
            payload = record.get("payload") or {}
            if record.get("type") == "event_msg":
                event = payload.get("type")
                if event == "task_started":
                    if in_turn:
                        break
                    in_turn = payload.get("turn_id") == turn_id
                elif in_turn and event in {"task_complete", "turn_aborted"}:
                    if (event == "task_complete" and payload.get("turn_id") == turn_id and prompt and reply
                            and payload.get("last_agent_message") == reply["text"]):
                        return [prompt, *commentary, reply]
                    break
            if not in_turn:
                continue
            for message in parse_codex_desktop_record(record):
                if message["role"] == "user":
                    if prompt is not None and not message["text"].startswith("[AIHub call "):
                        if include_commentary:
                            raise RuntimeError("Another user message followed the verified AIHub prompt")
                        continue
                    if (prompt is not None or not message["text"].startswith(f"[AIHub call {call_id} ")
                            or hashlib.sha256(message["text"].encode()).hexdigest() != prompt_sha256):
                        raise RuntimeError("The native turn does not match the verified AIHub prompt")
                    prompt = message
                elif message.get("phase") == "final_answer":
                    if prompt is None or reply is not None:
                        raise RuntimeError("The native turn does not contain a unique final reply")
                    reply = message
                elif include_commentary and prompt is not None and reply is None and message.get("phase") == "commentary":
                    commentary.append(message)
    raise RuntimeError("The verified AIHub turn has no confirmed native completion")


def _codex_witness_groups(data: bytes, include_assistant: bool) -> list[list[str]]:
    groups = []
    seen = set()
    for record in _loads(reversed(data.splitlines())):
        if not isinstance(record, dict):
            continue
        for message in parse_codex_desktop_record(record):
            content = message["text"]
            if (message["role"] == "assistant" and not include_assistant) or _AIHUB_CALL_ENVELOPE.match(content):
                continue
            minimum = 64 if message["role"] == "assistant" else 24
            candidates = {}
            for line in content.splitlines():
                # Public text providers often publish prose and inline code as separate nodes.
                for fragment in (line, *line.split(chr(96))[::2]):
                    text = " ".join(fragment.split())
                    if (not minimum <= len(text) <= 400 or text in seen
                            or text.startswith(("<", "#", "{", "[", "AIHUB-RESULT:"))):
                        continue
                    candidates[text] = None
            if candidates:
                group = list(candidates)[:CODEX_WITNESS_LIMIT]
                groups.append(group)
                seen.update(group)
            if len(groups) == CODEX_WITNESS_LIMIT:
                return groups
    return groups


def recent_codex_user_lines(transcript: Transcript, *, include_assistant: bool = False) -> tuple[str, ...]:
    """Distribute a bounded set of exact visible-text witnesses across one verified thread."""
    offset = transcript.offset
    start = max(0, offset - CODEX_WITNESS_RECENT_BYTES)
    with transcript.path.open("rb") as stream:
        stat = os.fstat(stream.fileno())
        if (stat.st_dev, stat.st_ino) != transcript.source_identity or stat.st_size < offset:
            raise RuntimeError("The configured Codex rollout changed during conversation verification")
        stream.seek(start)
        data = stream.read(offset - start)
    if start:
        data = data.partition(b"\n")[2]
    groups = _codex_witness_groups(data, include_assistant)
    witnesses = (text for column in zip_longest(*groups) for text in column if text is not None)
    return tuple(islice(witnesses, CODEX_WITNESS_LIMIT))


# ---- past sessions (history) -------------------------------------------------------------------

_meta_cache: dict[str, tuple] = {}


def _head_tail(p: Path, head: int = 262144, tail: int = 131072) -> tuple[list[bytes], list[bytes]]:
    size = p.stat().st_size
    with open(p, "rb") as f:
        h = f.read(head)
        t = b""
        if size > head:
            f.seek(max(head, size - tail))
            t = f.read()
    hl = h.split(b"\n")
    if size > head:
        hl = hl[:-1]
    tl = t.split(b"\n")[1:] if t else []
    return hl, tl


def _first_user_text(rec_iter, parse) -> str:
    for d in rec_iter:
        for m in parse(d):
            if m["role"] == "user" and m["text"].strip() and m["text"] != "[image]":
                return m["text"].strip()
    return ""


def _loads(lines):
    for line in lines:
        try:
            yield json.loads(line)
        except ValueError:
            continue


def conversation_parts(conversation: object) -> tuple[str, str]:
    if isinstance(conversation, str):
        agent, _, thread_id = conversation.partition(":")
        if agent in {"claude", "codex"} and _is_canonical_uuid(thread_id):
            return agent, thread_id
    raise ValueError("Expected a Claude Code or Codex conversation with a canonical UUID")


def _claude_meta(p: Path) -> dict:
    head, tail = _head_tail(p)
    recs = [d for d in _loads(head) if isinstance(d, dict)]
    cwd = next((d.get("cwd") for d in recs if d.get("cwd")), "")
    matching = [d for d in recs if d.get("type") in {"user", "assistant"} and not d.get("isSidechain")
                and d.get("sessionId") == p.stem and isinstance(d.get("cwd"), str) and Path(d["cwd"]).is_absolute()]
    local = (_is_canonical_uuid(p.stem) and bool(matching)
             and all(d.get("entrypoint") in (None, "cli") for d in matching))
    if local:
        cwd = matching[-1]["cwd"]
    title_records = recs + [d for d in _loads(tail) if isinstance(d, dict)]
    title = next((d["customTitle"] for d in reversed(title_records) if d.get("type") == "custom-title"
                  and isinstance(d.get("customTitle"), str) and d["customTitle"].strip()), None)
    if title is None:
        title = next((d["aiTitle"] for d in reversed(title_records) if d.get("type") == "ai-title"
                      and isinstance(d.get("aiTitle"), str) and d["aiTitle"].strip()), None)
    return {"agent": "claude", "id": p.stem, "cwd": cwd, "title": title,
            "conversation": f"claude:{p.stem}" if local else "",
            "prompt": _first_user_text(recs, parse_claude_record)[:300]}


def _codex_meta(p: Path) -> dict:
    head, _ = _head_tail(p, tail=0)
    recs = [d for d in _loads(head) if isinstance(d, dict)]
    meta = next((d.get("payload") or {} for d in recs if d.get("type") == "session_meta"), {})
    if not isinstance(meta, dict):
        meta = {}
    thread_id = meta.get("id")
    cwd = meta.get("cwd", "")
    source, originator = meta.get("source"), meta.get("originator")
    tui = _codex_tui_source(meta)
    local = (_is_canonical_uuid(thread_id) and p.stem.endswith(f"-{thread_id}")
             and (source == "cli" and originator in (None, "codex_cli_rs")
                  or source is None and originator == "codex_cli_rs"
                  or tui)
             and isinstance(cwd, str) and Path(cwd).is_absolute())
    parse = _parse_codex_tui_record if tui else parse_codex_record
    return {"agent": "codex", "id": thread_id or p.stem.split("-", 1)[-1], "cwd": cwd,
            "conversation": f"codex:{thread_id}" if local else "",
            "title": None, "prompt": _first_user_text(recs, parse)[:300]}


def _conversation_root(agent: str) -> Path:
    return ((claude_home() / "projects") if agent == "claude" else (codex_home() / "sessions")).resolve()


def _history_meta(path: Path, agent: str, stat, codex_titles: dict | None = None) -> dict:
    key = str(path)
    signature = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)
    cached = _meta_cache.get(key)
    if not cached or cached[0] != signature:
        meta = _claude_meta(path) if agent == "claude" else _codex_meta(path)
        cached = _meta_cache[key] = (signature, meta)
    meta = dict(cached[1], path=key, mtime=stat.st_mtime, size=stat.st_size)
    if agent == "codex" and meta["conversation"]:
        meta["title"] = (codex_titles.get(meta["id"]) if codex_titles is not None
                         else codex_conversation_title(meta["id"]))
    return meta


def resolve_conversation(conversation: str) -> dict:
    """Find one exact local CLI transcript without loading or resuming an agent."""
    agent, thread_id = conversation_parts(conversation)
    root = _conversation_root(agent)
    pattern = f"*/{thread_id}.jsonl" if agent == "claude" else f"*/*/*/rollout-*-{thread_id}.jsonl"
    matches = []
    for path in root.glob(pattern):
        try:
            if path.resolve() != path or not path.is_file():
                continue
            meta = _history_meta(path, agent, path.stat())
        except (OSError, ValueError):
            continue
        if meta["conversation"] == conversation:
            matches.append(meta)
    if len(matches) != 1:
        raise ValueError("Could not identify one exact local CLI conversation")
    return matches[0]


def conversation_from_path(path: str) -> dict:
    agent = kind_of(path)
    if agent is None:
        raise ValueError("Not a local agent transcript on this machine")
    source = Path(path).resolve()
    meta = _history_meta(source, agent, source.stat())
    verified = resolve_conversation(meta["conversation"])
    if Path(verified["path"]) != source:
        raise ValueError("The transcript is not the exact local CLI conversation")
    return verified


def history(limit: int = 100) -> list[dict]:
    """Past Claude Code and Codex sessions on this machine, newest first."""
    files = [(p, "claude") for p in _conversation_root("claude").glob("*/*.jsonl")]
    files += [(p, "codex") for p in _conversation_root("codex").glob("*/*/*/rollout-*.jsonl")]
    stats = []
    for p, kind in files:
        try:
            if p.resolve() != p or not p.is_file():
                continue
            st = p.stat()
        except OSError:
            continue
        if st.st_size > 0:
            stats.append((st.st_mtime, st.st_size, p, kind, st))
    stats.sort(key=lambda item: item[:4], reverse=True)
    out = []
    codex_titles = None
    for _, _, path, agent, stat in stats[:limit]:
        if agent == "codex" and codex_titles is None:
            codex_titles = _codex_title_index()
        try:
            meta = _history_meta(path, agent, stat, codex_titles)
        except (OSError, ValueError):
            continue
        if not meta["prompt"] and not meta["title"]:
            continue  # empty session (opened and closed without a message)
        out.append(meta)
    return out


def kind_of(path: str) -> str | None:
    """'claude' / 'codex' if path is a session log under this machine's agent homes, else None."""
    p = Path(path).resolve()
    if (claude_home() / "projects").resolve() in p.parents and p.suffix == ".jsonl":
        return "claude"
    if (codex_home() / "sessions").resolve() in p.parents and p.name.startswith("rollout-"):
        return "codex"
    return None
