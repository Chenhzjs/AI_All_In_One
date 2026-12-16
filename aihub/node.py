"""Node daemon: runs on every machine that hosts agents.

It keeps one outbound WebSocket to the hub (so Mac/Windows need no inbound
SSH) and answers small RPCs: list/read/send/keys/launch/kill.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import re
import shlex
import socket
import sys
import time
from pathlib import Path

import aiohttp

from . import agent_settings, config, provision, tmux, transcript_export, transcripts
from .desktop_terminal import DesktopTerminals
from .gui import DESKTOP_TUI_NAV_ACTIONS, GuiDriver
from .shares_node import Shares, list_dirs
from .setup_probe import SPACE_ID, async_probe_workspace, find_workspace, windows_to_wsl, wsl_mount_commands

log = logging.getLogger("aihub.node")
CONVERSATION_READY_TIMEOUT = 5
# Per-agent command-line flags for the model and reasoning effort of a session. Values are checked against
# OPTION_VALUE and shell-quoted; the choices offered in the web app come from [options.<preset>] in node.toml.
AGENT_OPTION_FLAGS = {"claude": ("--model {}", "--effort {}"), "codex": ("-m {}", "-c model_reasoning_effort={}"),
                      "gemini": ("-m {}", None)}
OPTION_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,79}")
RESUME_PRESET_CONFLICTS = {
    "claude": {"--resume", "-r", "--continue", "-c", "--session-id", "--fork-session", "--desktop",
               "--remote", "--print", "-p"},
    "codex": {"resume", "fork", "exec", "review", "app", "app-server", "mcp", "mcp-server", "--last"},
}


class Node:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.name = cfg.get("name") or socket.gethostname()
        self.hub = cfg["hub"].rstrip("/")
        self.token = cfg["token"]
        self.presets: dict[str, str] = dict(cfg.get("presets") or {})
        self.agents_found: list[dict] = []
        self.shares = Shares(self._fetch_to)  # shared spaces: folders this machine shares / mounts
        self.version = provision.code_version()  # the hub compares it with its own code to offer an update
        if os.name != "nt":  # find CLIs the way the user's terminal does; tmux and agents inherit this PATH
            links = Path.home() / ".aihub" / "bin" / "agents"  # agents found under other names, linked as codex, …
            os.environ["PATH"] = f"{links}:{agent_settings.user_path()}"
            for line in agent_settings.link_agents(links):
                log.info("found agent %s", line)
        self._scan_agents()
        self.inbox = Path(os.path.expanduser(cfg.get("inbox") or "~/.aihub/inbox"))
        gui_config, gui_specs = cfg.get("gui2tui") or {}, cfg.get("gui") or []
        self.gui = GuiDriver(gui_config, gui_specs)
        self.desktop_terminals = DesktopTerminals(gui_config, gui_specs)
        spaces = cfg.get("spaces", {})
        if not isinstance(spaces, dict):
            raise ValueError("Node spaces must be configured in a [spaces] table.")
        self.spaces = {
            name: Path(path) for name, path in spaces.items()
            if name != "default" and SPACE_ID.fullmatch(name) and isinstance(path, str) and path.strip()
        }
        workspace = cfg.get("workspace")
        if isinstance(workspace, str) and workspace.strip():
            self.spaces["default"] = Path(workspace)
        self._conversation_open = asyncio.Lock()
        self.session: aiohttp.ClientSession | None = None

    def _scan_agents(self) -> None:
        """Find known agent CLIs; with auto_presets, each one not configured yet becomes a preset of the same name."""
        if os.name != "nt":
            agent_settings.link_agents(Path.home() / ".aihub" / "bin" / "agents")  # Rescan also finds new ones
        hidden = set(self.cfg.get("hide_agents") or [])
        self.agents_found = [a for a in agent_settings.installed_agents() if a["agent"] not in hidden]
        self.presets = {k: v for k, v in self.presets.items() if k not in hidden and self._agent_of(v) not in hidden}
        if self.cfg.get("auto_presets"):
            configured = {self._agent_of(c) for c in self.presets.values()}
            for found in self.agents_found:
                if found["agent"] not in configured and found["agent"] not in self.presets:
                    self.presets[found["agent"]] = found["agent"]

    async def rpc_find_workspace(self, marker_id: str, hint: str = "") -> dict:
        """Search this machine for the hub workspace (its marker file); see setup_probe.find_workspace."""
        result = await asyncio.to_thread(find_workspace, marker_id, hint or self.cfg.get("workspace") or "")
        if result["windows"]:
            result["mount"] = wsl_mount_commands(result["windows"])
        return result

    def _save_setting(self, key: str, value) -> None:
        """Write a top-level `key = value` line in node.toml (replacing it), keeping everything else."""
        conf = Path(self.cfg.get("_path") or "")
        if not conf.is_file():
            return
        text = conf.read_text(encoding="utf-8")
        line = f"{key} = " + json.dumps(value)
        head, sep, tail = text.partition("\n[")  # top-level keys come before the first table
        pattern = rf"(?m)^{re.escape(key)}\s*=.*$"
        if re.search(pattern, head):
            head = re.sub(pattern, lambda _: line, head, count=1)
        else:
            head = head.rstrip("\n") + "\n" + line + "\n"
        tmp = conf.with_suffix(".tmp")
        tmp.write_text(head + sep + tail, encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, conf)

    def _refuse_hidden(self, agent: str) -> None:
        if agent in (self.cfg.get("hide_agents") or []):
            raise ValueError(f"{agent} is removed from AIHub on {self.name}. To use it again: Setup → {self.name} → "
                             f"Configure → Show again.")

    async def rpc_hide_agent(self, agent: str, hidden: bool = True) -> dict:
        """Hide an agent on this machine (or show it again): AIHub stops offering it; the program stays installed.
        Saved as hide_agents in node.toml, because detected agents would otherwise come back on every scan."""
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", agent or ""):
            raise ValueError("invalid agent name")
        hide = set(self.cfg.get("hide_agents") or [])
        hide = hide | {agent} if hidden else hide - {agent}
        self.cfg["hide_agents"] = sorted(hide)
        self._save_setting("hide_agents", self.cfg["hide_agents"])
        if hidden:  # presets for it (detected or written by hand) go until it is shown again
            self.presets = {k: v for k, v in self.presets.items() if k != agent and self._agent_of(v) != agent}
        else:
            self.presets = dict(self.cfg.get("presets") or {})
        return await self.rpc_agents()

    async def rpc_set_workspace(self, path: str) -> dict:
        """Use `path` as the shared workspace from now on: applied at once and saved in node.toml."""
        path = windows_to_wsl(path) if os.name != "nt" and Path("/mnt/c").is_dir() else path
        if not path or not Path(path).is_dir():
            raise ValueError(f"{path or 'The path'} is not a folder on {self.name}.")
        self._save_setting("workspace", path)
        self.cfg["workspace"] = path
        self.spaces["default"] = Path(path)
        return {"workspace": path, "spaces": sorted(self.spaces)}

    async def rpc_agent_status(self) -> list[dict]:
        return await asyncio.to_thread(agent_settings.agent_status, self.hub + "/mcp", self.presets)

    async def rpc_connect_mcp(self, agent: str) -> list[dict]:
        """Point the agent's 'aihub' MCP server at this hub, with this machine's token."""
        if agent not in agent_settings.KNOWN_AGENTS:
            raise ValueError(f"unknown agent {agent!r}")
        await asyncio.to_thread(agent_settings.connect_mcp, agent, self.hub + "/mcp", self.token)
        return await self.rpc_agent_status()

    async def rpc_agents(self) -> dict:
        """Rescan agent CLIs (after installing one) and report what the hub shows in its node info."""
        await asyncio.to_thread(self._scan_agents)
        agent_settings._help_text.cache_clear()
        info = self.hello()
        return {k: info[k] for k in ("presets", "agent_options", "agents_found", "hidden_agents")}

    # ---- helpers -------------------------------------------------------
    def hello(self) -> dict:
        return {
            "type": "hello", "name": self.name, "os": config.os_name(),
            "hostname": socket.gethostname(), "platform": platform.platform(),
            "workspace": self.cfg.get("workspace") or "", "home": str(Path.home()),
            "presets": sorted(self.presets), "tmux": tmux.available(), "gui": self.gui.names(),
            "setup_probe": True, "spaces": sorted(self.spaces), "agent_options": self.agent_options(),
            "agents_found": self.agents_found, "agents_known": agent_settings.KNOWN_AGENTS,
            "history_archive": True, "version": self.version, "auto_update": self.cfg.get("auto_update", True) is not False,
            "shares": True, "hidden_agents": sorted(self.cfg.get("hide_agents") or []),
        }

    @staticmethod
    def _agent_of(command: str) -> str:
        try:
            argv = shlex.split(command, posix=os.name != "nt")
        except ValueError:
            return ""
        return os.path.basename(argv[0].strip('"')).removesuffix(".exe") if argv else ""

    def agent_options(self) -> dict:
        """{preset: {agent, models, efforts}} for presets whose agent takes model/effort flags (see agent_settings)."""
        configured = self.cfg.get("options") or {}
        return {preset: agent_settings.choices(agent, command, configured.get(preset))
                for preset, command in self.presets.items()
                if (agent := self._agent_of(command)) in AGENT_OPTION_FLAGS}

    def _with_options(self, command: str, model: str = "", effort: str = "") -> str:
        agent = self._agent_of(command)
        if (model or effort) and agent not in AGENT_OPTION_FLAGS:
            raise ValueError(f"{agent or 'this agent'} does not support model or effort settings")
        for flag, value in zip(AGENT_OPTION_FLAGS.get(agent, ()), (model, effort)):
            if value and flag is None:
                raise ValueError(f"{agent} has no effort setting")
            if value:
                if not isinstance(value, str) or not OPTION_VALUE.fullmatch(value):
                    raise ValueError(f"invalid option value {value!r}")
                command += " " + flag.format(shlex.quote(value))
        return command

    def _in_workspace(self, f: dict) -> str:
        """The hub keeps every upload in the workspace (`rel`); a machine that sees the workspace (the hub's own,
        or a mount / synced copy that has caught up) uses that file instead of downloading a second copy."""
        workspace, rel = self.cfg.get("workspace") or "", f.get("rel") or ""
        if not workspace or not rel or ".." in Path(rel).parts or Path(rel).is_absolute():
            return ""
        path = Path(workspace) / rel
        try:
            return str(path) if path.is_file() and (f.get("size") is None or path.stat().st_size == f["size"]) else ""
        except OSError:
            return ""

    async def fetch_files(self, files: list[dict]) -> list[str]:
        """Local paths for uploaded files: in the workspace when this machine sees it, else downloaded into the inbox."""
        day = self.inbox / time.strftime("%Y-%m-%d")
        paths = []
        for f in files:
            if local := await asyncio.to_thread(self._in_workspace, f):
                paths.append(local)
                continue
            day.mkdir(parents=True, exist_ok=True)
            name = re.sub(r"[^\w.\-]+", "_", f["name"])[-120:] or "file"
            dest = day / f"{int(time.time() * 1000) % 10**8}-{name}"
            async with self.session.get(self.hub + f["url"], headers=self._auth()) as r:
                r.raise_for_status()
                dest.write_bytes(await r.read())
            paths.append(str(dest))
        return paths

    def _auth(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    @staticmethod
    def _with_paths(text: str, paths: list[str]) -> str:
        if not paths:
            return text
        quoted = [f'"{p}"' if " " in p else p for p in paths]
        return (text.rstrip() + "\n\n" if text.strip() else "") + "\n".join(quoted)

    # ---- RPC methods ---------------------------------------------------
    async def rpc_setup_probe(self, space: str, probe: str, action: str, value: str | None = None) -> dict:
        if not isinstance(space, str) or space not in self.spaces:
            raise ValueError("This workspace mount is not configured on the node.")
        mount = self.spaces[space]
        result = await async_probe_workspace(mount, probe, action, value)
        if action == "respond":
            result["mount"] = str(mount)
        return result

    async def rpc_list_sessions(self) -> list[dict]:
        sessions = await tmux.list_panes()
        for session in sessions:  # the model / effort the agent is actually using (from its log)
            session.update(agent_settings.current(session.get("transcript"), session.get("agent")))
        for session in self.gui.list():
            session["desktop_terminal"] = self.desktop_terminals.available(session["name"])
            sessions.append(session)
        return sessions

    async def rpc_read(self, session: str, **kw) -> dict:
        kw = {k: v for k, v in kw.items() if k in ("since", "before", "limit", "screen", "screen_hash")}
        kind, _, ref = session.partition(":")
        if kind == "tmux":
            return await tmux.read(ref, **kw)
        if kind == "gui":
            return await self.gui.read(ref, **kw)
        raise KeyError(session)

    @staticmethod
    def _desktop_tui_name(session: str) -> str:
        if not isinstance(session, str) or not session.startswith("gui:") or not session[4:].strip():
            raise ValueError("Desktop TUI requires a desktop agent session.")
        return session[4:]

    async def rpc_desktop_tui_read(self, session: str, presentation: str | None = None) -> dict:
        name = self._desktop_tui_name(session)
        if presentation is None:
            return await self.gui.desktop_tui_read(name)
        if presentation != "chatgpt":
            raise ValueError("Unsupported desktop view.")
        return await self.gui.desktop_tui_read(name, presentation)

    async def rpc_desktop_tui_navigate(self, session: str, action: str, view_id: str) -> dict:
        name = self._desktop_tui_name(session)
        if not isinstance(action, str) or action not in DESKTOP_TUI_NAV_ACTIONS:
            raise ValueError("Unsupported Desktop TUI navigation action.")
        if not isinstance(view_id, str) or not view_id.strip():
            raise ValueError("Provide a nonempty view_id.")
        return await self.gui.desktop_tui_navigate(name, action, view_id)

    async def rpc_desktop_tui_draft(self, session: str, draft: str, view_id: str) -> dict:
        name = self._desktop_tui_name(session)
        if not isinstance(draft, str) or not isinstance(view_id, str) or not view_id.strip():
            raise ValueError("Provide draft as text and a nonempty view_id.")
        return await self.gui.desktop_tui_draft(name, draft, view_id)

    async def rpc_desktop_tui_submit(self, session: str, draft: str, review_id: str) -> dict:
        name = self._desktop_tui_name(session)
        if not all(isinstance(value, str) and value.strip() for value in (draft, review_id)):
            raise ValueError("Provide a nonempty draft and review_id.")
        return await self.gui.desktop_tui_submit(name, draft, review_id)

    async def rpc_desktop_terminal_open(self, session: str, cols: int, rows: int) -> dict:
        return await self.desktop_terminals.open(self._desktop_tui_name(session), cols, rows)

    async def rpc_desktop_terminal_read(self, session: str, terminal_id: str, cursor: int) -> dict:
        return await self.desktop_terminals.read(self._desktop_tui_name(session), terminal_id, cursor)

    async def rpc_desktop_terminal_key(self, session: str, terminal_id: str, key: str) -> dict:
        return await self.desktop_terminals.key(self._desktop_tui_name(session), terminal_id, key)

    async def rpc_desktop_terminal_input(self, session: str, terminal_id: str, data: str) -> dict:
        return await self.desktop_terminals.input(self._desktop_tui_name(session), terminal_id, data)

    async def rpc_desktop_terminal_resize(self, session: str, terminal_id: str, cols: int, rows: int) -> dict:
        return await self.desktop_terminals.resize(self._desktop_tui_name(session), terminal_id, cols, rows)

    async def rpc_desktop_terminal_close(self, session: str, terminal_id: str) -> dict:
        return await self.desktop_terminals.close(self._desktop_tui_name(session), terminal_id)

    # ---- past sessions ----------------------------------------------------------
    def _preset_for(self, agent: str) -> str | None:
        for cmd in self.presets.values():
            if not isinstance(cmd, str):
                continue
            try:
                argv = shlex.split(cmd, posix=os.name != "nt")
            except ValueError:
                continue
            if argv and os.path.basename(argv[0].strip('"')).removesuffix(".exe") == agent:
                if any(arg.partition("=")[0] in RESUME_PRESET_CONFLICTS[agent] for arg in argv[1:]):
                    continue
                return cmd
        return None

    @staticmethod
    def _pinned_panes(meta: dict, panes: list[dict]) -> list[dict]:
        expected = Path(meta["path"])
        matches = {}
        for pane in panes:
            ref = pane.get("pane", "")
            if (pane.get("agent") == meta["agent"] and pane.get("transcript")
                    and re.fullmatch(r"%\d+", ref) and pane.get("id") == "tmux:" + ref
                    and Path(pane["transcript"]) == expected):
                matches[ref] = pane
        return list(matches.values())

    def _can_resume(self, meta: dict, preset: str | None) -> bool:
        return bool(preset and tmux.available() and os.path.isdir(meta["cwd"]))

    async def rpc_history_catalog(self) -> list[dict]:
        return await asyncio.to_thread(transcript_export.history_catalog)

    async def rpc_history_export(self, path: str, cursor=None) -> dict:
        return await asyncio.to_thread(transcript_export.history_export, path, cursor)

    async def rpc_history(self, limit: int = 100) -> list[dict]:
        panes = await tmux.list_panes(verify_conversations=True)
        out = []
        for h in await asyncio.to_thread(transcripts.history, int(limit)):
            pinned = self._pinned_panes(h, panes) if h["conversation"] else []
            h["running"] = pinned[0]["id"] if len(pinned) == 1 and pinned[0].get("conversation_alive") else None
            h["resumable"] = bool(h["conversation"] and not pinned and self._can_resume(h, self._preset_for(h["agent"])))
            out.append(h)
        return out

    async def rpc_history_read(self, path: str, before=None, limit: int = 150) -> dict:
        kind = transcripts.kind_of(path)
        if not kind:
            raise ValueError("not a session log on this machine")
        tr = await asyncio.to_thread(transcripts.read, Path(path), kind)
        return {"title": tr.title, **tr.page(before=before, limit=limit)}

    async def rpc_resume(self, path: str) -> dict:
        async with self._conversation_open:
            meta = await asyncio.to_thread(transcripts.conversation_from_path, path)
            pane, _ = await self._resolve_tmux_conversation(meta, resume=True)
        if not pane or not pane.get("conversation_alive"):
            raise RuntimeError("The terminal did not confirm a live conversation pane.")
        return {key: value for key, value in pane.items() if key not in {"conversation_alive", "conversation_state"}}

    async def rpc_resolve_conversation(self, conversation: str, resume: bool = False, model: str = "",
                                       effort: str = "") -> dict:
        if type(resume) is not bool:
            raise ValueError("resume must be a boolean")
        if resume:
            async with self._conversation_open:
                meta = await asyncio.to_thread(transcripts.resolve_conversation, conversation)
                pane, resumable = await self._resolve_tmux_conversation(meta, resume=True, model=model, effort=effort)
        else:
            meta = await asyncio.to_thread(transcripts.resolve_conversation, conversation)
            pane, resumable = await self._resolve_tmux_conversation(meta, resume=False)
        running = bool(pane and pane.get("conversation_alive"))
        state = pane["conversation_state"] if pane else "absent"
        return {"conversation": meta["conversation"], "title": meta["title"] or "", "agent": meta["agent"],
                "cwd": meta["cwd"], "session": pane["id"] if running else "", "resumable": resumable,
                "running": running, "ready": running and state == "idle", "state": state}

    async def _conversation_pane(self, meta: dict) -> dict | None:
        panes = self._pinned_panes(meta, await tmux.list_panes(verify_conversations=True))
        if len(panes) > 1:
            raise ValueError("The same conversation is pinned to multiple terminal panes")
        return panes[0] if panes else None

    async def _resolve_tmux_conversation(self, meta: dict, resume: bool, model: str = "",
                                         effort: str = "") -> tuple[dict | None, bool]:
        pane = await self._conversation_pane(meta)
        if pane:
            return pane, False
        preset = self._preset_for(meta["agent"])
        can_resume = self._can_resume(meta, preset)
        if not resume:
            return None, can_resume
        if not can_resume:
            self._refuse_hidden(meta["agent"])
            raise ValueError("This conversation requires tmux, a provider preset, and its original working directory")
        agent, thread_id = transcripts.conversation_parts(meta["conversation"])
        command = self._with_options(f"{preset} {'--resume' if agent == 'claude' else 'resume'} {thread_id}", model, effort)
        await tmux.launch(command, meta["cwd"], "", f"{agent}-resume-{thread_id}", node=self.name,
                          transcript=meta["path"])
        deadline = time.monotonic() + CONVERSATION_READY_TIMEOUT
        while time.monotonic() < deadline:
            pane = await self._conversation_pane(meta)
            if pane and pane.get("conversation_alive"):
                return pane, False
            await asyncio.sleep(0.25)
        raise RuntimeError("The terminal did not confirm a live conversation pane. Check the pane before retrying.")

    async def rpc_send(self, session: str, text: str = "", files: list | None = None, submit: bool = True) -> dict:
        kind, _, ref = session.partition(":")
        paths = await self.fetch_files(files or [])
        if kind == "tmux":
            await tmux.send(ref, self._with_paths(text, paths), submit)
            return {"ok": True, "files": paths}
        if kind == "gui":
            return await self.gui.send(ref, text, paths, submit)
        raise KeyError(session)

    async def rpc_keys(self, session: str, keys: list[str]) -> dict:
        kind, _, ref = session.partition(":")
        if kind != "tmux":
            raise ValueError("raw keys are only supported for tmux sessions")
        await tmux.keys(ref, keys)
        return {"ok": True}

    async def rpc_launch(self, preset: str, cwd: str = "", prompt: str = "", name: str = "", model: str = "",
                         effort: str = "") -> dict:
        if preset not in self.presets:
            self._refuse_hidden(preset)
            raise ValueError(f"unknown preset {preset!r}; configured: {sorted(self.presets)}")
        cwd = os.path.expanduser(cwd or "~")
        if not os.path.isdir(cwd):
            raise ValueError(f"directory does not exist on {self.name}: {cwd}")
        return await tmux.launch(self._with_options(self.presets[preset], model, effort), cwd, prompt, name,
                                 node=self.name)

    async def rpc_kill(self, session: str) -> dict:
        kind, _, ref = session.partition(":")
        if kind != "tmux":
            raise ValueError("only tmux sessions can be closed")
        await tmux.kill(ref)
        return {"ok": True}

    async def _fetch_to(self, path: str, dest: Path, progress=None) -> None:
        """Download a file the hub serves to nodes (rclone, updates) into dest, atomically.
        progress(done, total) is called as bytes arrive (total 0 when unknown)."""
        tmp = dest.with_name(dest.name + ".part")
        async with self.session.get(self.hub + path, headers=self._auth(),
                                    timeout=aiohttp.ClientTimeout(total=1800)) as r:
            r.raise_for_status()
            total, done = int(r.headers.get("Content-Length") or 0), 0
            with tmp.open("wb") as out:
                async for chunk in r.content.iter_chunked(1 << 16):
                    out.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
        os.replace(tmp, dest)

    async def rpc_spaces_progress(self) -> dict:
        """For the Setup page: what spaces_apply is doing ({label, done, total}) and each synced space's state."""
        return {"apply": self.shares.progress, "syncs": self.shares.sync_state}

    async def rpc_spaces_apply(self, serve: list, mounts: list) -> dict:
        return await self.shares.apply(serve, mounts)

    async def rpc_list_dirs(self, path: str = "") -> dict:
        return await asyncio.to_thread(list_dirs, path)

    async def rpc_update(self, version: str) -> dict:
        """Run the hub's code: fetch its node package, check it hashes to `version`, swap it in and restart this
        process in place (tmux and the agents keep running). A source checkout (editable install, e.g. the node
        next to the hub) is not overwritten; it only restarts when its files already are that version."""
        if self.cfg.get("auto_update", True) is False:
            raise ValueError("auto_update = false in this node's node.toml")
        if version == self.version:
            return {"updated": False}
        package_dir = Path(__file__).resolve().parent
        if "site-packages" in package_dir.parts:
            async with self.session.get(self.hub + "/node/package", headers=self._auth()) as r:
                r.raise_for_status()
                data = await r.read()
            await asyncio.to_thread(provision.install_package, data, package_dir, version)
        elif await asyncio.to_thread(provision.code_version, package_dir) != version:
            raise ValueError(f"this node runs from a source checkout ({package_dir.parent}) that differs from the hub")
        log.info("updated to %s; restarting", version)
        asyncio.get_running_loop().call_later(0.5, self._restart)
        return {"updated": True}

    @staticmethod
    def _restart() -> None:
        logging.shutdown()
        os.execv(sys.executable, [sys.executable, "-m", "aihub", *sys.argv[1:]])

    async def dispatch(self, ws, msg: dict) -> None:
        mid, method, params = msg.get("id"), msg.get("method", ""), msg.get("params") or {}
        try:
            fn = getattr(self, "rpc_" + method, None)
            if fn is None:
                raise ValueError(f"unknown method {method}")
            res = {"id": mid, "result": await fn(**params)}
        except Exception as e:  # report every failure to the caller
            log.warning("rpc %s failed: %s", method, e)
            res = {"id": mid, "error": f"{type(e).__name__}: {e}"}
        await ws.send_str(json.dumps(res, default=str))

    # ---- main loop -----------------------------------------------------
    async def run(self) -> None:
        backoff = 1
        async with aiohttp.ClientSession() as self.session:
            watcher = asyncio.create_task(self.shares.watch())  # noqa: F841 - lives as long as the node
            while True:
                try:
                    async with self.session.ws_connect(self.hub + "/ws/node", headers=self._auth(), heartbeat=25,
                                                       max_msg_size=64 * 1024 * 1024) as ws:
                        await ws.send_str(json.dumps(self.hello()))
                        log.info("connected to %s as %s", self.hub, self.name)
                        backoff = 1
                        async for m in ws:
                            if m.type == aiohttp.WSMsgType.TEXT:
                                asyncio.create_task(self.dispatch(ws, json.loads(m.data)))
                            elif m.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                                break
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
                    log.warning("hub connection failed: %s", e)
                finally:
                    await self.desktop_terminals.close_all()
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)


def main(cfg: dict) -> None:
    asyncio.run(Node(cfg).run())
