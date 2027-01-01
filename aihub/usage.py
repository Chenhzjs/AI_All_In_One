"""Local, read-only token counters. Only current task bindings and open CLI sessions are eligible."""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import stat
import time
from pathlib import Path

from aiohttp import web

from . import task_chats, transcripts
from .usage_records import parse_usage


class TokenUsage:
    def __init__(self, hub):
        self.hub = hub
        self._cache = {}
        self._lock = asyncio.Lock()

    async def read(self, req):
        # No user-supplied file, history ID or node. Unattached history and linked
        # references aren't usage by an AIHub agent. Nothing is written to disk.
        async with self._lock:
            live = await self.hub.list_sessions("mac") if "mac" in self.hub.nodes else []
            blocked = {s.get("binding") for s in self.hub.isolation.sessions.values()}
            snapshot = await asyncio.to_thread(self.collect, live, blocked)
            return web.json_response(snapshot, headers={"Cache-Control": "no-store"})

    def _sources(self, live, blocked):
        sources = {}
        rows = []
        for task in self.hub.tasks.all():
            for member in self.hub.task_chats._stored(task):
                if member["node"] != "mac" or member["kind"] != "tmux":
                    continue
                if member.get("isolation_id"):
                    blocked.add(member["binding"])
                    continue
                rows.append((member["binding"], task, member))
            # The assigned conversation may be an implicit member. A recycled
            # tmux address without a persistent conversation is not attribution.
            binding = task.get("assignee_conversation")
            if task.get("assignee_node") == "mac" and isinstance(binding, str) and binding:
                rows.append((binding, task, None))
        for session in live:
            if session.get("node") != "mac" or session.get("kind") != "tmux":
                continue
            binding = task_chats._binding(session)
            if session.get("isolation_id"):
                blocked.add(binding)
            elif binding:
                rows.append((binding, None, session))
        for binding, task, member in rows:
            if binding in blocked:
                continue
            try:
                agent, _ = transcripts.conversation_parts(binding)
            except ValueError:
                continue
            if member and member.get("agent") != agent:
                continue
            item = sources.setdefault(binding, {
                "id": hashlib.sha256(binding.encode()).hexdigest()[:20],
                "agent": agent, "session": "", "handle": "", "role": "", "tasks": [],
            })
            if task and task["id"] not in item["tasks"]:
                item["tasks"].append(task["id"])
            if member and task:
                label = (task.get("task_chat_labels") or {}).get(member["id"])
                if isinstance(label, str) and label:
                    item["handle"] = task_chats.handle(label)[:64]
                item["role"] = task_chats._role(task, member["id"])
            if not task and re.fullmatch(r"tmux:%\d+", member.get("id", "")):
                item["session"] = member["id"]
        for item in sources.values():
            if len(item["tasks"]) > 1:
                item.update(handle="", role="")  # different names may apply on each task
        return sources

    def collect(self, live, blocked):
        sessions, cache = [], {}
        unavailable = sum(1 for s in live if s.get("node") == "mac" and s.get("kind") == "tmux"
                          and s.get("agent") in ("agy", "codex", "claude") and not s.get("isolation_id")
                          and not task_chats._binding(s))
        isolation = self.hub.isolation.base.resolve()
        for binding, item in self._sources(live, set(blocked)).items():
            try:
                meta = transcripts.resolve_conversation(binding)
                path = Path(meta["path"])
                if (meta.get("conversation") != binding or meta.get("agent") != item["agent"]
                        or path.resolve() != path or path.is_relative_to(isolation)
                        or Path(meta["cwd"]).resolve().is_relative_to(isolation)):
                    continue
                attr = path.stat()
                if not stat.S_ISREG(attr.st_mode) or attr.st_nlink != 1:
                    continue
                stamp = (path, attr.st_dev, attr.st_ino, attr.st_size, attr.st_mtime_ns, attr.st_ctime_ns)
                entry = self._cache.get(binding)
                if entry and entry[0] == stamp:
                    calls = entry[1]
                else:
                    calls = [[r["ts"], r["model"], r["input"], r["cached"], r["output"]]
                             for r in parse_usage(path, item["agent"])]
                    after = path.stat()
                    if not os.path.samestat(attr, after) or after.st_nlink != 1 or path.resolve() != path:
                        unavailable += 1
                        continue
                cache[binding] = (stamp, calls)
            except (OSError, ValueError, RuntimeError, OverflowError, TypeError, KeyError, AttributeError, IndexError):
                # A damaged native header must not hide the other agents' counters.
                unavailable += 1
                continue
            if not calls:
                unavailable += 1
                continue
            sessions.append(dict(item, calls=calls))
        self._cache = cache
        return {"as_of": int(time.time()), "sessions": sessions, "unavailable": unavailable}
