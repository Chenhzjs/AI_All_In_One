"""Original file references for the single-Mac CLI. No file contents or public download route."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import os
from pathlib import Path
import secrets
import stat
import time
import unicodedata

from aiohttp import web

from . import mac_picker


_RESELECT = "The original file changed or is unavailable. Select it again or upload a copy."
_CHANGED = "The agent chat changed. Select the files again for this conversation."
_EXPIRED = "The original file reference expired. Select the file again."
_MAX_REFS = 2048
_LIFETIME = 24 * 60 * 60


@dataclass(frozen=True)
class Original:
    path: str
    device: int
    inode: int
    size: int
    modified: int

    @classmethod
    def inspect(cls, value, data, workspace):
        if not isinstance(value, str) or not value.startswith("/") or not value.isprintable():
            raise ValueError(_RESELECT)
        path = Path(value)
        try:
            # Canonicalize macOS aliases like /var -> /private/var. Keep the same name and inode.
            if path.is_symlink() or ".." in path.parts:
                raise ValueError(_RESELECT)
            path = path.resolve(strict=True)
            info = path.stat()
            if (not stat.S_ISREG(info.st_mode) or not str(path).isprintable()
                    or (path.is_relative_to(data) and not path.is_relative_to(workspace))
                    or not os.access(path, os.R_OK)):
                raise ValueError(_RESELECT)
            return cls(str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        except (OSError, RuntimeError, UnicodeError):
            raise ValueError(_RESELECT) from None

    def matches(self, hint):
        name = hint.get("name")
        return (isinstance(name, str)
                and unicodedata.normalize("NFC", name) == unicodedata.normalize("NFC", Path(self.path).name)
                and type(hint.get("size")) is int and self.size == hint["size"]
                and type(hint.get("lastModified")) is int and self.modified // 1_000_000 == hint["lastModified"])


class OriginalFiles:
    """Shared in memory by the local hub and its in-process node. IDs cannot name an arbitrary path."""

    def __init__(self, hub):
        self.hub = hub
        self.data = hub.data.resolve()
        self.workspace = hub.root
        self.refs = OrderedDict()
        self.picking = False

    def register(self, app):
        app.router.add_post("/api/local-files/pick", self.pick)
        app.router.add_post("/api/local-files/match", self.match)

    def target(self, panes, session):
        pane = next((p for p in panes if p.get("id") == session), None)
        if (not pane or pane.get("kind") != "tmux" or not pane.get("is_agent")
                or pane.get("agent") not in ("codex", "agy", "claude") or pane.get("isolation_id")
                or self.hub.isolation.identify("mac", session) or not pane.get("cwd")
                or Path(pane["cwd"]).resolve().is_relative_to(self.hub.isolation.base)):
            raise ValueError("Choose a regular local agent for originals. Use Review files for isolated Claude.")
        # Include the native log identity so reusing a tmux pane doesn't carry over a selection.
        return session, pane["agent"], pane.get("transcript"), pane["cwd"]

    async def live(self, session):
        if (not isinstance(session, str) or not session.startswith("tmux:")
                or self.hub.node("mac").info.get("original_files") is not True):
            raise ValueError("Original paths are unavailable. Upload a copy instead.")
        return self.target(await self.hub.list_sessions("mac"), session)

    def _inspect(self, paths, *, hints=False):
        records = []
        for item in paths:
            try:
                if hints and not isinstance(item, dict):
                    raise ValueError(_RESELECT)
                file = Original.inspect(item.get("path") if hints else item, self.data, self.workspace)
                records.append(file if not hints or file.matches(item) else None)
            except ValueError:
                if not hints:
                    raise
                records.append(None)
        return records

    def _issue(self, target, records):
        results = []
        now = time.monotonic()
        for file in records:
            if file is None:
                results.append(None)
                continue
            key = "local-" + secrets.token_hex(16)
            self.refs[key] = (now, target, file)
            results.append(dict(id=key, name=Path(file.path).name, path=file.path, size=file.size))
        while self.refs and (len(self.refs) > _MAX_REFS or now - next(iter(self.refs.values()))[0] >= _LIFETIME):
            self.refs.popitem(last=False)
        return web.json_response({"files": results}, headers={"Cache-Control": "no-store"})

    async def pick(self, req):
        body = await req.json()
        if not isinstance(body, dict) or set(body) != {"session"}:
            raise ValueError("Choose a local chat.")
        if self.picking:
            raise ValueError("Finish the open file selection first.")
        self.picking = True
        try:
            target = await self.live(body["session"])
            paths = await mac_picker.choose_originals()
            if not paths:
                return self._issue(target, [])
            if len(paths) > _MAX_REFS:
                raise ValueError("Select fewer files.")
            records = await asyncio.to_thread(self._inspect, paths)
            if target != await self.live(body["session"]):
                raise ValueError(_CHANGED)
            return self._issue(target, records)
        finally:
            self.picking = False

    async def match(self, req):
        # A drop or paste can expose a file URL as well as a browser File. Never search by basename.
        body = await req.json()
        if (not isinstance(body, dict) or set(body) != {"session", "files"}
                or not isinstance(body["files"], list) or not 1 <= len(body["files"]) <= _MAX_REFS):
            raise ValueError("Choose files from this device.")
        target = await self.live(body["session"])
        records = await asyncio.to_thread(self._inspect, body["files"], hints=True)
        return self._issue(target, records)

    def _lookup(self, key, session):
        entry = self.refs.get(key) if isinstance(key, str) else None
        if not entry or time.monotonic() - entry[0] >= _LIFETIME:
            raise ValueError(_EXPIRED)
        _, target, file = entry
        if target[0] != session or self.hub.isolation.identify("mac", session):
            raise ValueError(_CHANGED)
        return target, file

    def reference(self, key, node, session):
        if node != "mac":
            raise ValueError(_CHANGED)
        self._lookup(key, session)
        return {"original_id": key}

    async def resolve(self, keys, panes, session):
        current = self.target(panes, session)
        files = []
        for key in keys:
            target, file = self._lookup(key, session)
            if current != target:
                raise ValueError(_CHANGED)
            files.append(file)
        paths = [file.path for file in files]
        if files != await asyncio.to_thread(self._inspect, paths):
            raise ValueError(_RESELECT)
        return paths
