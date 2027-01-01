"""Single-Mac runner. Both the hub and the CLI node live in this user's LaunchAgent."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import http.client
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import tomllib

from aiohttp import web

from . import agent_settings, claude_models, codex_mcp, codex_models, followups, idle_sessions, tmux, transcripts
from .hub import COOKIE, Hub
from .launch_permissions import MODES, StartPermissions
from .memory_context import ChatMemory
from .discussions import Discussions
from .launch_prompts import LaunchPrompts
from .artifact_review import ArtifactReview
from .artifact_api import ArtifactAPI
from .tracked_artifacts import TrackedArtifacts
from .isolation import Isolation, isolated_command
from .collaboration import Collaboration
from .linked_chats import LinkedChats
from .original_files import OriginalFiles
from .node import Node
from .usage import TokenUsage
from . import side_question

ROOT = Path.home() / "Library" / "Application Support" / "AIHub"
ADDRESS = "127.0.0.1"
LOOPBACK = {ADDRESS, "::1"}
ALIAS = "aihub.local"
PORT = 8765
TICKET_SECONDS = 90


def secret(data: Path, name: str = "access-token") -> str:
    file = data / name
    if not file.exists():
        with file.open("x", encoding="ascii") as out:
            file.chmod(0o600)
            out.write(secrets.token_urlsafe(32) + "\n")
    if file.is_symlink() or file.stat().st_uid != os.getuid():
        raise ValueError("Invalid AIHub token file owner or type")
    file.chmod(0o600)
    token = file.read_text(encoding="ascii").strip()
    if len(token) < 32:
        raise ValueError("Invalid AIHub access token")
    return token


def issue_ticket(data: Path) -> str:
    folder = data / "tickets"
    folder.mkdir(mode=0o700, exist_ok=True)
    for old in folder.glob("*.ticket"):
        with contextlib.suppress(FileNotFoundError):
            if time.time() - old.stat().st_mtime > TICKET_SECONDS:
                old.unlink()
    code = secrets.token_hex(32)
    name = hashlib.sha256(code.encode()).hexdigest()
    (folder / (name + ".ticket")).touch(mode=0o600, exist_ok=False)
    return code


def consume_ticket(data: Path, code: str) -> bool:
    if not isinstance(code, str) or not re.fullmatch("[0-9a-f]{64}", code):
        return False
    name = hashlib.sha256(code.encode()).hexdigest()
    file = data / "tickets" / (name + ".ticket")
    try:
        age = time.time() - file.stat().st_mtime
        file.unlink()  # exclusive redemption even if two tabs open at once
        return 0 <= age <= TICKET_SECONDS
    except OSError:
        return False


class MacHub(Hub):
    local_resume_node = "mac"
    compact_task_notes = True

    def __init__(self, cfg, data):
        super().__init__(cfg)
        self.data = data
        self.start_permissions = {agent: StartPermissions(data, agent) for agent in MODES}
        self.linked_chats = LinkedChats(self, data)
        self.token_usage = TokenUsage(self)
        self.original_files = OriginalFiles(self)
        self.launch_prompts = LaunchPrompts(self, data)
        self.memories = ChatMemory(data, self.changed)
        self.artifact_review = ArtifactReview(data, self.changed)
        self.tracked_artifacts = TrackedArtifacts(self.root, data)
        self.artifact_api = ArtifactAPI(self)
        self.isolation = Isolation(self, data, f"http://{ADDRESS}:{PORT}")
        if cfg.get("task_collaboration"):
            self.collaboration = Collaboration(self, data)
            self.discussions = Discussions(self, data)
        # Verify the same chat evidence without enabling relays or opening an inactive queue.
        self.memory_access = self.collaboration or Collaboration(self, data, verify_only=True)
        self.idle_sessions = idle_sessions.IdleSessions(self, data)

    async def _close_review(self, app):
        await self.artifact_review.close()

    async def login(self, req):
        body = await req.json()
        if not isinstance(body, dict):
            raise web.HTTPBadRequest()
        if "ticket" not in body:
            return await super().login(req)
        if not consume_ticket(self.data, body["ticket"]):
            raise web.HTTPUnauthorized()
        resp = web.json_response({"ok": True}, headers={"Cache-Control": "no-store"})
        resp.set_cookie(COOKIE, self.token, httponly=True, samesite="Strict", max_age=365*86400)
        return resp

    @web.middleware
    async def local_only(self, req, handler):
        hosts = {f"{h}:{PORT}" for h in (ADDRESS, ALIAS, "localhost", "[::1]")}
        if req.remote not in LOOPBACK or req.host.lower() not in hosts:
            raise web.HTTPForbidden()
        origin = req.headers.get("Origin")
        if origin and origin.lower() != "http://" + req.host.lower():
            raise web.HTTPForbidden()
        return await handler(req)

    def app(self):
        app = super().app()
        self.linked_chats.register(app)
        app.router.add_get("/api/usage", self.token_usage.read)
        self.original_files.register(app)
        self.launch_prompts.register(app)
        self.artifact_api.register(app)
        side_question.register(self, app)
        app.cleanup_ctx.append(self.idle_sessions.run)
        app.on_cleanup.append(self._close_review)
        self.isolation.register(app)
        app.middlewares.insert(0, self.local_only)
        return app


def save_claude_mcp(config: Path, token: str) -> None:
    server = {"type": "http", "url": f"http://{ADDRESS}:{PORT}/mcp",
              "headers": {"Authorization": f"Bearer {token}"}}
    agent_settings._save_mcp(config, json.dumps({"mcpServers": {"aihub": server}}))


def configure_claude(data: Path, settings: dict, token: str) -> dict:
    """Resolve a Claude-compatible client using only the Mac's private node configuration."""
    profile = settings.get("claude_adapter", {})
    if not isinstance(profile, dict):
        raise ValueError("Expected a [claude_adapter] table in node.toml.")
    binary = profile.get("executable", "claude")
    directory = profile.get("config_dir", "")
    help_args = profile.get("help_args", ["--help"])
    isolation_flag = profile.get("isolation_flag", "")
    if (not isinstance(binary, str) or not binary or not isinstance(directory, str)
            or not isinstance(help_args, list) or not help_args
            or not all(isinstance(arg, str) and arg and arg.isprintable() for arg in help_args)
            or not isinstance(isolation_flag, str)
            or isolation_flag and not re.fullmatch(r"--[a-z][a-z0-9-]*", isolation_flag)):
        raise ValueError("Invalid Claude adapter options in node.toml.")
    binary = shutil.which(os.path.expanduser(binary))
    if not binary:
        return {}
    folder = data / "claude-adapter"
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077:
        raise ValueError("Invalid private Claude adapter directory.")
    adapter, config = folder / "claude", folder / "mcp.json"
    if Path(binary).resolve() == adapter.resolve():
        raise ValueError("The Claude adapter must point to the original executable.")
    script = "#!/bin/sh\n"
    if directory:
        home = Path(directory).expanduser()
        if not home.is_absolute():
            raise ValueError("Use an absolute path for the Claude configuration directory.")
        os.environ["CLAUDE_CONFIG_DIR"] = str(home)
        script += "export CLAUDE_CONFIG_DIR=" + shlex.quote(str(home)) + "\n"
    if help_args != ["--help"]:
        script += 'if [ "$1" = --help ]; then set -- ' + shlex.join(help_args) + '; fi\n'
    # Keep a stable pane identity for discovery and resume, regardless of the executable's name.
    script += shlex.quote(binary) + ' "$@"\nexit $?\n'
    save_claude_mcp(config, token)
    agent_settings._save_mcp(adapter, script)
    adapter.chmod(0o700)
    os.environ["PATH"] = str(folder) + os.pathsep + os.environ["PATH"]
    return {"claude_binary": binary, "claude_mcp_file": config, "claude_isolation_flag": isolation_flag}


def claude_signed_in(binary: str) -> bool | None:
    try:
        status = subprocess.run([binary, "auth", "status", "--json"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=6)
        value = json.loads(status.stdout).get("loggedIn")
        return value if isinstance(value, bool) else None
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return None


def local_mcp(token: str, settings: dict) -> dict:
    """Keep delegation opt-in on each Mac, scoped to the local node and MCP credential."""
    allow = ["read", "tasks"]
    if settings.get("agent_delegation") is True:
        allow.extend(("send", "start", "handoff"))
    # This launcher builds the Hub config from node.toml. Only import the
    # capacity setting, never additional permissions or credentials.
    limits = settings.get("mcp", {})
    limit = limits.get("max_concurrent", 8) if isinstance(limits, dict) else None
    if type(limit) is not int or limit < 0:
        raise ValueError("Expected a non-negative integer for mcp.max_concurrent in node.toml.")
    return {"max_concurrent": limit,
            "tokens": [{"name": "local-cli", "token": token, "allow": allow, "nodes": ["mac"]}]}


def check_mcp(agent: str, token: str, claude_config: Path | None = None, *, delegation=False) -> int:
    """Probe the local tools using the client's saved credential. Never follow a configured URL or redirect."""
    if agent == "claude" and claude_config:
        servers = agent_settings._json_file(claude_config).get("mcpServers")
        if not isinstance(servers, dict) or not isinstance(servers.get("aihub"), dict):
            return 0
        server = servers["aihub"]
    else:
        server = agent_settings.mac_mcp_server(agent)
    url = server.get("serverUrl" if agent == "agy" else "url")
    headers = server.get("http_headers" if agent == "codex" else "headers")
    if url != f"http://{ADDRESS}:{PORT}/mcp" or not isinstance(headers, dict) or not token:
        return 0
    auth = headers.get("Authorization")
    if not isinstance(auth, str) or not secrets.compare_digest(auth.encode(), ("Bearer " + token).encode()):
        return 0
    required = codex_mcp.required_tools(delegation)
    conn = http.client.HTTPConnection(ADDRESS, PORT, timeout=3)
    try:
        conn.request("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}),
                     {"Authorization": auth, "Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status == 200:
            names = {t["name"] for t in json.load(response)["result"]["tools"]}
            if agent == "codex":
                for key in ("enabled_tools", "disabled_tools"):
                    if key in server:
                        if not isinstance(server[key], list):
                            return 0
                        if key == "enabled_tools":
                            names.intersection_update(server[key])
                        else:
                            names.difference_update(server[key])
            if required <= names:
                return len(names)
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        pass
    finally:
        conn.close()
    return 0


class MacNode(Node):
    session_sleep_enabled = True
    codex_refresh_in_place = True
    codex_command_requests = True
    file_followups = True

    async def _refresh_codex_mcp(self, pane: dict, meta: dict) -> None:
        delegation = self.cfg.get("agent_delegation") is True
        if not await codex_mcp.refresh(pane, meta, delegation):
            raise ValueError("Codex queued an MCP refresh. Your chat is open. Check again after your next turn.")

    async def rpc_list_sessions(self) -> list[dict]:
        sessions = await super().rpc_list_sessions()
        # A queued refresh can complete at the next turn. Only probe marked Codex clients
        # once per change to their native log, never re-queue a reload during polling.
        checked = getattr(self, "_mcp_checked", {})
        marked = {s["id"]: s for s in sessions if s.get("agent") == "codex" and s.get("mcp_missing")
                  and s.get("transcript")}
        self._mcp_checked = {k: v for k, v in checked.items() if k in marked}
        for sid, session in marked.items():
            try:
                path = session["transcript"]
                stamp = (path, Path(path).stat().st_mtime_ns)
                if self._mcp_checked.get(sid) == stamp:
                    continue
                self._mcp_checked[sid] = stamp
                meta = await asyncio.to_thread(transcripts.conversation_from_path, path)
                pane = await self._conversation_pane(meta)
                if (pane and pane["id"] == sid and pane.get("mcp_missing") and pane.get("conversation_alive")
                        and await codex_mcp.refresh(pane, meta, self.cfg.get("agent_delegation") is True, reload=False)):
                    session.pop("mcp_missing", None)
            except (ValueError, OSError, RuntimeError):
                continue  # an unverified client retains the Reload MCP action
        return sessions

    def _read_options(self, preset: str, command: str) -> dict | None:
        """Run just one preset's native discovery, with no user messages or active chat changes."""
        cfg = (self.cfg.get("options") or {}).get(preset) or {}
        binary = shlex.split(command)[0]
        if preset == "claude" and self.cfg.get("claude_binary"):
            return claude_models.choices(binary, cfg)
        if preset == "agy":
            agent_settings._agy_models.cache_clear()
            return agent_settings.agy_choices(command, cfg)
        if preset == "codex":
            codex_models.catalog.cache_clear()
            opts = codex_models.choices(binary, cfg)
            if opts and not opts.get("catalog_cached"):
                return opts
        return None

    async def _update_options(self, preset: str, command: str) -> dict:
        try:
            choices = await asyncio.to_thread(self._read_options, preset, command)
        except (OSError, ValueError, subprocess.SubprocessError):
            choices = None
        async with self._scan_lock:
            if self.presets.get(preset) != command:
                raise ValueError("The preset changed during discovery.")
            if choices:
                self._options = {**self._options, preset: choices}
            return {"options": self._options.get(preset, {}), "stale": not bool(choices)}

    async def rpc_refresh_options(self, preset: str) -> dict:
        """Each new picker requests a fresh list. Concurrent readers share only an in-flight request."""
        if preset not in ("codex", "agy", "claude") or preset not in self.presets:
            raise ValueError("Choose a configured agent.")
        if not hasattr(self, "_picker_jobs"):
            self._picker_jobs = {}
        job = self._picker_jobs.get(preset)
        if job is None or job.done():
            job = asyncio.create_task(self._update_options(preset, self.presets[preset]))
            self._picker_jobs[preset] = job
        return await asyncio.shield(job)

    async def _watch_models(self, ws) -> None:
        # Warm Claude once after connecting. A slow wrapper must not delay task history at startup.
        if "claude" in self.presets:
            with contextlib.suppress(ValueError):
                result = await self.rpc_refresh_options("claude")
                if not result["stale"] and not ws.closed:
                    await ws.send_json({"type": "agent_options", "agent_options": self._options})
        await super()._watch_models(ws)

    async def rpc_agents(self) -> dict:
        info = await super().rpc_agents()
        if "claude" in self.presets:
            await self.rpc_refresh_options("claude")
            info["agent_options"] = self._options
        return info

    def _mcp_count(self, agent):
        return check_mcp(agent, self.cfg.get("mcp_token", ""), self.cfg.get("claude_mcp_file"),
                         delegation=self.cfg.get("agent_delegation") is True)

    def hello(self):
        # One local disk. No rclone/WebDAV service or duplicate copy of chat history.
        counts = {a: self._mcp_count(a) for a in self.presets}
        # Adding the optional Claude preset must not silently switch the default task member.
        default = next((p for p in ("agy", "codex") if p in self.presets), "")
        return {**super().hello(), "default_preset": default, "model_refresh": True, "image_followups": True,
                "codex_start_permissions": bool(self.start_permissions),
                "permission_presets": sorted(set(self.start_permissions or {}) & self.presets.keys()),
                "original_files": hasattr(self, "original_files"),
                "file_followups": self.file_followups, "delivery_receipts": True, "shares": False, "history_archive": False, "codex_history": True,
                "claude_isolation": bool(self.cfg.get("claude_binary") and self.cfg.get("claude_mcp_file")
                                         and self.cfg.get("claude_isolation_flag")),
                "mcp_tools": counts, "local_task_status": True, "launch_prompts": True}

    async def rpc_agent_status(self):
        rows = await super().rpc_agent_status()
        for row in rows:
            if row["agent"] in self.presets:
                count = await asyncio.to_thread(self._mcp_count, row["agent"])
                row.update(mcp_tools=count, mcp=bool(count))
                if row["agent"] == "claude":
                    row.update(signed_in=await asyncio.to_thread(claude_signed_in, self.cfg["claude_binary"]),
                               mcp_url=self.hub + "/mcp" if count else "")
        return rows

    async def rpc_connect_mcp(self, agent: str) -> list[dict]:
        if agent == "claude" and self.cfg.get("claude_binary"):
            # Never register the local token in the user's unrelated Claude settings.
            save_claude_mcp(self.cfg["claude_mcp_file"], self.cfg["mcp_token"])
            return await self.rpc_agent_status()
        if agent not in ("codex", "agy"):
            return await super().rpc_connect_mcp(agent)
        before = agent_settings.mac_mcp_server(agent)
        running = [p["pane"] for p in await tmux.list_panes() if p["agent"] == agent]
        rows = await super().rpc_connect_mcp(agent)
        if before != agent_settings.mac_mcp_server(agent):
            # Includes terminals started by an older release. A new pane never inherits this option.
            for pane in running:
                with contextlib.suppress(RuntimeError):  # closed while connecting
                    await tmux.run("set-option", "-p", "-t", pane, "@aihub_mcp_missing", "1")
        return rows

    def _private_cwd(self, cwd):
        workspace = self.cfg.get("workspace")
        return bool(workspace and cwd and Path(cwd).expanduser().resolve().is_relative_to(
            Path(workspace).resolve().parent / "isolated"))

    async def original_prompt(self, session, text, files, *, working):
        """Resolve on the target Mac only, immediately before constructing the native input."""
        try:
            keys = [item["original_id"] for item in files if "original_id" in item]
            others = [item for item in files if "original_id" not in item]
            if working:
                for item in others:
                    followups.check_upload(item)
                copies = [Path(self.cfg["workspace"]) / item["rel"] for item in others]
                copies = await asyncio.to_thread(followups.checked_paths, others, copies)
            else:
                copies = await self.fetch_files(others) if others else []
            originals = await self.original_files.resolve(keys, await self.rpc_list_sessions(), session)
            if len(copies) != len(others):
                raise ValueError("Not all files reached the agent.")
            local, uploaded = iter(originals), iter(copies)
            paths = [next(local) if "original_id" in item else next(uploaded) for item in files]
            return followups.attachment_message(text, paths, originals=True), paths
        except (ValueError, RuntimeError, OSError) as exc:
            raise followups.NotReady(str(exc) if isinstance(exc, ValueError) else
                                     "Could not verify original files. Select them again.") from exc

    async def rpc_check_delivery(self, delivery_id, recover=False):
        from . import relay_send

        if type(recover) is not bool or not isinstance(delivery_id, str) or not re.fullmatch("[a-f0-9]{32}", delivery_id):
            raise ValueError("Invalid delivery check.")
        if recover:
            async with self._conversation_open:
                return await relay_send.check(self, delivery_id, recover=True)
        return await relay_send.check(self, delivery_id)

    async def rpc_send_verified(self, session, text):
        """MCP text sends use the same verified input path as task relays."""
        if not re.fullmatch(r"tmux:%\d+", session):
            raise ValueError("Expected a local terminal.")
        pane = await tmux.pane_info(session.partition(":")[2])
        if not pane.get("agent") or pane.get("is_agent") is False:
            return {"ok": False, "delivery": "not_attempted", "error": "No active agent in this terminal."}
        if pane["agent"] not in ("codex", "claude", "agy"):
            if pane.get("is_agent") and tmux.AGENT_RE.fullmatch(pane["agent"]):
                return await self.rpc_send(session, text)
            return {"ok": False, "delivery": "not_attempted", "error": "Unrecognized terminal agent."}
        if not pane.get("transcript"):
            return {"ok": False, "delivery": "not_attempted", "error": "No verified native chat in this terminal."}
        try:
            meta = await asyncio.to_thread(transcripts.conversation_from_path, pane["transcript"])
            if meta["agent"] != pane["agent"] or pane.get("conversation", meta["conversation"]) != meta["conversation"]:
                raise ValueError("Changed chat")
        except (ValueError, OSError, KeyError):
            return {"ok": False, "delivery": "not_attempted", "error": "The native chat changed. Check the terminal."}
        return await self.rpc_relay_send(session, meta["conversation"], text)

    async def rpc_send(self, session, text="", files=None, submit=True):
        if not any("original_id" in item for item in files or []):
            return await super().rpc_send(session, text, files, submit)
        prompt, paths = await self.original_prompt(session, text, files, working=False)
        result = await super().rpc_send(session, prompt, [], submit)
        return {**result, "files": paths}

    async def rpc_side_question(self, session, binding, scope=None, **action):
        if not re.fullmatch(r"tmux:%[0-9]+", session):
            raise ValueError("Select a local terminal.")
        if "receipt" in action:
            return await followups.side_receipt(self, session, binding, scope, action["receipt"])
        if not action:
            return await side_question.read(self, session, binding, scope=scope)
        async with self._conversation_open:
            if "transfer" in action:
                return await side_question.leave_for_main(self, session, binding, scope, action["transfer"])
            return await side_question.write(self, session, binding, **action)

    async def rpc_codex_permissions(self, session, conversation):
        """Open the native picker. No profile, selection or approval is supplied by the hub."""
        async with self._conversation_open:
            if transcripts.conversation_parts(conversation)[0] != "codex":
                raise ValueError("Choose a Codex chat.")
            meta = await asyncio.to_thread(transcripts.resolve_conversation, conversation)
            pane = await self._conversation_pane(meta)
            if (not pane or pane["id"] != session or not pane.get("conversation_alive")
                    or pane.get("conversation_state") != "idle" or pane.get("native_busy")
                    or pane.get("pin_only") and not pane.get("resume_verified")):
                raise ValueError("Check the current Codex chat and wait for it to be idle.")
            await tmux.check_restart(pane)
            ref = pane["pane"]
            pid = await followups.check_composer(ref, "codex", "", "idle")
            await tmux.run("send-keys", "-t", ref, "-l", "/permissions")
            await asyncio.sleep(0.3)
            frame = await tmux.capture(ref, 0)
            props = await tmux.run("display-message", "-p", "-t", ref, "#{pane_pid} #{synchronize-panes}")
            if (props.split() not in ([pid, "off"], [pid, "0"]) or not any(
                    re.fullmatch(r"[\s│]*[›»]\s+/permissions\s*[│]?", line)
                    for line in frame.splitlines()[-12:])):
                raise ValueError("Check /permissions in the Codex terminal. No selection was made.")
            await tmux.run("send-keys", "-t", ref, "Enter")
            return {"ok": True}

    async def rpc_resolve_conversation(self, conversation, resume=False, model="", effort="", fast=None):
        try:
            return await super().rpc_resolve_conversation(conversation, resume, model, effort, fast)
        except ValueError:
            # Without an initial prompt Claude may not have written a log yet. Only accept the
            # exact launch pin in its own private directory and a verified, live Claude process.
            if resume is not False or not isinstance(conversation, str) or not conversation.startswith("claude:"):
                raise
            _, thread = transcripts.conversation_parts(conversation)
            for pane in await tmux.list_panes(verify_conversations=True):
                cwd = pane.get("cwd")
                if not pane.get("conversation_alive") or pane.get("agent") != "claude" or not self._private_cwd(cwd):
                    continue
                expected = transcripts.claude_project_dir(cwd) / f"{thread}.jsonl"
                if (pane.get("transcript") == str(expected) and not expected.exists()
                        and (Path(cwd).parent / "mcp.json").is_file()):
                    return self._conversation_info(dict(conversation=conversation, agent="claude",
                                                        title="", cwd=cwd), pane, False)
            raise

    def _can_resume(self, meta, preset):
        return not self._private_cwd(meta.get("cwd")) and super()._can_resume(meta, preset)

    async def _resolve_tmux_conversation(self, meta, resume, **kw):
        if resume and self._private_cwd(meta.get("cwd")):
            raise ValueError("An isolated conversation cannot resume as a regular Claude agent.")
        return await super()._resolve_tmux_conversation(meta, resume, **kw)

    async def rpc_launch(self, preset, cwd="", model="", isolation_id="", **kw):
        if isolation_id:
            if "permissions" in kw:
                raise ValueError("Permission overrides are unavailable for isolated agents.")
            config = self.cfg.get("claude_mcp_file")
            flag = self.cfg.get("claude_isolation_flag")
            if (preset != "claude" or not self.cfg.get("claude_binary") or not config or not flag
                    or not re.fullmatch("[0-9a-f]{32}", isolation_id)):
                raise ValueError("Configure an isolation-capable Claude client on this Mac first.")
            folder = Path(self.cfg["workspace"]).resolve().parent / "isolated" / isolation_id
            if (str(folder / "cli") != cwd or Path(cwd).resolve() != Path(cwd)
                    or not (folder / "mcp.json").is_file() or (folder / "mcp.json").is_symlink()):
                raise ValueError("Invalid isolated client folder.")
            model, effort = codex_models.resolve(self._options.get("claude", {}), model, kw.get("effort", ""))
            command = isolated_command(Path(config).with_name("claude"), folder / "mcp.json", flag)
            return await tmux.launch(self._with_options(command, model, effort, kw.get("fast"), isolated=True),
                                     cwd, kw.get("prompt", ""), kw.get("name", ""), node=self.name)
        if self._private_cwd(cwd):
            raise ValueError("Private directories require an isolated client.")
        if preset == "agy" and not model:
            model = self.cfg.get("gemini_model") or ""
        default = Path(self.cfg["workspace"]) / "projects" / "local"
        return await super().rpc_launch(preset, cwd or str(default), model=model, **kw)


def prepare(data: Path):
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    workspace = data / "workspace"
    (workspace / "projects" / "local").mkdir(mode=0o700, parents=True, exist_ok=True)
    for binary in ("tmux", "codex", "agy"):
        if not shutil.which(binary):
            raise RuntimeError(f"Missing executable: {binary}")
    # Separate default tmux socket, shared only by successive instances of this service.
    temp = data / "run"
    temp.mkdir(mode=0o700, exist_ok=True)
    if temp.is_symlink() or temp.stat().st_uid != os.getuid() or temp.stat().st_mode & 0o077:
        raise RuntimeError("Invalid private tmux directory")
    os.environ["TMUX_TMPDIR"] = str(temp)
    os.environ.pop("TMUX", None)
    os.environ.pop("TMUX_PANE", None)
    return workspace


async def serve(data: Path):
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        loop.add_signal_handler(sig, stop.set)
    workspace = prepare(data)
    address = f"{ADDRESS}:{PORT}"
    common = {"token": secret(data), "workspace": str(workspace)}
    mcp_token = secret(data, "mcp-token")
    config = data / "node.toml"
    if not config.exists():
        config.touch(mode=0o600, exist_ok=False)
    settings = tomllib.loads(config.read_text(encoding="utf-8"))
    hub = MacHub({**common, "listen": address, "network": False, "desktop_apps": False,
                  "mcp": local_mcp(mcp_token, settings),
                  "task_collaboration": settings.get("agent_delegation") is True,
                  "_path": str(data / "hub.toml")}, data)
    runner = web.AppRunner(hub.app(), access_log=None, shutdown_timeout=2)
    await runner.setup()
    try:
        await web.TCPSite(runner, ADDRESS, PORT).start()
        await web.TCPSite(runner, "::1", PORT).start()
        presets = {"codex": shlex.quote(shutil.which("codex")),
                   "agy": await asyncio.to_thread(agent_settings.agy_interactive_preset, shutil.which("agy"), data)}
        client = configure_claude(data, settings, mcp_token)
        if client:
            config_file = client["claude_mcp_file"]
            presets["claude"] = shlex.join([str(config_file.with_name("claude")), "--mcp-config", str(config_file)])
        node = await asyncio.to_thread(MacNode, {**settings, **common, **client, "_path": str(config),
                "name": "mac", "hub": "http://" + address, "presets": presets, "mcp_token": mcp_token,
                "auto_presets": False, "auto_update": False, "inbox": str(data / "inbox")})
        node.original_files = hub.original_files
        node.start_permissions = hub.start_permissions
        task = asyncio.create_task(node.run())
        stopped = asyncio.create_task(stop.wait())
        try:
            await asyncio.wait([task, stopped], return_when=asyncio.FIRST_COMPLETED)
            if task.done():
                await task
        finally:
            task.cancel()
            stopped.cancel()
            await asyncio.gather(task, stopped, return_exceptions=True)
    finally:
        await runner.cleanup()


def open_panel(data: Path):
    # A fragment stays in the browser. It contains a short-lived nonce, never the durable credential.
    host = ADDRESS
    try:
        addresses = socket.getaddrinfo(ALIAS, PORT, type=socket.SOCK_STREAM)
        if addresses and {entry[4][0] for entry in addresses} <= LOOPBACK:
            host = ALIAS
    except OSError:
        pass
    for _ in range(25):
        try:
            with socket.create_connection((ADDRESS, PORT), timeout=1):
                break
        except OSError:
            time.sleep(0.4)
    else:
        raise SystemExit("AIHub 未启动，请检查用户登录项。")
    ticket = issue_ticket(data)
    subprocess.run(["/usr/bin/open", f"http://{host}:{PORT}/#local-login={ticket}"], check=True)


if __name__ == "__main__":
    os.umask(0o077)
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    if sys.argv[1:] == ["open"]:
        open_panel(ROOT / "data")
    elif sys.argv[1:] == ["serve"]:
        asyncio.run(serve(ROOT / "data"))
    else:
        raise SystemExit("Use serve or open")
