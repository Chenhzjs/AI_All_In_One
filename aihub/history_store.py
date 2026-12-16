"""Copies of the nodes' native chat histories, kept in the workspace (`history/`).

Each chat is `history/<key>.jsonl` (one displayable message per line) plus `history/<key>.json`:
`{node, meta, cursor, total, size, revision, saved_at}`. The sidecar is written after the messages, so after a crash the
JSONL may hold a few uncommitted lines past `size`; the next append truncates them away.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import os
import threading
import time
import uuid
from pathlib import Path


def _line(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8", "backslashreplace")


def _key(node: str, meta: dict) -> str:
    # Prefer the agent's own conversation id: the same chat can move to another file (e.g. archived Codex logs).
    source = meta.get("history_identity") or meta.get("conversation") or meta["path"]
    return hashlib.sha256(_line([node, meta.get("agent"), source])).hexdigest()


def _write_json(path: Path, value: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(_line(value))
    os.replace(tmp, path)


class HistoryStore:
    def __init__(self, root: Path, directory: Path | None = None):
        """Copies live in `directory` (the hub's private folder); `root/history` is where older versions kept them
        inside the shared workspace, where every agent could read other projects' chats. They are moved over once."""
        legacy = Path(root).resolve() / "history"
        self.directory = Path(directory).resolve() if directory else legacy
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.directory != legacy and legacy.is_dir():
            for path in legacy.iterdir():
                if path.suffix in (".json", ".jsonl") and not (self.directory / path.name).exists():
                    shutil.move(str(path), self.directory / path.name)
            try:
                legacy.rmdir()  # only when empty: anything else someone put there stays
            except OSError:
                pass
        self._lock = threading.Lock()  # used from worker threads
        self._records: dict[str, dict] = {}
        for path in self.directory.glob("*.json"):
            try:
                record = json.loads(path.read_bytes())
                if {"node", "meta", "cursor", "total", "size"} <= set(record):
                    self._records[path.stem] = record
            except (OSError, ValueError):
                continue  # unreadable sidecar: that chat is exported again from scratch

    def position(self, node: str, meta: dict) -> dict | None:
        """Cursor to continue exporting this chat from, or None to start over."""
        with self._lock:
            record = self._records.get(_key(node, meta))
            return record["cursor"] if record and record["meta"]["path"] == meta["path"] else None

    def append(self, node: str, meta: dict, page: dict, *, prior=None) -> None:
        """Add one exported page. `page` is {messages, cursor, reset, done} from transcript_export."""
        key = _key(node, meta)
        with self._lock:
            record = self._records.get(key)
            if record and record["meta"]["path"] != meta["path"]:
                record = None
            if (record["cursor"] if record else None) != prior:
                raise ValueError("The transcript export cursor changed during sync.")
            if page["reset"]:
                record = None
            # A new revision tells clients that earlier message indices are no longer valid.
            size, total, revision = ((record["size"], record["total"], record.get("revision", ""))
                                     if record else (0, 0, uuid.uuid4().hex))
            log = self.directory / f"{key}.jsonl"
            with log.open("r+b" if log.exists() else "wb") as f:
                f.truncate(size)
                f.seek(size)
                for message in page["messages"]:
                    size += f.write(_line(message))
                    total += 1
            record = {"node": node, "meta": meta, "cursor": page["cursor"], "total": total, "size": size,
                      "revision": revision, "saved_at": time.time()}
            _write_json(self.directory / f"{key}.json", record)
            self._records[key] = record

    def prune(self, keep) -> int:
        """Delete saved chats for which keep(node, meta) is false (e.g. not part of an AIHub project)."""
        with self._lock:
            gone = [k for k, r in self._records.items() if not keep(r["node"], r["meta"])]
            for key in gone:
                del self._records[key]
                for suffix in (".json", ".jsonl"):
                    (self.directory / f"{key}{suffix}").unlink(missing_ok=True)
        return len(gone)

    def versions(self, node: str) -> dict:
        """{path: meta} of what is saved, so unchanged chats are skipped."""
        with self._lock:
            return {r["meta"]["path"]: r["meta"] for r in self._records.values() if r["node"] == node}

    def list(self, node: str | None = None, query: str = "", limit: int = 120, offset: int = 0) -> list[dict]:
        query = query.casefold().strip()
        with self._lock:
            rows = [dict(r["meta"], node=r["node"], saved=True, saved_at=r["saved_at"])
                    for r in self._records.values() if node is None or r["node"] == node]
        if query:
            rows = [row for row in rows if any(query in str(row.get(k) or "").casefold()
                                               for k in ("title", "prompt", "cwd", "node", "agent"))]
        rows.sort(key=lambda row: (-row.get("mtime", 0), row["node"], row["path"]))
        return rows[max(0, offset):max(0, offset) + max(1, limit)]

    def get(self, node: str, path: str, before: int | None = None, limit: int = 150) -> dict | None:
        return self._page(node, lambda meta: meta["path"] == path, before, limit)

    def find(self, node: str, conversation: str, before: int | None = None, limit: int = 150) -> dict | None:
        if not conversation:
            return None
        return self._page(node, lambda meta: conversation in (meta.get("conversation"), meta.get("history_identity")),
                          before, limit)

    def _page(self, node: str, match, before: int | None, limit: int) -> dict | None:
        with self._lock:
            found = [(k, r) for k, r in self._records.items() if r["node"] == node and match(r["meta"])]
            if not found:
                return None
            key, record = max(found, key=lambda kr: kr[1]["saved_at"])
            try:
                with (self.directory / f"{key}.jsonl").open("rb") as f:
                    lines = f.read(record["size"]).splitlines()
            except OSError:
                return None
        total = record["total"]
        end = total if before is None else min(max(before, 0), total)
        first = max(0, end - min(max(limit, 1), 5000))
        return {"messages": [json.loads(line) for line in lines[first:end]], "title": record["meta"].get("title"),
                "node": node, "saved": True, "saved_at": record["saved_at"], "revision": record.get("revision", ""),
                "first": first, "total": total, "has_more": first > 0}
