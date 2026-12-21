"""Search and read local Codex history by native ID, without copying transcripts."""
from __future__ import annotations

from collections import deque
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from typing import BinaryIO

from . import transcripts
from .chat_context import _normalize, _one_line
from .chat_uploads import STAGING_NAME

_LINE_BYTES = 4 * 1024 * 1024
_PAGE_CHARS = 64_000
_UNAVAILABLE = "Cannot identify a unique local Codex conversation."
_CONTEXT = transcripts._SKIP_USER_PREFIXES + (
    "# AGENTS.md instructions", "<environment_context>", "<INSTRUCTIONS>", "<subagent_notification>",
    "<turn_aborted>", "<permissions instructions>", "<skills_instructions>", "<app-context>",
    "<user_shell_command>", "<collaboration_mode>", "<context_summary>", "[AIHub call ",
)
_SECRETS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    r"|\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AIza|ya29\.)[\w.-]{12,}"
    r"|\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]+"
    r"|\bBearer\s+[\w.+/=-]+"
    r"|\b[\w-]{0,48}(?:api[_-]?key|token|password|secret|authorization)['\"]?\s*[:=]\s*['\"]?"
    r"(?:(?:Bearer|Basic)\s+)?[^\s'\",;}&]+",
    re.I,
)


def redact_credentials(text: str) -> str:
    return _SECRETS.sub("[redacted]", text)


_FILE_IDS = re.compile(r"-([0-9a-f-]{36})(?:_([0-9a-f-]{36}))?\.jsonl$")


def _paths(thread_id: str | None = None) -> dict[str, dict[str, Path]]:
    """Group rollout-...-THREAD[_SEGMENT].jsonl by the public thread ID only."""
    home = transcripts.codex_home().resolve()
    found, ambiguous = {}, set()
    for folder, pattern in (("sessions", "*/*/*/"), ("archived_sessions", "")):
        root = home / folder
        if root.is_symlink():
            continue
        for path in root.glob(pattern + "rollout-*-" + (thread_id + "*" if thread_id else "*") + ".jsonl"):
            match = _FILE_IDS.search(path.name)
            if not match:
                continue
            uid, suffix = match.groups()
            if (thread_id and uid != thread_id) or not transcripts._is_canonical_uuid(uid):
                continue
            key = suffix or uid
            group = found.setdefault(uid, {})
            if key in group or not transcripts._is_canonical_uuid(key) or suffix == uid:
                ambiguous.add(uid)
            group[key] = path
    return {uid: group for uid, group in found.items() if uid not in ambiguous and uid in group}


def _indexed_tip(uid: str, files: dict[str, Path]) -> str | None:
    """Use the native index only to select among verified filenames. Never open a path supplied by SQLite."""
    home = transcripts.codex_home().resolve()
    indices = [p for p in home.glob("state_*.sqlite") if p.stem[6:].isdigit() and not p.is_symlink()]
    if not indices:
        return None
    db = max(indices, key=lambda p: int(p.stem[6:]))
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as conn:
            conn.execute("PRAGMA query_only=ON")
            row = conn.execute("SELECT rollout_path FROM threads WHERE id=?", (uid,)).fetchone()
    except sqlite3.Error as error:
        # Don't guess the active branch while the native index is temporarily inaccessible.
        raise ValueError(_UNAVAILABLE) from error
    if not row:
        return None
    for key, path in files.items():
        if str(path) == row[0]:
            return key
    raise ValueError(_UNAVAILABLE)


def _origin(meta: dict) -> tuple[str, bool]:
    """Return the client family and whether it uses legacy event messages."""
    source, origin = meta.get("source"), meta.get("originator")
    if meta.get("thread_source") not in (None, "user") or meta.get("model") == "codex-auto-review":
        raise ValueError(_UNAVAILABLE)
    if source == "vscode" and origin == "Codex Desktop":
        return "desktop", False
    if transcripts._codex_tui_source(meta):
        return "cli", False
    if ((source == "cli" and origin in (None, "codex_cli_rs")) or
            (source is None and origin == "codex_cli_rs")):
        return "cli", True
    raise ValueError(_UNAVAILABLE)


def _title_index() -> dict:
    index = transcripts.codex_home() / "session_index.jsonl"
    return transcripts._codex_title_index() if index.is_file() and not index.is_symlink() else {}


def _safe_title(titles: dict, uid: str) -> str:
    return _one_line(redact_credentials(titles.get(uid, "")), 240)


@dataclass
class _Part:
    key: str
    stream: BinaryIO
    stat: os.stat_result
    source: str
    legacy: bool
    cwd: str
    parent: str = ""
    offset: int = 0
    ordinal: int = 0


def _part(stack, uid, key, path):
    st = path.lstat()
    if path.resolve() != path or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError(_UNAVAILABLE)
    stream = stack.enter_context(path.open("rb"))
    if not os.path.samestat(st, os.fstat(stream.fileno())):
        raise ValueError(_UNAVAILABLE)
    head = json.loads(stream.readline(_LINE_BYTES))
    meta = head.get("payload") if isinstance(head, dict) and head.get("type") == "session_meta" else None
    if not isinstance(meta, dict) or meta.get("id") != uid or meta.get("session_id", uid) != uid:
        raise ValueError(_UNAVAILABLE)
    source, legacy = _origin(meta)
    cwd = meta["cwd"] if isinstance(meta.get("cwd"), str) else ""
    if key == uid:
        return _Part(key, stream, st, source, legacy, cwd)
    base = meta.get("history_base")
    if not isinstance(base, dict) or not transcripts._is_canonical_uuid(base.get("thread_id")):
        raise ValueError(_UNAVAILABLE)
    offset, ordinal = base.get("end_byte_offset"), base.get("end_ordinal_exclusive")
    if type(offset) is not int or offset < 0 or type(ordinal) is not int or ordinal < 0:
        raise ValueError(_UNAVAILABLE)
    return _Part(key, stream, st, source, legacy, cwd, base["thread_id"], offset, ordinal)


def _chain(stack, uid, files):
    """Only same-thread ancestors. Rollbacks can leave several branches on disk."""
    tip = _indexed_tip(uid, files) if len(files) > 1 else uid
    parts = {}
    if tip is None:
        # An exported history may lack the native index. Accept one complete linear chain only.
        parts = {key: _part(stack, uid, key, path) for key, path in files.items()}
        leaves = files.keys() - {part.parent for part in parts.values()}
        if len(leaves) != 1:
            raise ValueError(_UNAVAILABLE)
        tip = leaves.pop()
    seen, chain = set(), []
    key = tip
    while key in files and key not in seen:
        seen.add(key)
        part = parts.get(key) or _part(stack, uid, key, files[key])
        if chain and (chain[-1].offset > part.stat.st_size or chain[-1].ordinal < part.ordinal):
            raise ValueError(_UNAVAILABLE)
        chain.append(part)
        if key == uid:
            if parts and len(parts) != len(chain):
                raise ValueError(_UNAVAILABLE)
            return chain[::-1]
        key = part.parent
    raise ValueError(_UNAVAILABLE)


def _check_prefix(stream, stop, lines):
    """A split must point at a complete record at exactly the inherited ordinal."""
    start = stream.tell()
    stream.seek(0)
    remaining = stop
    while remaining:
        chunk = stream.read(min(remaining, 256 * 1024))
        if not chunk:
            raise ValueError(_UNAVAILABLE)
        remaining -= len(chunk)
        lines -= chunk.count(b"\n")
        if not remaining and not chunk.endswith(b"\n"):
            raise ValueError(_UNAVAILABLE)
    if lines != 0:
        raise ValueError(_UNAVAILABLE)
    stream.seek(start)


def _joined(chain):
    # Deferred until View or an explicit text search. Browsing only inspects headers and file stats.
    for parent, child in zip(chain, chain[1:]):
        _check_prefix(parent.stream, child.offset, child.ordinal - parent.ordinal)
    for i, part in enumerate(chain):
        stop = chain[i + 1].offset if i + 1 < len(chain) else part.stat.st_size
        if stop:
            yield from _messages(part.stream, part.legacy, stop)


def _workspace_dir(chain: list[_Part], workspace: Path) -> str | None:
    """Use a browser link base only when all verified segments agree on a workspace directory."""
    cwd = chain[0].cwd
    if not cwd or any(part.cwd != cwd for part in chain):
        return None
    try:
        directory = Path(cwd)
        relative = directory.relative_to(workspace)
        if ".." in relative.parts or relative.is_relative_to(STAGING_NAME):
            return None
        if directory.resolve(strict=True) == directory and directory.is_dir():
            return "/".join(relative.parts)
    except (OSError, RuntimeError, ValueError):
        pass  # An invalid directory must not hide an otherwise readable conversation.
    return None


@contextmanager
def _open(uid: str, files: dict[str, Path], title: str, *, live: bool = False, workspace: Path | None = None):
    try:
        with ExitStack() as stack:
            chain = _chain(stack, uid, files)
            head = chain[-1]
            title = title or f"Untitled · {uid[:8]}"
            info = {"id": uid, "title": title, "source": head.source, "mtime": head.stat.st_mtime}
            if workspace is not None:
                directory = _workspace_dir(chain, workspace)
                if directory is not None:
                    info["workspace_dir"] = directory
            if live:
                lineage = [(p.key, p.stat.st_dev, p.stat.st_ino, p.offset, p.ordinal) for p in chain]
                version = [(p.stat.st_size, p.stat.st_mtime_ns, p.stat.st_ctime_ns) for p in chain]
                info["lineage"] = hashlib.blake2s(repr(lineage).encode(), digest_size=12).hexdigest()
                signature = (lineage, version, title)
                info["revision"] = hashlib.blake2s(repr(signature).encode(), digest_size=12).hexdigest()
                info["updated"] = head.stat.st_mtime
            yield info, _joined(chain)
    except (OSError, RuntimeError, ValueError) as error:
        raise ValueError(_UNAVAILABLE) from error


def _user_text(text: str) -> str:
    if text.startswith(_CONTEXT) or transcripts._codex_context_record(text):
        return ""
    text = re.split(r"(?m)^\[AIHub (?:memory\]|task (?:status\]|context:))", text, 1)[0].strip()
    if re.match(r"^\[AIHub task T-\d+\]", text):
        parts = re.split(r"(?m)^Scope: [^\n]*\n", text, 1)
        text = parts[1].strip() if len(parts) == 2 else ""
        if text.startswith("Don't start on the task yet."):
            return ""
    return text


def _messages(stream, legacy, stop):
    def bounded_line():
        return stream.readline(min(_LINE_BYTES, max(0, stop - stream.tell())))

    while line := bounded_line():
        if not line.endswith(b"\n"):
            # Bound memory even for huge tool results or a partial write.
            while line and not line.endswith(b"\n"):
                line = bounded_line()
            continue
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue
        payload = record.get("payload") if isinstance(record, dict) else None
        if (not isinstance(payload, dict) or payload.get("phase") not in (None, "final_answer")
                or payload.get("channel") not in (None, "final") or payload.get("recipient") not in (None, "all")):
            continue
        if legacy:
            if record.get("type") != "event_msg" or not isinstance(payload.get("message"), str):
                continue
            messages = transcripts.parse_codex_record(record)
        else:
            messages = transcripts.parse_codex_desktop_record(record)
        for m in messages:
            text = m["text"].strip()
            if m["role"] == "user":
                if m.get("image_count"):
                    # Desktop wraps attached image bytes with two text items containing the local file path.
                    text = re.sub(r'(?m)^<image(?: [^\n]*)?>\n</image>[ \t]*$', "", text).strip() or "[image]"
                text = _user_text(text)
            if text:
                ts = m.get("ts")
                yield {"role": m["role"], "text": transcripts._clip(redact_credentials(text)),
                       "ts": ts if isinstance(ts, str) and re.fullmatch(r"[0-9T:Z.+-]{10,40}", ts) else None}


def _thread(thread_id: str, *, live: bool = False, workspace: Path | None = None):
    if not transcripts._is_canonical_uuid(thread_id):
        raise ValueError("Choose a valid Codex thread ID.")
    path = _paths(thread_id).get(thread_id)
    if not path:
        raise ValueError(_UNAVAILABLE)
    return _open(thread_id, path, _safe_title(_title_index(), thread_id), live=live, workspace=workspace)


def describe(thread_id: str) -> dict:
    with _thread(thread_id) as (info, _):
        return info


def live_metadata(thread_ids: list[str]) -> dict[str, dict]:
    """Refresh linked headers in a single traversal. Never follow an unrelated chat with the same title."""
    ids = {uid for uid in thread_ids if transcripts._is_canonical_uuid(uid)}
    if not ids:
        return {}
    paths = _paths(next(iter(ids)) if len(ids) == 1 else None)
    titles, found = _title_index(), {}
    for uid in ids.intersection(paths):
        try:
            with _open(uid, paths[uid], _safe_title(titles, uid), live=True) as (info, _):
                found[uid] = info
        except ValueError:
            continue
    return found


def _limit(value: int, maximum: int) -> int:
    if type(value) is not int or value < 1:
        raise ValueError("Use a positive integer for limit.")
    return min(value, maximum)


def read(thread_id: str, before: int | None = None, limit: int = 40, *, workspace: Path | None = None) -> dict:
    """Page public messages backwards using first as the next exclusive before index."""
    count = _limit(limit, 80)
    if before is not None and (type(before) is not int or before < 0):
        raise ValueError("Use a non-negative message index.")
    page = deque()
    total = size = 0
    with _thread(thread_id, live=True, workspace=workspace) as (info, messages):
        for total, message in enumerate(messages, 1):
            if before is not None and total > before:
                continue
            page.append(message)
            size += len(message["text"])
            while len(page) > count or size > _PAGE_CHARS:
                size -= len(page.popleft()["text"])
    end = min(total, before) if before is not None else total
    first = end - len(page)
    return dict(info, messages=list(page), total=total, first=first, has_more=first > 0)


def browse() -> list[dict]:
    """List eligible local chats for the web picker without reading message bodies."""
    titles, items = _title_index(), []
    for uid, path in _paths().items():
        try:
            with _open(uid, path, _safe_title(titles, uid)) as (info, _):
                items.append(info)
        except ValueError:
            continue
    return sorted(items, key=lambda item: (-item["mtime"], item["id"]))


def search(query: str, limit: int = 15, *, content: bool = False) -> list[dict]:
    """Search title words or IDs. Search public text only on an explicit content request."""
    count = _limit(limit, 30)
    if not isinstance(query, str) or len(query) > 240 or not (needle := _normalize(query)):
        raise ValueError("Enter search terms up to 240 characters.")
    if type(content) is not bool:
        raise ValueError("Choose whether to search message text.")
    titles, results = _title_index(), []
    terms = needle.split()
    for uid, path in _paths().items():
        display = _safe_title(titles, uid)
        title = _normalize(display)
        by_id = len(needle) >= 8 and uid.startswith(needle)
        title_match = all(term in title for term in terms)
        if not by_id and not title_match and not content:
            continue
        try:
            with _open(uid, path, display) as (info, messages):
                if by_id or title_match:
                    rank = 0 if by_id or title == needle else 1
                else:
                    for message in messages:
                        line = " ".join(message["text"].split())
                        normal = _normalize(line)
                        if all(term in normal for term in terms):
                            start = max(0, normal.find(terms[0]) - 60)
                            info["snippet"] = _one_line(line[start:], 180)
                            break
                    else:
                        continue
                    rank = 2
                results.append((rank, -info["mtime"], uid, info))
        except ValueError:
            continue
    return [r[-1] for r in sorted(results)[:count]]
