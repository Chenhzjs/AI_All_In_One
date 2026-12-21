"""Local task startup prompts. Only a native, pre-transcript folder menu is actionable."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import time

from aiohttp import web

from . import tmux
from .codex_history import redact_credentials
from .collaboration import Collaboration
from .task_chats import TaskChatConflict, _binding


def trust_keys(agent, folder, screen):
    """Match the whole menu, directory and selection. Never guess which row means yes."""
    lines = [s.strip() for s in screen.splitlines() if s.strip().strip("─")]
    if not folder or not Path(folder).is_absolute() or not folder.isprintable():
        return ()
    shown = {folder}
    if folder.startswith(str(Path.home()) + "/"):
        shown.add("~" + folder[len(str(Path.home())):])
    if agent == "agy" and len(lines) in (7, 8):
        if (lines[0] == "Accessing workspace:" and lines[1] in shown
                and lines[2:7] == ["Do you trust the contents of this project?",
                                  "Antigravity CLI requires permission to read, edit, and execute files here.",
                                  "> Yes, I trust this folder", "No, exit", "↑/↓ Navigate · enter Confirm"]
                and (len(lines) == 7 or re.fullmatch(r"Gemini [\w ().+·-]{1,100}", lines[-1]))):
            return ("Enter",)
    if agent == "claude" and len(lines) >= 8 and lines[0] == "Accessing workspace:" and lines[1] in shown:
        check = " ".join(lines[2:-5])
        if (check.startswith("Quick safety check: Is this a project you created or one you trust?")
                and check.endswith("review what's in this folder first.") and len(check) < 300
                and lines[-5] == "Claude Code'll be able to read, edit, and execute files here."
                and lines[-4] == "Security guide" and lines[-1] == "Enter to confirm · Esc to cancel"):
            if lines[-3:-1] == ["❯ No, exit", "Yes, I trust this folder"]:
                return ("Down", "Enter")
            if lines[-3:-1] == ["No, exit", "❯ Yes, I trust this folder"]:
                return ("Enter",)
    if (agent == "codex" and len(lines) >= 6 and lines[0] == "Folder access" and lines[1] in shown
            and lines[-3:] == ["› 1. Trust and continue", "2. Back to Agent Command Center",
                               "enter continue · esc back · ⌃c quit"]
            and " ".join(lines[2:-3]) == (
                "Trust this folder? Codex can read, edit, and run files here, subject to your permission settings. "
                "Folder settings can run code automatically, even without a model request. Continue only if you "
                "trust these files. Your trust decision will be saved.")):
        return ("Enter",)
    return ()


def identity(folder):
    try:
        path = Path(folder)
        if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_dir():
            return None
        info = path.stat()
        return [str(path), info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", 0)]
    except (OSError, RuntimeError, ValueError):
        return None


class LaunchPrompts:
    def __init__(self, hub, data):
        self.hub = hub
        self.path = data / "launch-trust.json"
        self.pending = {}
        self.lock = asyncio.Lock()

    def register(self, app):
        path = "/api/tasks/{tid}/launch-prompts"
        app.router.add_get(path, self.route)
        app.router.add_post(path + "/{pid}", self.route)

    async def route(self, request):
        tid = request.match_info["tid"]
        if request.method == "POST":
            if request.content_type != "application/json":
                raise web.HTTPBadRequest()
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Expected a decision.")
            await self.decide(tid, request.match_info["pid"], body)
        return web.json_response(self.view(self.hub.tasks.get(tid)), headers={"Cache-Control": "no-store"})

    def _grants(self):
        if not self.path.exists() or self.path.is_symlink():
            return {}
        try:
            st = self.path.stat()
            if st.st_uid != os.getuid() or st.st_mode & 0o077:
                return {}
            value = json.loads(self.path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (ValueError, OSError):
            return {}

    def _save(self, records):
        with tempfile.NamedTemporaryFile("w", dir=self.path.parent, delete=False, encoding="utf-8") as tmp:
            try:
                json.dump(records, tmp)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, self.path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        self.hub.changed()

    def _root(self, task):
        slug = task.get("project")
        if not slug or Path(slug).name != slug or slug in (".", ".."):
            return None
        return identity(self.hub.root / "projects" / slug)

    def check_project(self, task, folder, agent, *, subfolder=False):
        if task.get("project"):
            root = self._root(task)
            if not root or not (Path(folder).is_relative_to(root[0]) if subfolder else folder == root[0]):
                raise TaskChatConflict("Check the local project folder before starting an agent.")
        if any(self._same(p, task) and p["agent"] == agent and p.get("public") for p in self.pending.values()):
            raise TaskChatConflict("Another agent of this type needs startup input. Review its terminal first.")

    def trusted(self, task):
        root = self._root(task)
        return root[0] if root and self._grants().get(root[0]) == root else ""

    def view(self, task):
        return {"launch_prompts": [p["public"] for p in self.pending.values()
                                   if self._same(p, task) and p.get("public")],
                "trusted_folder": self.trusted(task)}

    @staticmethod
    def _same(p, task):
        return (p["task"], p["born"], p["project"]) == (task["id"], task.get("created"), task.get("project"))

    async def _read(self, p):
        ref = p["ref"]
        fmt = ("#{pane_id}\t#{session_name}\t#{pane_pid}\t#{session_created}\t#{pane_current_path}\t"
               "#{@aihub_agent}\t#{pane_dead}\t#{pane_in_mode}\t#{window_panes}\t#{synchronize-panes}\t#{session_attached}")
        frame = (await tmux.run("display-message", "-p", "-t", ref, fmt)).rstrip("\n").split("\t")
        if (len(frame) != 11 or frame[:2] != [ref, p["name"]] or frame[4:7] != [p["folder"], p["agent"], "0"]
                or not frame[2].isdigit() or not frame[3].isdigit()
                or p.setdefault("owner", frame[2:4]) != frame[2:4]):
            raise TaskChatConflict("The original agent terminal changed. Check Agents before retrying.")
        screen = await tmux.capture(ref, 0)
        safe = frame[7:9] == ["0", "1"] and frame[9] in ("off", "0") and frame[10] == "0"
        keys = trust_keys(p["agent"], p["folder"], screen) if safe else ()
        return screen, keys

    def _publish(self, p, row):
        if p.get("public") != row:
            p["public"] = row
            self.hub.changed()

    async def decide(self, tid, pid, body):
        async with self.lock:
            task = self.hub.tasks.get(tid)
            action = body.get("action")
            if pid == "project" and action == "forget":
                folder = self.trusted(task)
                if not folder or folder != body.get("folder"):
                    raise TaskChatConflict("The trusted folder changed.")
                records = self._grants()
                records.pop(folder, None)
                self._save(records)
                return
            p = next((p for p in self.pending.values() if (p.get("public") or {}).get("id") == pid), None)
            if not p or not self._same(p, task) or action not in ("trust", "remember"):
                raise TaskChatConflict("This folder request is no longer current.")
            await self._confirm(p, action)

    async def _confirm(self, p, action):
        old = p.get("public")
        if not old or old["kind"] != "trust" or p.get("attempted"):
            raise TaskChatConflict("Review the current prompt in Terminal.")
        screen, keys = await self._read(p)
        task = self.hub.tasks.get(p["task"])
        root = self._root(task)
        if (not keys or screen != p["screen"] or not self._same(p, task) or self.pending.get(p["name"]) is not p
                or not p["identity"] or identity(p["folder"]) != p["identity"]
                or (action != "trust" and (not old["remember"] or root != p["identity"]))
                or (action == "auto" and self.trusted(task) != p["folder"])):
            self._publish(p, None)
            raise TaskChatConflict("The startup prompt changed. Review it again.")
        p["attempted"] = True
        self._publish(p, None)
        if len(keys) == 2:
            await tmux.run("send-keys", "-t", p["ref"], keys[0])
            await asyncio.sleep(.18)
            changed, selected = await self._read(p)
            if (selected != ("Enter",) or changed.replace("❯ ", "").split() != screen.replace("❯ ", "").split()
                    or identity(p["folder"]) != p["identity"] or self.pending.get(p["name"]) is not p
                    or not self._same(p, self.hub.tasks.get(p["task"]))):
                raise TaskChatConflict("Could not verify the selected option. Check Terminal.")
        await tmux.run("send-keys", "-t", p["ref"], "Enter")
        if action == "remember":
            records = self._grants()
            records[root[0]] = root
            self._save(records)

    async def _inspect(self, p, pane):
        async with self.lock:
            screen, keys = await self._read(p)
            task = self.hub.tasks.get(p["task"])
            if not self._same(p, task):
                raise TaskChatConflict("The project changed during startup.")
            if (not keys and pane.get("state") != "attention"
                    and tmux.conversation_terminal_state(p["agent"], screen) != "attention"
                    and not re.search(r"\btrust (?:this|the contents)\b|信任", screen, re.I)):
                self._publish(p, None)
                return False
            root = self._root(task)
            actionable = bool(keys and not p.get("attempted") and p["identity"]
                              and identity(p["folder"]) == p["identity"])
            remember = actionable and root == p["identity"]
            prev = p.get("public")
            same = prev and p.get("screen") == screen and (prev["kind"] == "trust") == actionable
            p["screen"] = screen
            self._publish(p, dict(id=prev["id"] if same else secrets.token_hex(12),
                                  node="mac", session=pane["id"], agent=p["agent"], folder=p["folder"],
                                  kind="trust" if actionable else "attention", remember=remember,
                                  screen=Collaboration.redact(redact_credentials(screen))[-1800:]))
            if remember and self.trusted(task) == p["folder"]:
                try:
                    await self._confirm(p, "auto")
                except TaskChatConflict:
                    pass  # A changed selection needs a fresh observation, never a blind retry.
            return True

    async def wait(self, task, pane, name, agent, cwd):
        """Keep the original launch alive while a user handles first-run questions."""
        tid = task["id"]
        folder = str(Path(cwd).resolve(strict=True))
        if (not re.fullmatch(r"tmux:%\d+", pane["id"]) or pane.get("name", "").partition(":")[0] != name
                or not re.fullmatch(re.escape(tid.lower()) + r"-(?:codex|claude|agy)-[0-9a-f]{16}", name)
                or pane.get("agent") != agent or pane.get("node") != "mac" or pane.get("kind") != "tmux"):
            raise TaskChatConflict("Unexpected agent terminal. Check Agents before retrying.")
        p = dict(name=name, ref=pane["id"][5:], agent=agent, folder=folder, task=tid,
                 identity=identity(cwd), born=task.get("created"), project=task.get("project"))
        self.pending[name] = p
        start = time.monotonic()
        expires = start + 35
        try:
            while True:
                # A pinned Claude filename alone is assigned before the CLI asks about trust.
                if _binding(pane) and Path(pane["transcript"]).is_file():
                    if not self._same(p, self.hub.tasks.get(tid)):
                        raise TaskChatConflict("Task changed during startup.")
                    return pane
                if await self._inspect(p, pane):
                    expires = min(start + 300, time.monotonic() + 35)
                if time.monotonic() >= expires:
                    raise TaskChatConflict("Agent started without a verified chat. Check its Terminal in Agents.")
                await asyncio.sleep(1)
                live = await self.hub.list_sessions("mac")
                if any("error" in s for s in live):
                    continue
                pane = next((s for s in live if s.get("id") == pane["id"] and s.get("name") == pane["name"]
                             and s.get("agent") == agent and s.get("kind") == "tmux"), None)
                if not pane:
                    raise TaskChatConflict("The original terminal closed. Check Agents before retrying.")
        finally:
            self.pending.pop(name, None)
            self.hub.changed()
