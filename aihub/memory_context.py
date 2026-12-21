"""Capture user preferences after delivery. Agents retrieve them separately via MCP."""
from __future__ import annotations

from pathlib import Path
import secrets

from .memory import MemoryStore, explicit_request
from .task_chats import _binding


class ChatMemory(MemoryStore):
    def __init__(self, data, changed):
        super().__init__(data)
        self.on_change = changed


class Turn:
    """A successful, web-initiated user turn is the only source of automatic evidence."""

    def __init__(self, hub, text, task, project, event):
        self.hub, self.text = hub, text
        self.task, self.project = task, project
        self.event = event or secrets.token_hex(12)

    def finish(self, result):
        store = self.hub.memories
        tid = self.task.get("id", "")
        try:
            if tid:
                current = self.hub.tasks.get(tid)
                if (current.get("context_sharing") == "off" or current.get("project", "") != self.project
                        or current.get("created") != self.task.get("created")):
                    return result
            saved = store.capture(self.text, self.project, task=tid, event=self.event)
            if saved:
                return dict(result, memory_status=saved["status"])
            if explicit_request(self.text):
                return dict(result, memory_status="skipped")
        except (OSError, ValueError, KeyError, TypeError):
            # A failed auxiliary write must never turn into a retry of a delivered message.
            return dict(result, memory_status="unavailable")
        return result


async def user_turn(hub, node, text, *, session="", tid="", member=None, cwd="", preset="", event=""):
    if (not getattr(hub, "memories", None) or node != "mac" or not isinstance(text, str)
            or not text.strip() or text.lstrip().startswith(("/", "!", "[AIHub"))
            or session and not session.startswith("tmux:")
            or hub.isolation and hub.isolation.identify(node, session)):
        return None
    if session and not member:
        member = next((s for s in await hub.list_sessions(node) if s.get("id") == session), None)
        if not member:
            return None
        # The Agents page has no task id. Match the live conversation, including
        # resumed panes, before using its directory to infer a scope.
        if not tid:
            binding = _binding(member)
            matches = set()
            for task in hub.tasks.all():
                for row in hub.task_chats._stored(task):
                    if row["node"] != node:
                        continue
                    if row["binding"] == binding:
                        matches.add(task["id"])
                    elif row["session"] == session:
                        return None
                if task.get("assignee_node") == node and task.get("assignee_session") == session:
                    if not hub.task_chats._assignee(task, [member]):
                        return None
                    matches.add(task["id"])
            if len(matches) > 1:
                return None
            tid = next(iter(matches), "")
    task = hub.tasks.get(tid) if tid else {}
    if task.get("context_sharing") == "off":
        return None
    member = member or {}
    if member.get("isolation_id") or member.get("agent", preset) not in ("agy", "codex", "claude", "gemini"):
        return None
    project = task.get("project", "")
    cwd = member.get("cwd") or cwd
    if not task and cwd:
        try:
            folder = Path(cwd).resolve()
            if hub.isolation and folder.is_relative_to(hub.isolation.base.resolve()):
                return None
            parts = folder.relative_to(hub.root / "projects").parts
            project = parts[0] if parts else ""
        except ValueError:
            pass
        except (OSError, RuntimeError):
            return None
    return Turn(hub, text, task, project, event)


def delivered(turn, result):
    if turn and isinstance(result, dict) and result.get("ok") is True:
        return turn.finish(result)
    return result
