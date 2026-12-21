"""Identify local Antigravity CLI chats by their native SQLite index and UUID.

Several sessions can share a working directory. Only the exact UUID links the
summary to its JSONL file. The desktop app has a separate storage directory.
"""
from __future__ import annotations

import json
import sqlite3
import stat
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname
from uuid import UUID

_LOG_DIR = Path(".system_generated", "logs")
_LOGS = ("transcript_full.jsonl", "transcript.jsonl")


def home() -> Path:
    return Path.home().resolve() / ".gemini" / "antigravity-cli"


def _uuid(value) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def _regular(path: Path) -> bool:
    try:
        info = path.lstat()
        return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and path.resolve(strict=True) == path
    except (OSError, RuntimeError, ValueError):
        return False


def _log(thread: str) -> Path | None:
    folder = home() / "brain" / thread / _LOG_DIR
    for filename in _LOGS:
        path = folder / filename
        if _regular(path):
            return path
    return None


def thread_id(path: Path | str) -> str | None:
    """Extract a UUID only from the selected CLI transcript, never from an arbitrary filename."""
    try:
        file = Path(path)
        relative = file.relative_to(home() / "brain")
    except (TypeError, ValueError):
        return None
    if len(relative.parts) != 4 or relative.parent.name != "logs" or file.name not in _LOGS:
        return None
    thread = relative.parts[0]
    return thread if _uuid(thread) and _log(thread) == file else None


def _workspace(raw) -> str:
    try:
        uris = json.loads(raw)
        if not isinstance(uris, list) or not uris or not isinstance(uris[0], str):
            return ""
        uri = urlsplit(uris[0])
        if uri.scheme != "file" or uri.netloc not in ("", "localhost") or uri.query or uri.fragment:
            return ""
        cwd = Path(url2pathname(uri.path))
        if cwd.is_absolute() and ".." not in cwd.parts and "\0" not in str(cwd):
            return str(cwd)
    except (ValueError, TypeError, RecursionError):
        pass
    return ""


def _signature(path: Path) -> tuple:
    if not _regular(path):
        raise ValueError("Not a local Antigravity CLI index")
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


@lru_cache(maxsize=2)
def _index(path: Path, signature: tuple) -> dict:
    # The CLI writes SQLite in parallel. A short read-only query also sees commits in its WAL.
    try:
        return _query(path.as_uri() + "?mode=ro")
    except sqlite3.OperationalError:
        # Idle WAL-mode databases may require sidecar creation even with mode=ro.
        # Only fall back to a single-file snapshot when there is no journal to replay.
        if len(signature) != 1 or any(path.parent.glob(path.name + "-*")):
            raise
        rows = _query(path.as_uri() + "?mode=ro&immutable=1")
        if _signature(path) != signature[0] or any(path.parent.glob(path.name + "-*")):
            raise ValueError("Antigravity updated its summary during a snapshot")
        return rows


def _query(uri: str) -> dict:
    with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as db:
        db.execute("PRAGMA trusted_schema = OFF")
        rows = db.execute("""
            SELECT conversation_id, workspace_uris, title, status, not_fully_idle
            FROM conversation_summaries
            WHERE app_data_dir = 'antigravity-cli' AND source IN ('', 'cli')
              AND parent_conversation_id = '' AND nesting_depth = 0
        """)
        result = {}
        for thread, uris, title, status, active in rows:
            if _uuid(thread) and (cwd := _workspace(uris)):
                result[thread] = {"id": thread, "agent": "agy", "conversation": f"agy:{thread}",
                                  "cwd": cwd, "title": title if isinstance(title, str) else "",
                                  "status": status, "not_fully_idle": bool(active)}
        return result


def _summaries() -> dict:
    path = home() / "conversation_summaries.db"
    try:
        signature = [_signature(path)]
        for suffix in ("-wal", "-shm", "-journal"):
            companion = path.with_name(path.name + suffix)
            if companion.exists() or companion.is_symlink():
                signature.append((suffix, _signature(companion)))
        return _index(path, tuple(signature))
    except (OSError, ValueError, sqlite3.Error):
        return {}


def lookup(thread: str) -> dict | None:
    """Return one verified top-level CLI chat, or None if its files are not ready."""
    if _uuid(thread) and (row := _summaries().get(thread)) and (path := _log(thread)):
        return dict(row, path=str(path))
    return None


def catalog() -> dict[str, dict]:
    return {key: dict(row, path=str(path)) for key, row in _summaries().items() if (path := _log(key))}
