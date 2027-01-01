"""Node daemon: runs on every machine that hosts agents.

It keeps one outbound WebSocket to the hub (so Mac/Windows need no inbound
SSH) and answers small RPCs: list/read/send/keys/launch/kill.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import platform
import re
import shlex
import shutil
import socket
import stat
import sys
import time
from pathlib import Path

import aiohttp

from . import agent_settings, codex_models, config, followups, provision, relay_send, tmux, transcript_export, transcripts
from .launch_permissions import StartPermissions
from .desktop_terminal import DesktopTerminals
from .gui import DESKTOP_TUI_NAV_ACTIONS, GuiDriver
from .shares_node import Shares, list_dirs
from .setup_probe import SPACE_ID, async_probe_workspace, find_workspace, windows_to_wsl, wsl_mount_commands

log = logging.getLogger("aihub.node")
CONVERSATION_READY_TIMEOUT = 15
MODEL_REFRESH_SECONDS = 300
# Per-agent command-line flags for the model and reasoning effort of a session. Values are checked against
# OPTION_VALUE and shell-quoted; the choices offered in the web app come from [options.<preset>] in node.toml.
AGENT_OPTION_FLAGS = {"claude": ("--model {}", "--effort {}"), "codex": ("-m {}", "-c model_reasoning_effort={}"),
                      "gemini": ("-m {}", None), "agy": ("--model {}", None)}
OPTION_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,79}")
RESUME_PRESET_CONFLICTS = {
    "claude": {"--resume", "-r", "--continue", "-c", "--session-id", "--fork-session", "--desktop",
               "--remote", "--print", "-p"},
    "codex": {"resume", "fork", "exec", "review", "app", "app-server", "mcp", "mcp-server", "--last"},
    "agy": {"--conversation", "--resume", "-r", "--continue", "-c", "--print", "-p", "--prompt",
            "--prompt-interactive", "-i", "--remote-agent", "--new-project", "acp", "login", "models"},
}
RESUME_FLAGS = {"claude": "--resume", "codex": "resume", "agy": "--conversation"}


def _codex_writer_closed(thread_id: str) -> bool:
    """A tmux pane can disappear before Codex releases the thread. Never delete or force a native lock."""
    if os.name == "posix":
        import fcntl
        try:
            with (transcripts.codex_home() / "thread-writer-locks" / f"{thread_id}.lock").open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        except OSError:
            pass  # older clients have no writer locks
    return True


class Node:
    _transcript_epoch = os.urandom(16)
    codex_refresh_in_place = False
    codex_command_requests = False
    start_permissions: dict[str, StartPermissions] | None = None
    session_sleep_enabled = False

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.name = cfg.get("name") or socket.gethostname()
        self.hub = cfg["hub"].rstrip("/")
        self.token = cfg["token"]
        self.presets: dict[str, str] = dict(cfg.get("presets") or {})
        self.agents_found: list[dict] = []
        self._options: dict = {}
        self._scan_lock = asyncio.Lock()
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
        self._answered: dict[tuple[str, str], str] = {}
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
        await asyncio.to_thread(agent_settings.connect_mcp, agent, self.hub + "/mcp", self.cfg.get("mcp_token") or self.token)
        return await self.rpc_agent_status()

    async def rpc_agents(self) -> dict:
        """Rescan agent CLIs (after installing one) and report what the hub shows in its node info."""
        async with self._scan_lock:
            await asyncio.to_thread(self._scan_agents)
            agent_settings._help_text.cache_clear()
            agent_settings._agy_models.cache_clear()
            codex_models.catalog.cache_clear()
            info = await asyncio.to_thread(self.hello)
        return {k: info[k] for k in ("presets", "agent_options", "agents_found", "hidden_agents", "mcp_tools")
                if k in info}

    async def _watch_models(self, ws) -> None:
        """Refresh native pickers without rescanning executables or touching running sessions."""
        stamp = codex_models.signature()
        deadline = time.monotonic() + MODEL_REFRESH_SECONDS
        while not ws.closed:
            await asyncio.sleep(15)
            periodic = time.monotonic() >= deadline
            if not periodic and stamp == codex_models.signature():
                continue
            async with self._scan_lock:
                codex_models.catalog.cache_clear()
                if periodic:
                    agent_settings._agy_models.cache_clear()
                    deadline = time.monotonic() + MODEL_REFRESH_SECONDS
                previous = self._options
                try:
                    options = await asyncio.to_thread(self.agent_options, refresh=True)
                except Exception as exc:
                    log.warning("Keeping previous model choices after refresh failed (%s)", type(exc).__name__)
                    continue
                stamp = codex_models.signature()  # the CLI can itself update models_cache.json
                if options != previous and not ws.closed:
                    await ws.send_json({"type": "agent_options", "agent_options": options})

    # ---- helpers -------------------------------------------------------
    def hello(self) -> dict:
        return {
            "type": "hello", "name": self.name, "os": config.os_name(),
            "hostname": socket.gethostname(), "platform": platform.platform(),
            "workspace": self.cfg.get("workspace") or "", "home": str(Path.home()),
            "presets": sorted(self.presets), "tmux": tmux.available(), "gui": self.gui.names(),
            "setup_probe": True, "cli_followups": True, "claude_followups": True, "cli_reload_mcp": True, "member_history": True, "relay_send": True,
            "busy_replies": hasattr(self, "rpc_check_delivery"),
            "sleep_conversation": self.session_sleep_enabled,
            "gemini_task_files": hasattr(self, "original_prompt"),
            "discussion_files": self.name == "mac" and hasattr(self, "_private_cwd") and bool(self.cfg.get("workspace")),
            "codex_refresh_in_place": self.codex_refresh_in_place,
            "codex_command_requests": self.codex_command_requests,
            "spaces": sorted(self.spaces), "agent_options": self.agent_options(),
            "agents_found": self.agents_found, "agents_known": agent_settings.KNOWN_AGENTS,
            "history_archive": True, "agent_history": True,
            "version": self.version, "auto_update": self.cfg.get("auto_update", True) is not False,
            "shares": True, "hidden_agents": sorted(self.cfg.get("hide_agents") or []),
        }

    @staticmethod
    def _agent_of(command: str) -> str:
        try:
            argv = shlex.split(command, posix=os.name != "nt")
        except ValueError:
            return ""
        return os.path.basename(argv[0].strip('"')).removesuffix(".exe") if argv else ""

    def agent_options(self, refresh=False) -> dict:
        """Discover preset choices in a worker. During a background refresh skip unrelated agents."""
        configured = self.cfg.get("options") or {}
        result = {}
        for preset, command in self.presets.items():
            agent = self._agent_of(command)
            if agent not in AGENT_OPTION_FLAGS:
                continue
            previous = self._options.get(preset)
            if refresh and previous and agent not in ("codex", "agy"):
                result[preset] = previous
            else:
                result[preset] = agent_settings.choices(agent, command, configured.get(preset), previous)
        self._options = result
        return result

    def _with_options(self, command: str, model: str = "", effort: str = "", fast: bool | None = None,
                      *, permissions: str | None = None, command_requests: bool = False, isolated=False) -> str:
        agent = self._agent_of(command)
        policy = None if isolated or command_requests else (self.start_permissions or {}).get(agent)
        if permissions is not None and not policy:
            raise ValueError("This launch does not accept a permission mode.")
        if policy and (flags := policy.selected(permissions).flags):
            command += " " + shlex.join(flags)
        if (model or effort) and agent not in AGENT_OPTION_FLAGS:
            raise ValueError(f"{agent or 'this agent'} does not support model or effort settings")
        if agent == "agy" and model and (not isinstance(model, str) or not agent_settings.AGY_MODEL.fullmatch(model)):
            raise ValueError("Choose a Gemini model ID from agy models")
        for flag, value in zip(AGENT_OPTION_FLAGS.get(agent, ()), (model, effort)):
            if value and flag is None:
                raise ValueError(f"{agent} has no effort setting")
            if value:
                if not isinstance(value, str) or not OPTION_VALUE.fullmatch(value):
                    raise ValueError(f"invalid option value {value!r}")
                command += " " + flag.format(shlex.quote(value))
        if fast is not None:
            if agent != "codex" or type(fast) is not bool:
                raise ValueError("Fast requires a Codex preset and a boolean value.")
            # Omitting the flag inherits config.toml or the resumed thread's last tier, even for Fast off.
            command += " -c service_tier=" + ("priority" if fast else "default")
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
            # Opaque polling hint only. Never resolve a conversation or authorize a read by this value.
            if (session.get("agent") in ("codex", "claude", "agy") and session.get("state") == "idle"
                    and isinstance(path := session.get("transcript"), str) and path):
                try:
                    s = os.stat(path)
                except (OSError, ValueError):
                    continue
                if stat.S_ISREG(s.st_mode):
                    stamp = (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
                    session["transcript_revision"] = hashlib.blake2s(
                        repr(stamp).encode(), key=self._transcript_epoch, digest_size=12).hexdigest()
        for session in self.gui.list():
            session["desktop_terminal"] = self.desktop_terminals.available(session["name"])
            sessions.append(session)
        return sessions

    async def rpc_read(self, session: str, **kw) -> dict:
        kind, _, ref = session.partition(":")
        fields = {"since", "before", "limit", "screen", "screen_hash"}
        if kind == "tmux":
            fields.update(("ansi", "ansi_hash"))
        kw = {k: v for k, v in kw.items() if k in fields}
        if kind == "tmux":
            result = await tmux.read(ref, **kw)
            info = result.get("session") or {}
            if info.get("agent") == "agy":
                info.update(agent_settings.current(result.get("transcript"), "agy"))
            return result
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

    async def rpc_history(self, limit: int = 100, agent: str | None = None) -> list[dict]:
        if agent not in (None, "claude", "codex", "agy"):
            raise ValueError("Choose a supported agent.")
        panes = await tmux.list_panes(verify_conversations=True)
        out = []
        for h in await asyncio.to_thread(transcripts.history, int(limit), agent=agent):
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

    async def rpc_conversation_history(self, conversation: str, before=None, limit: int = 80) -> dict:
        """Read a native log by exact identity. Never use the old pane or resume a session to read."""
        meta = await asyncio.to_thread(transcripts.resolve_conversation, conversation)
        agent, _ = transcripts.conversation_parts(conversation)
        if meta["conversation"] != conversation or meta["agent"] != agent:
            raise ValueError("The conversation could not be verified.")
        page = await self.rpc_history_read(meta["path"], before=before, limit=max(1, min(int(limit), 200)))
        return {**page, "conversation": conversation, "state": "changed",
                "session": {"kind": "tmux", "agent": agent, "cwd": meta["cwd"]}}

    async def rpc_resume(self, path: str, conversation: str | None = None) -> dict:
        """Use only the verified native chat. Never send a message, including when the chat is already running."""
        async with self._conversation_open:
            meta = await asyncio.to_thread(transcripts.conversation_from_path, path)
            if conversation is not None:
                agent, _ = transcripts.conversation_parts(conversation)
                if meta["path"] != path or meta["conversation"] != conversation or meta["agent"] != agent:
                    raise ValueError("The transcript does not match the selected conversation.")
            pane, _ = await self._resolve_tmux_conversation(meta, resume=True)
            if not pane or not pane.get("conversation_alive"):
                raise RuntimeError("The terminal did not confirm a live conversation pane.")
            if conversation is not None:
                if (pane.get("agent") != agent or pane.get("transcript") != path
                        or pane.get("conversation", conversation) != conversation):
                    raise ValueError("The terminal did not confirm the selected conversation.")
                if pane.get("pin_only") and not pane.get("resume_verified"):
                    # A busy Codex TUI on macOS can keep the native thread open through its app-server.
                    if agent != "codex" or not await tmux.codex_server_owner(pane, meta):
                        raise ValueError("Could not verify the conversation in the running terminal.")
                pane = dict(pane, conversation=conversation)
        return {key: value for key, value in pane.items() if key not in {"conversation_alive", "conversation_state"}}

    async def rpc_resolve_conversation(self, conversation: str, resume: bool = False, model: str = "",
                                       effort: str = "", fast: bool | None = None) -> dict:
        if type(resume) is not bool:
            raise ValueError("resume must be a boolean")
        if resume:
            async with self._conversation_open:
                meta = await asyncio.to_thread(transcripts.resolve_conversation, conversation)
                pane, resumable = await self._resolve_tmux_conversation(meta, resume=True, model=model,
                                                                        effort=effort, fast=fast)
        else:
            meta = await asyncio.to_thread(transcripts.resolve_conversation, conversation)
            pane, resumable = await self._resolve_tmux_conversation(meta, resume=False)
        return self._conversation_info(meta, pane, resumable)

    @staticmethod
    def _conversation_info(meta: dict, pane: dict | None, resumable: bool) -> dict:
        running = bool(pane and pane.get("conversation_alive"))
        state = pane["conversation_state"] if pane else "absent"
        managed = (running and state == "idle" and (not pane.get("pin_only") or pane.get("resume_verified"))
                   and pane.get("name", "").partition(":")[0] == meta["conversation"].replace(":", "-resume-"))
        return {"conversation": meta["conversation"], "title": meta["title"] or "", "agent": meta["agent"],
                "cwd": meta["cwd"], "session": pane["id"] if running else "", "resumable": resumable,
                "managed_resume": bool(managed),
                "running": running, "ready": running and state == "idle", "state": state}

    async def _refresh_codex_mcp(self, pane: dict, meta: dict) -> None:
        """Nodes advertising in-place refresh must implement it. Never fall back to closing a pane."""
        raise ValueError("Cannot refresh this chat in place.")

    async def rpc_sleep_conversation(self, session: str, conversation: str, automatic: bool = False) -> dict:
        """Only a managed local CLI can sleep. Never fall back to an unverified kill."""
        from . import session_sleep

        if (not self.session_sleep_enabled or self.name != "mac" or type(automatic) is not bool
                or not isinstance(session, str) or not re.fullmatch(r"tmux:%[0-9]+", session)):
            raise ValueError("Select a supported local task terminal.")
        if self._conversation_open.locked() or session in getattr(self, "_terminal_writes", {}):
            raise ValueError("Wait for the current terminal operation to finish.")
        async with self._conversation_open:
            self._sleeping = session
            try:
                await session_sleep.sleep(self, session, conversation, automatic)
            except (KeyError, OSError, RuntimeError) as exc:
                raise ValueError("Could not verify the original terminal and its saved chat.") from exc
            finally:
                self._sleeping = None
        return {"ok": True}

    async def rpc_restart_conversation(self, session: str, conversation: str, model: str = "",
                                       effort: str = "", fast: bool | None = None, reload_mcp: bool = False,
                                       command_requests: bool = False) -> dict:
        """Resume an idle member in the same native thread so the CLI reads settings and MCP config anew."""
        if type(reload_mcp) is not bool or not isinstance(model, str) or not isinstance(effort, str):
            raise ValueError("Invalid restart settings.")
        async with self._conversation_open:
            meta = await asyncio.to_thread(transcripts.resolve_conversation, conversation)
            agent, thread_id = transcripts.conversation_parts(conversation)
            preset = self._preset_for(agent)
            if not self._can_resume(meta, preset) or not shutil.which(shlex.split(preset)[0]):
                raise ValueError("Check the CLI executable and original working directory before restarting.")
            if agent in ("codex", "claude"):
                opts = next((self._options.get(name, {}) for name, cmd in self.presets.items() if cmd == preset), {})
                model, effort = codex_models.resolve(opts, model, effort)
                codex_models.resolve_fast(opts, model, fast)
            if type(command_requests) is not bool or (command_requests and (
                    not self.codex_command_requests or agent != "codex" or reload_mcp or model or effort or fast is not None)):
                raise ValueError("Choose one local Codex chat to enable manual command requests.")
            command = self._with_options(f"{preset} {RESUME_FLAGS[agent]} {thread_id}", model, effort, fast,
                                         command_requests=command_requests)
            if command_requests:
                # Only the resumed CLI may ask. Neither a Docker grant nor a global configuration change.
                command += " --ask-for-approval on-request -c " + shlex.quote('approvals_reviewer="user"')
            pane = await self._conversation_pane(meta)
            if (not pane or pane["id"] != session or not pane.get("conversation_alive")
                    or (pane.get("pin_only") and not pane.get("resume_verified"))
                    or pane.get("conversation_state") != "idle"):
                raise ValueError("The conversation changed or is not idle. Check the terminal before restarting.")
            await tmux.check_restart(pane)
            if reload_mcp and agent == "codex" and self.codex_refresh_in_place:
                await self._refresh_codex_mcp(pane, meta)
                return self._conversation_info(meta, pane, False)
            await tmux.kill(pane["pane"])
            if agent == "codex":
                deadline = time.monotonic() + 30
                while not _codex_writer_closed(thread_id):
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Codex still has the conversation open. Check the terminal before resuming.")
                    await asyncio.sleep(0.1)
            resumed = await self._open_conversation(meta, command)
            return self._conversation_info(meta, resumed, False)

    async def _conversation_pane(self, meta: dict) -> dict | None:
        panes = self._pinned_panes(meta, await tmux.list_panes(verify_conversations=True))
        if len(panes) > 1:
            raise ValueError("The same conversation is pinned to multiple terminal panes")
        if not panes:
            return None
        pane = panes[0]
        if pane.get("plain_codex_pin"):
            # No task marker or resume UUID. Even an idle client must still be
            # connected to the daemon holding this exact rollout and writer lock.
            if not await tmux.codex_server_owner(pane, meta):
                return dict(pane, conversation_alive=False, conversation_state="stopped")
            if pane.get("conversation_state") == "idle":
                pane["resume_verified"] = True
            return pane
        # Codex on macOS can be idle without a writable rollout until the next turn.
        # Match the direct process, managed session, exact transcript and original directory.
        # Retain pin_only so busy steering still requires a live writer.
        marker = pane.get("launch_marker")
        if (pane.get("pin_only") and (pane.get("resume_thread") == meta["conversation"]
                                     or (marker and meta.get("prompt", "").startswith(marker)))
                and pane.get("conversation_alive") and pane.get("conversation_state") == "idle"
                and os.path.realpath(pane["cwd"]) == os.path.realpath(meta["cwd"])):
            pane["resume_verified"] = True
        return pane

    async def _resolve_tmux_conversation(self, meta: dict, resume: bool, model: str = "",
                                         effort: str = "", fast: bool | None = None) -> tuple[dict | None, bool]:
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
        if agent == "claude":
            opts = next((self._options.get(name, {}) for name, cmd in self.presets.items() if cmd == preset), {})
            model, effort = codex_models.resolve(opts, model, effort)
        command = self._with_options(f"{preset} {RESUME_FLAGS[agent]} {thread_id}", model, effort, fast)
        if agent == "codex" and not _codex_writer_closed(thread_id):
            raise ValueError("Codex still has this chat open. Wait for it to close, then resume the same chat.")
        return await self._open_conversation(meta, command), False

    async def _open_conversation(self, meta: dict, command: str) -> dict:
        agent, thread_id = transcripts.conversation_parts(meta["conversation"])
        opened = await tmux.launch(command, meta["cwd"], "", f"{agent}-resume-{thread_id}", node=self.name,
                                   transcript=meta["path"])
        # Antigravity can take several seconds to authenticate and acquire its conversation lock.
        deadline = time.monotonic() + CONVERSATION_READY_TIMEOUT
        while time.monotonic() < deadline:
            pane = await self._conversation_pane(meta)
            if (pane and pane.get("conversation_alive") and pane["id"] == opened["id"]
                    and (not pane.get("pin_only") or pane.get("resume_verified"))
                    and pane.get("conversation_state") != "starting"):
                return pane
            await asyncio.sleep(0.25)
        raise RuntimeError("The terminal did not confirm a live conversation pane. Check the pane before retrying.")

    async def rpc_followup(self, session: str, conversation: str, text: str, mode: str, anchor: str = "",
                           files: list[dict] | None = None, side_scope: list[str] | None = None) -> dict:
        async with self._conversation_open:
            return await followups.deliver(self, session, conversation, text, mode, anchor, files=files,
                                           side_scope=side_scope)

    async def rpc_relay_send(self, session: str, conversation: str, text: str, *,
                             queue_reply: bool = False, user_digest: str = "", files: list[dict] | None = None) -> dict:
        if files and isinstance(text, str) and text.startswith("[AIHub discussion "):
            # Shared uploads are local copies. Never share a single chat's original-file grant.
            async with self._conversation_open:
                return await relay_send.deliver(self, session, conversation, text, queue_reply=queue_reply,
                                                user_digest=user_digest, discussion_files=files)
        if files:
            if queue_reply or not conversation.startswith("agy:") or not hasattr(self, "original_prompt"):
                raise followups.NotReady("This conversation cannot receive task attachments.")
            if any("original_id" in item for item in files):
                text, paths = await self.original_prompt(session, text, files, working=False)
            else:
                paths = await self.fetch_files(files)
                text = self._with_paths(text, paths) if text.strip() else followups.attachment_message(text, paths)
        # Never resume, reconfigure or restart a terminal halfway through a relay.
        async with self._conversation_open:
            result = await relay_send.deliver(self, session, conversation, text,
                                              queue_reply=queue_reply, user_digest=user_digest)
        return {**result, "files": paths} if files and result.get("ok") else result

    async def rpc_send(self, session: str, text: str = "", files: list | None = None, submit: bool = True) -> dict:
        kind, _, ref = session.partition(":")
        paths = await self.fetch_files(files or [])
        if kind == "tmux":
            if submit and (text or paths):
                kind_name = (await tmux.run("display-message", "-p", "-t", ref, "#{@aihub_agent}")).strip()
                if kind_name in ("codex", "agy"):
                    screen = await tmux.capture(ref, 0)
                    if tmux.conversation_terminal_state(kind_name, screen) in ("attention", "busy"):
                        raise followups.NotReady("Check the terminal or select Steer.")
                # The Agents page has no task binding. Use the live Gemini UUID if
                # one exists. An empty new terminal still needs its first prompt.
                if kind_name == "agy" and hasattr(self, "rpc_check_delivery") and not text.lstrip().startswith(("/", "!")):
                    pane = await tmux.pane_info(ref)
                    if pane.get("agent") != "agy":
                        raise followups.NotReady("The terminal changed. Open the chat again.")
                    if chat := pane.get("conversation"):
                        body = (self._with_paths(text, paths) if text.strip()
                                else followups.attachment_message(text, paths))
                        result = await self.rpc_relay_send(session, chat, body.replace("\r\n", "\n"))
                        if result.get("delivery") != "delivered":
                            if result.get("delivery") == "not_attempted":
                                raise followups.NotReady(result["error"])
                            return {"ok": False, "delivery": "unknown",
                                    "error": "Check Gemini's terminal and chat before retrying."}
                        return {**result, "files": paths}
            await tmux.send(ref, self._with_paths(text, paths), submit)
            return {"ok": True, "files": paths}
        if kind == "gui":
            return await self.gui.send(ref, text, paths, submit)
        raise KeyError(session)

    async def rpc_keys(self, session: str, keys: list[str], screen_hash: str | None = None,
                       conversation: str | None = None, selection: list[int] | None = None,
                       text: str | None = None) -> dict:
        kind, _, ref = session.partition(":")
        if kind != "tmux":
            raise ValueError("raw keys are only supported for tmux sessions")
        if text is not None:
            if keys != [] or screen_hash is not None or conversation is not None or selection is not None:
                raise ValueError("Send terminal text separately from keys and approvals.")
            async with self._conversation_open:
                await tmux.type_text(ref, text, private_cwd=getattr(self, "_private_cwd", None))
            return {"ok": True}
        if selection is not None:
            if (keys or not isinstance(selection, list) or not 1 <= len(selection) <= 9
                    or any(type(i) is not int or not 1 <= i <= 9 for i in selection)
                    or len(set(selection)) != len(selection) or not isinstance(screen_hash, str)):
                raise ValueError("Choose the visible Gemini options once each.")
        if screen_hash is None:  # the regular Terminal keyboard
            await tmux.keys(ref, keys)
            return {"ok": True}
        if (not re.fullmatch(r"%\d+", ref) or not isinstance(screen_hash, str)
                or not re.fullmatch(r"[0-9a-f]{12}", screen_hash) or not isinstance(keys, list)
                or selection is None and (len(keys) != 1 or keys[0] not in
                   ("1", "2", "3", "4", "5", "y", "n", "Up", "Down", "Enter", "Escape"))):
            raise ValueError("Choose a single response to the visible approval request.")
        agent, _ = transcripts.conversation_parts(conversation)
        async with self._conversation_open:
            target = session, conversation
            if self._answered.get(target) == screen_hash:
                raise ValueError("Already answered this prompt. Check the terminal.")
            meta = await asyncio.to_thread(transcripts.resolve_conversation, conversation)
            pane = await self._conversation_pane(meta)
            if (meta["conversation"] != conversation or meta["agent"] != agent
                    or not pane or not pane.get("conversation_alive") or pane["id"] != session
                    or (pane.get("pin_only") and not await tmux.codex_server_owner(pane, meta))):
                raise ValueError("The terminal no longer matches this conversation.")
            mode, sync = (await tmux.run("display-message", "-p", "-t", ref,
                                         "#{pane_in_mode} #{synchronize-panes}")).split()
            if mode != "0" or sync not in ("0", "off"):
                raise ValueError("Check terminal copy mode and pane synchronization.")
            page = await tmux.read(ref, limit=1)
            live = page.get("session") or {}
            if (page.get("state") != "attention" or page.get("screen_hash") != screen_hash
                    or live.get("id") != session or live.get("agent") != agent
                    or live.get("transcript") != meta["path"] or live.get("conversation", conversation) != conversation):
                raise ValueError("The approval prompt changed. Check the current terminal.")
            screen = page.get("screen") or ""
            if selection is not None:
                question = tmux.agy_question(screen)
                if (agent != "agy" or not question or question["read_only"]
                        or max(selection) > len(question["choices"])):
                    raise ValueError("Check the current Gemini question in Terminal.")
                await self._answer_question(ref, meta, question, selection, target, screen_hash)
                return {"ok": True}
            if agent == "agy" and tmux.agy_question(screen):
                raise ValueError("Review all Gemini choices before submitting.")
            if agent == "codex" and keys[0].isdigit() and tmux.SUBMIT_FOOTER_RE.search(screen):
                # A previous four-choice prompt can still be in the scrollback above a two-choice menu.
                # Only count rows from the currently displayed picker.
                rows = screen.splitlines()[-80:]
                start = next((i for i in reversed(range(len(rows)))
                              if re.match(r"^[ \t│❯›»>]*1\.[ \t]+\S", rows[i])), None)
                screen = "\n".join(rows[start:]) if start is not None else ""
            if (not screen or keys[0] in ("y", "n") and not re.search(r"(?:\[y/n\]|\(y/n\))\s*│?\s*$", screen, re.I)
                    or keys[0].isdigit() and not re.search(rf"^[ \t│❯›»>]*{keys[0]}[.)][ \t]+\S", screen, re.M)):
                raise ValueError("This choice is not visible in the current prompt.")
            # Mark before sending. Even if the transport fails, do not submit the same decision twice.
            self._answered[target] = screen_hash
            if len(self._answered) > 256:
                self._answered.pop(next(iter(self._answered)))
            await tmux.keys(ref, keys)
        return {"ok": True}

    async def _answer_question(self, ref, meta, question, selection, target, screen_hash):
        """A digit toggles one checkbox. Check the redraw before every subsequent key."""
        async def verify():
            pane = await self._conversation_pane(meta)
            flags = await tmux.run("display-message", "-p", "-t", ref, "#{pane_in_mode} #{synchronize-panes}")
            if (not pane or not pane.get("conversation_alive") or pane["id"] != target[0]
                    or pane.get("conversation") != target[1] or flags.strip() not in ("0 off", "0 0")
                    or tmux.agy_question(await tmux.capture(ref, 0)) != question):
                raise ValueError("The question or terminal changed. Check the selections in Terminal.")

        def remember(value):
            self._answered[target] = value
            if len(self._answered) > 256:
                self._answered.pop(next(iter(self._answered)))

        remember(screen_hash)
        for i, choice in enumerate(question["choices"], 1):
            if choice["checked"] == (i in selection):
                continue
            await verify()
            # Only validated, one-based digits from the parsed menu are sent.
            await tmux.run("send-keys", "-t", ref, "-l", str(i))
            updated = [dict(row) for row in question["choices"]]
            updated[i - 1]["checked"] = not choice["checked"]
            expected = dict(question, choices=updated, cursor=i)
            for _ in range(12):
                await asyncio.sleep(0.05)
                observed = tmux.agy_question(await tmux.capture(ref, 0))
                if observed == expected:
                    question = expected
                    break
                if observed and observed != question:
                    raise ValueError("The Gemini question changed. Review it in Terminal.")
            else:
                raise ValueError("Gemini did not confirm the selection. Check Terminal before continuing.")
        # Guard the final, already checked screen against a second click from another tab.
        page = await tmux.read(ref, limit=1)
        if page.get("state") != "attention" or tmux.agy_question(page.get("screen") or "") != question:
            raise ValueError("The Gemini question changed before submission.")
        await verify()
        remember(page["screen_hash"])
        await tmux.keys(ref, ["Enter"])

    async def rpc_launch(self, preset: str, cwd: str = "", prompt: str = "", name: str = "", model: str = "",
                         effort: str = "", fast: bool | None = None, permissions: str | None = None) -> dict:
        if preset not in self.presets:
            self._refuse_hidden(preset)
            raise ValueError(f"unknown preset {preset!r}; configured: {sorted(self.presets)}")
        cwd = os.path.expanduser(cwd or "~")
        if not os.path.isdir(cwd):
            raise ValueError(f"directory does not exist on {self.name}: {cwd}")
        if self._agent_of(self.presets[preset]) == "claude":
            model, effort = codex_models.resolve(self._options.get(preset, {}), model, effort)
        command = self._with_options(self.presets[preset], model, effort, fast, permissions=permissions)
        # Snapshot before awaiting the CLI. Setup can change while a launch is pending.
        policy = (self.start_permissions or {}).get(self._agent_of(command))
        launch = {"launch_permissions": policy.describe(permissions)} if policy else {}
        pane = await tmux.launch(command, cwd, prompt, name, node=self.name)
        return {**pane, **launch} if launch else pane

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
            # Raw terminal keys and file downloads can run outside the conversation
            # lock. Keep concurrent writes to independent agents possible.
            session = params.get("session")
            side_write = method == "side_question" and any(k in params for k in ("question", "key", "transfer"))
            if (self.session_sleep_enabled and (side_write or method in ("send", "send_verified", "keys", "relay_send",
                                                                        "followup", "restart_conversation", "kill"))
                    and isinstance(session, str) and session.startswith("tmux:")):
                if session == getattr(self, "_sleeping", None):
                    raise followups.NotReady("This terminal is going to sleep. Resume the agent before sending.")
                writes = vars(self).setdefault("_terminal_writes", {})
                side = vars(self).setdefault("_side_writes", set())
                if session in side and method in ("relay_send", "send_verified"):
                    # A relay racing a side question is still safe to queue.
                    result = dict(ok=False, delivery="not_attempted", error="A side question is being submitted.")
                    await ws.send_str(json.dumps({"id": mid, "result": result}))
                    return
                if session in side or (side_write and session in writes):
                    raise followups.NotReady("Another input is in progress. Wait for it to finish.")
                if side_write:
                    side.add(session)
                writes[session] = writes.get(session, 0) + 1
                try:
                    result = await fn(**params)
                finally:
                    if side_write:
                        side.discard(session)
                    writes[session] -= 1
                    if not writes[session]:
                        del writes[session]
            else:
                result = await fn(**params)
            res = {"id": mid, "result": result}
        except Exception as e:  # report every failure to the caller
            # The periodic sweep normally declines recently active or protected panes.
            skipped = method == "sleep_conversation" and params.get("automatic") is True and isinstance(e, ValueError)
            (log.debug if skipped else log.warning)("rpc %s failed: %s", method, e)
            res = {"id": mid, "error": f"{type(e).__name__}: {e}"}
            if isinstance(e, followups.NotReady):
                res["delivery"] = "not_attempted"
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
                        self._transcript_epoch = os.urandom(16)  # invalidate idle pages even on a brief reconnect
                        await ws.send_str(json.dumps(await asyncio.to_thread(self.hello)))
                        log.info("connected to %s as %s", self.hub, self.name)
                        backoff = 1
                        models = asyncio.create_task(self._watch_models(ws))
                        try:
                            async for m in ws:
                                if m.type == aiohttp.WSMsgType.TEXT:
                                    asyncio.create_task(self.dispatch(ws, json.loads(m.data)))
                                elif m.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                                    break
                        finally:
                            models.cancel()
                            await asyncio.gather(models, return_exceptions=True)
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
                    log.warning("hub connection failed: %s", e)
                finally:
                    await self.desktop_terminals.close_all()
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)


def main(cfg: dict) -> None:
    asyncio.run(Node(cfg).run())
