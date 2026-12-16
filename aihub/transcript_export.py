"""Incremental export of displayable messages from native agent logs."""
from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

from . import transcripts

PAGE_BYTES = 4 * 1024 * 1024
PAGE_RECORDS = 1024
MAX_RECORD_BYTES = 64 * 1024 * 1024
MAX_METADATA_BYTES = 256 * 1024
WITNESS_BYTES = 4096


def _locations():
    return (
        ((transcripts.claude_home() / "projects").resolve(), "*/*.jsonl", "claude", False),
        ((transcripts.codex_home() / "sessions").resolve(), "*/*/*/rollout-*.jsonl", "codex", False),
        ((transcripts.codex_home() / "archived_sessions").resolve(), "rollout-*.jsonl", "codex", True),
    )


def _regular(path: Path) -> os.stat_result:
    source = path.lstat()
    if not stat.S_ISREG(source.st_mode):  # also rejects symlinks out of the agents' log folders
        raise ValueError("The history source must be a regular native transcript.")
    return source


def _identity(path: Path, agent: str, native_id: object) -> str:
    if not transcripts._is_canonical_uuid(native_id):
        return ""
    matches = path.stem == native_id if agent == "claude" else path.stem.endswith(f"-{native_id}")
    return f"{agent}:{native_id}" if matches else ""


def history_catalog() -> list[dict]:
    titles = transcripts._codex_title_index()
    rows = {}
    for root, pattern, agent, archived in _locations():
        for path in root.glob(pattern):
            try:
                source = _regular(path)
                if not source.st_size:
                    continue
                meta = transcripts._history_meta(path, agent, source, titles)
            except (OSError, ValueError, TypeError, AttributeError):
                continue
            identity = _identity(path, agent, meta["id"])
            if not identity:
                continue
            if agent == "codex":
                meta["title"] = titles.get(meta["id"]) or meta["title"]
                if not meta["conversation"]:
                    try:
                        with path.open("rb") as stream:
                            parser = _parser(stream, path, agent)
                    except (OSError, ValueError):
                        continue
                    if parser is _parse_desktop:
                        identity = f"codex_desktop:{meta['id']}"
            previous = rows.get(identity)
            if previous is None or (not archived, meta["mtime"], meta["path"]) > (
                not previous["archived"], previous["mtime"], previous["path"]
            ):
                rows[identity] = dict(meta, archived=archived, history_identity=identity)
    return sorted(rows.values(), key=lambda row: (row["mtime"], row["path"]), reverse=True)


def _locate(path: str) -> tuple[Path, str, os.stat_result]:
    if not isinstance(path, str) or not path:
        raise ValueError("Choose a native history path.")
    file = Path(path)
    if ".." in file.parts:
        raise ValueError("The path is outside the native history directories.")
    for root, pattern, agent, _ in _locations():
        if not file.is_relative_to(root):
            continue
        relative = file.relative_to(root)
        if len(relative.parts) == pattern.count("/") + 1 and relative.match(pattern):
            return file, agent, _regular(file)
    raise ValueError("The path is outside the native history directories.")


def _parse_desktop(record: dict) -> list[dict]:
    return [message for message in transcripts.parse_codex_desktop_record(record)
            if message["role"] != "user" or not transcripts._codex_context_record(message["text"])]


def _parse_tui(record: dict) -> list[dict]:
    if record.get("type") != "response_item":
        return []
    messages = _parse_desktop(record)
    if not messages:
        return transcripts.parse_codex_record(record)
    return [dict(message, text=transcripts._clip(message["text"])) for message in messages
            if message["role"] != "user" or not message["text"].lstrip().startswith(transcripts._SKIP_USER_PREFIXES)]


def _parser(stream, path: Path, agent: str):
    if agent == "claude":
        if not _identity(path, agent, path.stem):
            raise ValueError("The source does not identify a saved Claude chat.")
        return transcripts.parse_claude_record

    meta = next(transcripts._loads([stream.readline(MAX_METADATA_BYTES)]), None)
    payload = meta.get("payload") if isinstance(meta, dict) and meta.get("type") == "session_meta" else None
    if not isinstance(payload, dict) or not _identity(path, agent, payload.get("id")):
        raise ValueError("The source does not identify a saved Codex chat.")
    source, originator = payload.get("source"), payload.get("originator")
    if source == "vscode" and originator == "codex-tui":
        return _parse_tui
    if (source == "cli" and originator in (None, "codex_cli_rs")) or (
        source is None and originator == "codex_cli_rs"
    ):
        return transcripts.parse_codex_record
    return _parse_desktop


def _witness(stream) -> str:
    """Fingerprint of the file's first bytes: a different value means the log was replaced or rewritten."""
    stream.seek(0)
    return hashlib.sha256(stream.read(WITNESS_BYTES)).hexdigest()


def history_export(path: str, cursor=None) -> dict:
    """One page of displayable messages after `cursor` (None = from the start).

    Returns {messages, cursor, reset, done}; `reset` means the old cursor no longer fits and the caller must drop what
    it saved before. A final line without newline is still being written and is left for the next call.
    """
    file, agent, _ = _locate(path)
    with file.open("rb") as stream:
        parse = _parser(stream, file, agent)
        size = os.fstat(stream.fileno()).st_size
        witness = _witness(stream)
        start = cursor.get("offset", 0) if isinstance(cursor, dict) else 0
        reset = bool(cursor) and (cursor.get("witness") != witness or not isinstance(start, int) or start > size)
        if reset or not cursor:
            start = 0
        stream.seek(start)
        offset, messages, done = start, [], False
        for _ in range(PAGE_RECORDS):
            if offset >= size or offset - start >= PAGE_BYTES:
                break
            line = stream.readline(min(size - offset, MAX_RECORD_BYTES + 1))
            if not line.endswith(b"\n"):
                done = True
                break
            offset += len(line)
            try:
                record = json.loads(line)
                if isinstance(record, dict):
                    messages.extend(parse(record))
            except (ValueError, TypeError, AttributeError, RecursionError):
                continue
    return {"messages": messages, "cursor": {"offset": offset, "witness": witness},
            "reset": reset, "done": done or offset >= size}
