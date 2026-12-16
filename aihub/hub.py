"""Hub: always-on service on the server that holds the shared workspace.

* serves the web app (PWA) to any device
* relays requests to node daemons over their outbound WebSockets
* stores uploads and handoff notes inside the shared workspace
* exposes the same operations as an MCP server (/mcp) so agents can reach each other
"""
from __future__ import annotations

import asyncio
import hmac
import itertools
import json
import logging
import mimetypes
import os
import re
import secrets
import socket
import time
import uuid
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import quote

from aiohttp import WSMsgType, web

from . import __version__
from . import tasks as T
from .calls import Calls, Refused
from .chat_context import ChatContext
from .chat_uploads import CHUNK_SIZE, STAGING_NAME, ChatUploads, UploadConflict
from .gui import DESKTOP_TUI_NAV_ACTIONS
from .history_store import HistoryStore
from .onboarding import DEFAULT_SPACE, SetupRegistry
from . import network, provision, shares
from .runner import AssignmentConflict, ContinuationPending, PreviewChanged, Runner
from .setup_probe import async_probe_workspace
from .task_chats import TaskChatConflict, TaskChats
from .translation import Translation, TranslationUnavailable, TranslationUpstreamError

log = logging.getLogger("aihub.hub")
WEB = Path(__file__).parent / "web"
COOKIE = "aihub"

TERMINAL_FIELDS = {
    "open": {"cols": int, "rows": int},
    "read": {"terminal_id": str, "cursor": int},
    "key": {"terminal_id": str, "key": str},
    "input": {"terminal_id": str, "data": str},
    "resize": {"terminal_id": str, "cols": int, "rows": int},
    "close": {"terminal_id": str},
}
TERMINAL_STATUS = {"unavailable": 503, "conflict": 409, "invalid": 400, "unknown": 502}
TERMINAL_INPUT_JSON_MAX = 6144  # base64 of a 4 KiB keystroke batch plus the JSON around it
CONFLICTS = (PreviewChanged, ContinuationPending, AssignmentConflict, TaskChatConflict, UploadConflict,
             TranslationUnavailable)


async def _json(req: web.Request) -> dict:
    body = await req.json()
    if not isinstance(body, dict):
        raise ValueError("Send a JSON object.")
    return body


def _text(body: dict, field: str, default: str | None = None) -> str:
    """A single-line string field; required unless a default is given."""
    value = body.get(field, default)
    if not isinstance(value, str) or (default is None and not value.strip()) or any(c in value for c in "\0\r\n"):
        raise ValueError(f"Provide {field.replace('_', ' ')}.")
    return value.strip()


class NodeConn:
    def __init__(self, ws: web.WebSocketResponse, hello: dict):
        self.ws, self.info = ws, hello
        self.pending: dict[int, asyncio.Future] = {}
        self.ids = itertools.count(1)
        self.connected_at = time.time()

    async def call(self, method: str, timeout: float = 30, **params):
        mid = next(self.ids)
        fut = asyncio.get_running_loop().create_future()
        self.pending[mid] = fut
        await self.ws.send_str(json.dumps({"id": mid, "method": method, "params": params}))
        try:
            msg = await asyncio.wait_for(fut, timeout)
        finally:
            self.pending.pop(mid, None)
        if "error" in msg and str(msg["error"]).startswith("ValueError: unknown method"):
            raise web.HTTPConflict(text=json.dumps({"error": (
                f"{self.info.get('name')} runs an older AIHub node. Press Update node on its card in Setup.")}),
                content_type="application/json")
        if "error" in msg:
            error = {"error": msg["error"]}
            if method == "send" and msg.get("delivery") in ("not_attempted", "unknown"):
                error["delivery"] = msg["delivery"]
            raise web.HTTPBadGateway(text=json.dumps(error), content_type="application/json")
        return msg["result"]


class Hub:
    def __init__(self, cfg: dict):
        self.token = cfg["token"]
        self.root = Path(os.path.expanduser(cfg["workspace"])).resolve()
        self.nodes: dict[str, NodeConn] = {}
        # Desktop apps through GUI2TUI (ChatGPT/Claude/Codex apps). Off by default: terminal agents cover the
        # daily work, and the desktop path is still Windows/macOS-specific and largely untested.
        self.desktop_apps = cfg.get("desktop_apps", False) is True
        self._setup_checks: set[tuple[str, str]] = set()
        self.tasks = T.Store(self.root)
        # Live pages: a revision number that every change bumps; pages wait on /api/changes and redraw.
        self.revision = 0
        self._revision_waiters: set[asyncio.Future] = set()
        self.tasks.on_change = self.changed
        self.chat_uploads = ChatUploads(self.root)
        # Chat copies stay out of the shared workspace (agents of one project must not read another's chats):
        # <hub.toml>.history/ next to the config, like the node tokens and spaces.
        history_dir = (Path(cfg["_path"]).expanduser().resolve().with_suffix(".history") if cfg.get("_path") else None)
        self.history_store = HistoryStore(self.root, history_dir)
        self.setup = SetupRegistry(self.root, self.tasks, socket.gethostname())
        self.calls = Calls(self, cfg)
        self.runner = Runner(self, cfg)
        self.task_chats = TaskChats(self)
        self.chat_context = ChatContext(self.task_chats)
        translation_path = None
        if cfg.get("_path"):
            candidate = Path(cfg["_path"]).expanduser().resolve().with_suffix(".translation.json")
            if not candidate.resolve().is_relative_to(self.root):
                translation_path = candidate
        self.translation = Translation(translation_path)
        # Per-machine node tokens live next to hub.toml (never in the shared workspace).
        tokens_path = Path(cfg["_path"]).expanduser().resolve().with_suffix(".nodes.json") if cfg.get("_path") else None
        self.node_tokens = provision.NodeTokens(tokens_path)
        self.pairings: dict[str, provision.Pairing] = {}
        self.shares = shares.Shares(tokens_path.with_name(tokens_path.name.replace(".nodes.json", ".spaces.json"))
                                    if tokens_path else None)
        self.share_status: dict[str, dict] = {}   # "<space>/<node>" -> {"state", "detail", "path", ...} (live)
        self.update_tried: dict[str, str] = {}   # node -> hub code version it was asked to update to (once each)
        self.update_errors: dict[str, str] = {}
        self.bootstrap = provision.Bootstrap(Path(cfg["bootstrap_cache"]) if cfg.get("bootstrap_cache") else None)
        self.listen = cfg.get("listen", "127.0.0.1:8765")
        # Page that brings a machine onto the private network first (e.g. a graphWAN/WireGuard onboarding site);
        # "Connect a machine" links to it for machines the subnet scan cannot see yet.
        # Network service: this hub also runs the private network's services (join site, graphWAN controller).
        # Off for a plain AIHub install: no join links, no Network page. Older configs: on when either is set.
        self.network_service = cfg.get("network", bool(cfg.get("join_url") or cfg.get("network_api"))) is True
        self.join_url = str(cfg.get("join_url", "")).strip() if self.network_service else ""
        # Network page: the onboarding service of the private network (the join site's backend on this machine).
        self.network = network.Network(str(cfg.get("network_api", "")).strip() if self.network_service else "", self.join_url)
        if converted := self.setup.migrate_tasks():
            log.info("converted %d setup task(s) to checking-only tasks", converted)
        moved = self.tasks.migrate_flat()
        if moved:
            log.info("moved %d task(s) into their project folders", moved)
        for d in ("projects", "inbox", "handoffs", "memory", "artifacts", "tasks"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        # The marker that tells a machine "this folder is the hub workspace" (setup_probe.find_workspace).
        marker = self.root / ".aihub-workspace"
        try:
            self.workspace_id = json.loads(marker.read_text(encoding="utf-8"))["id"]
        except (OSError, ValueError, KeyError, TypeError):
            self.workspace_id = secrets.token_hex(12)
            marker.write_text(json.dumps({"id": self.workspace_id, "note": "AIHub workspace marker; keep this file."}),
                              encoding="utf-8")
        agents_md = self.root / "AGENTS.md"
        if not agents_md.exists():
            agents_md.write_text(WORKSPACE_AGENTS_MD, encoding="utf-8")

    # ---- auth ------------------------------------------------------------
    def authed(self, req: web.Request) -> bool:
        cand = req.cookies.get(COOKIE) or ""
        h = req.headers.get("Authorization", "")
        if h.startswith("Bearer "):
            cand = h[7:]
        return bool(cand) and hmac.compare_digest(cand, self.token)


    @web.middleware
    async def auth_mw(self, req: web.Request, handler):
        open_paths = ("/", "/app.js", "/task.js", "/connect.js", "/spaces.js", "/overview.js", "/network.js", "/task-timeline.js", "/style.css", "/manifest.webmanifest", "/sw.js", "/icon.svg",
                      "/api/login")
        if req.path in open_paths or req.path.endswith(".woff2") or req.path.startswith("/install/") or self.authed(req):
            return await handler(req)
        h = req.headers.get("Authorization", "")
        node_name = self.node_tokens.name_for(h[7:]) if h.startswith("Bearer ") else None
        if node_name and (req.path in ("/ws/node", "/mcp") or (req.method == "GET" and (
                req.path.startswith("/fs/inbox/") or req.path == "/node/package" or req.path.startswith("/node/rclone/")))):
            req["node_token_name"] = node_name
            return await handler(req)
        if req.path == "/mcp" and h.startswith("Bearer ") and h[7:] in self.calls.policies:
            return await handler(req)  # extra MCP-only tokens
        raise web.HTTPUnauthorized(text='{"error":"unauthorized"}', content_type="application/json")

    @web.middleware
    async def errors_mw(self, req: web.Request, handler):
        """Turn the exceptions handlers raise into JSON errors, so handlers need no try/except of their own.

        ValueError means bad input (400); the conflict types mean "valid, but not now" (409). Errors on the send
        endpoints happen before anything reaches the agent, which the web app needs to know to offer a retry.
        """
        try:
            response = await handler(req)
            if (req.method in ("POST", "PUT", "PATCH", "DELETE") and response.status < 400
                    and req.path.startswith(("/api/", "/mcp", "/fs/")) and "upload" not in req.path):
                self.changed()  # something changed: open pages redraw (see r_changes)
            return response
        except web.HTTPException:
            raise
        except FileNotFoundError as error:
            status, message = 404, f"Not found: {error}" if str(error) else "Not found."
        except CONFLICTS as error:
            status, message = 409, str(error)
        except (TranslationUpstreamError, network.NetworkUnavailable) as error:
            status, message = 502, str(error)
        except KeyError as error:
            status, message = 400, f"Missing field {error}."
        except ValueError as error:  # includes JSON decode errors
            status, message = 400, str(error) or "Invalid request."
        except asyncio.TimeoutError:
            status, message = 504, "The node did not answer in time."
        body = {"error": message}
        if status < 500 and req.method == "POST" and req.path.endswith(("/send", "/chat-message")):
            body["delivery"] = "not_attempted"
        return web.json_response(body, status=status, headers={"Cache-Control": "no-store"})

    def changed(self) -> None:
        """Wake every page waiting on /api/changes. Called after each successful change request and by background
        events (nodes connecting, mounts finishing, tasks saved by runs)."""
        self.revision += 1
        for waiter in self._revision_waiters:
            if not waiter.done():
                waiter.set_result(self.revision)
        self._revision_waiters.clear()

    async def r_changes(self, req):
        """GET ?since=N: returns {rev} as soon as the revision is past N (or after 25 s), so pages redraw at once."""
        try:
            since = int(req.query.get("since", "-1"))
        except ValueError:
            since = -1
        if self.revision <= since:
            waiter = asyncio.get_running_loop().create_future()
            self._revision_waiters.add(waiter)
            try:
                await asyncio.wait_for(asyncio.shield(waiter), 25)
            except asyncio.TimeoutError:
                pass
            finally:
                self._revision_waiters.discard(waiter)
        return web.json_response({"rev": self.revision}, headers={"Cache-Control": "no-store"})

    async def login(self, req):
        body = await req.json()
        if not hmac.compare_digest(str(body.get("token", "")), self.token):
            raise web.HTTPUnauthorized(text='{"error":"bad token"}', content_type="application/json")
        resp = web.json_response({"ok": True})
        resp.set_cookie(COOKIE, self.token, httponly=True, samesite="Strict", max_age=3600 * 24 * 365)
        return resp

    # ---- node link ---------------------------------------------------------
    async def node_ws(self, req):
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=64 * 1024 * 1024)
        await ws.prepare(req)
        first = await ws.receive()
        hello = json.loads(first.data)
        if not self.desktop_apps:
            hello = {**hello, "gui": []}  # ignore the node's [[gui]] apps entirely
        name = hello["name"]
        if req.get("node_token_name") not in (None, name):
            await ws.close(message=b"this token belongs to another node")
            return ws
        old = self.nodes.get(name)
        if old:
            await old.ws.close()
        conn = self.nodes[name] = NodeConn(ws, hello)
        conn.remote = req.remote or ""
        log.info("node %s connected (%s)", name, hello.get("os"))
        self.changed()
        try:
            self.setup.observe_node(hello)
            self.refresh_setup_tasks()
            asyncio.create_task(self._check_new_setup_connection(name))
            asyncio.create_task(self._auto_update(name, conn))
            asyncio.create_task(self._shares_connected(name, conn))
        except (OSError, ValueError):
            log.exception("could not update setup inventory for node %s", name)
        archive = (asyncio.create_task(self._sync_history(name, conn))
                   if hello.get("history_archive") is True else None)
        try:
            async for m in ws:
                if m.type == WSMsgType.TEXT:
                    msg = json.loads(m.data)
                    fut = conn.pending.get(msg.get("id"))
                    if fut and not fut.done():
                        fut.set_result(msg)
        finally:
            if archive is not None:
                archive.cancel()
            if self.nodes.get(name) is conn:
                del self.nodes[name]
                self.refresh_setup_tasks()
                for space in self.shares.owned_by(name):
                    for node in self.shares.mounters(space["id"]):
                        self.share_status[f"{space['id']}/{node}"] = {"state": "waiting", "detail": f"{name} is offline"}
            for fut in conn.pending.values():
                if not fut.done():
                    fut.set_result({"error": "node disconnected"})
            if archive is not None:
                await asyncio.gather(archive, return_exceptions=True)
            log.info("node %s disconnected", name)
            self.changed()
        return ws

    def check_session(self, session: str) -> None:
        if not self.desktop_apps and isinstance(session, str) and session.startswith("gui:"):
            raise web.HTTPNotFound(text='{"error":"Desktop apps are disabled on this hub (desktop_apps in hub.toml)."}',
                                   content_type="application/json")

    def node(self, name: str) -> NodeConn:
        n = self.nodes.get(name)
        if not n:
            raise web.HTTPNotFound(text=json.dumps({"error": f"node {name} is offline"}), content_type="application/json")
        return n

    # ---- core operations (shared by REST and MCP) --------------------------
    async def list_sessions(self, node: str | None = None) -> list[dict]:
        names = [node] if node else list(self.nodes)

        async def one(n):
            try:
                ss = await self.node(n).call("list_sessions", timeout=10)
                return [dict(s, node=n) for s in ss if self.desktop_apps or s.get("kind") != "gui"]
            except Exception as e:
                return [{"node": n, "error": str(e)}]

        res = await asyncio.gather(*(one(n) for n in names))
        return [s for group in res for s in group]

    async def read(self, node: str, session: str, **kw) -> dict:
        self.check_session(session)
        return await self.node(node).call("read", session=session, **kw)

    async def send(self, node: str, session: str, text: str, files: list[dict] | None = None, submit=True, *,
                   conversation_id: str | None = None):
        self.check_session(session)
        if self.task_chats.reserves(node, session):
            raise web.HTTPConflict(text=json.dumps({"error": "Check the pending quick message in Task Detail first.",
                                                    "delivery": "not_attempted"}), content_type="application/json")
        binding = {"conversation_id": conversation_id} if conversation_id is not None else {}
        return await self.node(node).call("send", timeout=180, session=session, text=text, files=files or [],
                                          submit=submit, **binding)

    async def launch(self, node: str, preset: str, cwd: str = "", prompt: str = "", name: str = "", *,
                     model: str = "", effort: str = ""):
        options = {k: v for k, v in (("model", model), ("effort", effort)) if v}
        res = await self.node(node).call("launch", timeout=60, preset=preset, cwd=cwd, prompt=prompt, name=name,
                                         **options)
        return dict(res, node=node)

    def store_upload(self, filename: str, data: bytes) -> dict:
        safe = re.sub(r"[^\w.\-]+", "_", filename)[-120:] or "file"
        rel = PurePosixPath("inbox", time.strftime("%Y-%m-%d"), f"{uuid.uuid4().hex[:8]}-{safe}")
        dest = self.root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return {"name": filename, "rel": str(rel), "url": "/fs/" + str(rel), "size": len(data)}

    def workspace_attachment(self, rel: str) -> dict:
        relative = PurePosixPath(rel)
        if (not relative.parts or relative.is_absolute() or ".." in relative.parts
                or "\\" in rel or "\x00" in rel or PureWindowsPath(rel).drive):
            raise ValueError("Choose a file from the shared workspace.")
        try:
            path = self.safe_path(rel)
        except (web.HTTPForbidden, RuntimeError):
            raise ValueError("Choose a file from the shared workspace.") from None
        if not path.is_file():
            raise ValueError("The shared file is missing from the Hub workspace.")
        canonical = path.relative_to(self.root).as_posix()
        return {"name": relative.name, "rel": canonical, "url": "/fs/" + quote(canonical, safe="/")}

    @staticmethod
    def _check_desktop_images(uploads) -> None:
        for name, data in uploads:
            suffix = PureWindowsPath(name).suffix.lower()
            if suffix == ".png" and data.startswith(b"\x89PNG\r\n\x1a\n"):
                continue
            if suffix in (".jpg", ".jpeg") and data.startswith(b"\xff\xd8\xff"):
                continue
            if suffix == ".gif" and data.startswith((b"GIF87a", b"GIF89a")):
                continue
            if suffix == ".webp" and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
                continue
            raise ValueError("Desktop chats accept PNG, JPEG, WebP, and GIF images.")


    def _uploaded_chat_files(self, ids, *, desktop: bool) -> list[dict]:
        """Finished resumable uploads (chat_uploads.py) to attach to a message."""
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
            raise ValueError("Choose completed, distinct uploads for this message.")
        try:
            files = [self.chat_uploads.reference(i) for i in ids]
        except FileNotFoundError:
            raise ValueError("An attached upload is missing. Select the file again.") from None
        if desktop:
            headers = []
            for item in files:
                with self.safe_path(item["rel"]).open("rb") as stream:
                    headers.append((item["name"], stream.read(12)))
            self._check_desktop_images(headers)
        return files

    def to_rel(self, node: str, path: str) -> str | None:
        """Path on `node` -> workspace-relative path, if it lies inside the node's workspace mount."""
        info = self.nodes[node].info if node in self.nodes else {}
        mount = info.get("workspace") or ""
        if node == "hub":
            mount = str(self.root)
        if not mount or not path:
            return None
        P = PureWindowsPath if info.get("os") == "windows" else PurePosixPath
        try:
            return P(path).relative_to(P(mount)).as_posix()
        except ValueError:
            return None

    def from_rel(self, node: str, rel: str) -> str | None:
        info = self.nodes[node].info if node in self.nodes else {}
        mount = info.get("workspace") or ""
        if not mount:
            return None
        P = PureWindowsPath if info.get("os") == "windows" else PurePosixPath
        return str(P(mount).joinpath(*PurePosixPath(rel).parts))

    async def handoff(self, src_node: str, src_session: str, dst_node: str, dst_session: str = "",
                      preset: str = "", note: str = "", task: str = "") -> dict:
        """Write the source conversation into the workspace and continue it in another agent."""
        if task:
            self._check_task_changes(task, {"assignee_session"})
        src = await self.read(src_node, src_session, limit=5000)
        sess = src.get("session") or {}
        msgs = src.get("messages") or []
        stamp = time.strftime("%Y%m%d-%H%M%S")
        rel = f"handoffs/{stamp}-{src_node}-{re.sub(r'[^A-Za-z0-9]+', '-', sess.get('agent') or 'agent')}.md"
        cwd = sess.get("cwd") or ""
        cwd_rel = self.to_rel(src_node, cwd)
        lines = [f"# Handoff {stamp}", "",
                 f"- From: **{sess.get('agent')}** on **{src_node}** (`{sess.get('name')}`)",
                 f"- Working directory on {src_node}: `{cwd}`" + (f" (workspace: `{cwd_rel}`)" if cwd_rel else ""),
                 f"- Source transcript: `{src.get('transcript') or 'n/a'}`"]
        if src.get("title"):
            lines.append(f"- Title: {src['title']}")
        if task:
            lines.append(f"- Task: `tasks/{task}.md`")
        if note:
            lines += ["", "## Note from the user", "", note]
        lines += ["", "## Conversation so far", ""]
        if msgs:
            for m in msgs:
                if m["role"] == "tool":
                    lines.append(f"> tool: {m['text']}")
                else:
                    lines += [f"### {m['role']}", "", m["text"], ""]
        else:
            lines += ["(no structured transcript available; last screen follows)", "", "```",
                      src.get("screen", "")[-15000:], "```"]
        body = "\n".join(lines) + "\n"
        (self.root / rel).write_text(body, encoding="utf-8")

        dst_info = self.node(dst_node).info
        dst_path = self.from_rel(dst_node, rel)
        dst_cwd = cwd if dst_node == src_node else (self.from_rel(dst_node, cwd_rel) if cwd_rel else "")
        is_gui = dst_session.startswith("gui:")
        intro = (f"You are taking over a task that {sess.get('agent')} was working on (on machine {src_node}). "
                 + (f"{note}\n\n" if note else ""))
        if dst_path and not is_gui:
            prompt = intro + (f"Read the handoff notes at {dst_path} first, then continue the work. "
                              + (f"The project directory is {dst_cwd}." if dst_cwd else
                                 f"The original working directory `{cwd}` is on {src_node}, not on this machine."))
        else:  # agent without access to the workspace: inline the (tail of the) notes
            prompt = intro + "Handoff notes:\n\n" + body[-30000:]
        if task:
            prompt += f"\nThis work belongs to task {task} (file tasks/{task}.md in the shared workspace)."
        if dst_session:
            await self.send(dst_node, dst_session, prompt)
            dst_agent = next((x.get("agent") for x in await self.list_sessions(dst_node) if x.get("id") == dst_session),
                             dst_session)
            target = {"node": dst_node, "session": dst_session, "id": dst_session}
        else:
            launch_cwd = dst_cwd or dst_info.get("workspace") or ""
            target = await self.launch(dst_node, preset, launch_cwd, prompt)
            dst_agent = target.get("agent") or preset
        lines.insert(3, f"- To: **{dst_agent}** on **{dst_node}**")
        (self.root / rel).write_text("\n".join(lines) + "\n", encoding="utf-8")
        if task:
            try:
                self.tasks.log(task, f"Handoff {sess.get('agent')}@{src_node} → {dst_agent}@{dst_node} ({rel})", "handoff")
                self.tasks.update(task, {"assignee": dst_agent, "assignee_node": dst_node,
                                         "assignee_session": target.get("id") or dst_session})
            except (OSError, ValueError):
                pass
        return {"ok": True, "handoff": rel, "target": target}

    # ---- tasks ----------------------------------------------------------------
    async def assign(self, tid: str, node: str, session: str = "", preset: str = "", note: str = "", *,
                     preview_revision: str | None = None, message: str | None = None) -> dict:
        """Run a task on an agent; completion is decided by verification (see runner.py)."""
        task = await self.runner.start(tid, node, session, preset, note,
                                       preview_revision=preview_revision, message=message)
        return {"ok": True, "task": self._with_phase(task), "target": {"node": node, "id": session or None}}

    async def reassign(self, tid: str, node: str, session: str, expected_node: str, expected_session: str) -> dict:
        task = self.runner.require_assignment_change(tid, (expected_node, expected_session))
        expected = self.runner.assignment(task)
        conn = self.nodes.get(node)
        if conn is None or conn.ws.closed:
            raise AssignmentConflict("The selected machine is offline. Refresh the available sessions.")
        sessions = await self.list_sessions(node)
        if self.nodes.get(node) is not conn or conn.ws.closed:
            raise AssignmentConflict("The selected machine reconnected. Refresh the available sessions.")
        matches = [item for item in sessions if item.get("node") == node and item.get("id") == session]
        if len(matches) != 1:
            raise AssignmentConflict("The selected session is no longer available. Choose an existing agent session.")
        target = matches[0]
        kind, agent = target.get("kind"), target.get("agent")
        if (kind not in ("tmux", "gui") or not session.startswith(kind + ":")
                or target.get("is_agent") is not True or not isinstance(agent, str) or not agent.strip()
                or any(char in agent for char in "\0\r\n")):
            raise AssignmentConflict("The selected session is not an available agent session.")
        return self.runner.reassign(tid, node, session, agent.strip(), expected)

    def _conversation_connection(self, node: str, conversation: str) -> tuple[NodeConn, str]:
        agent, _, native = conversation.partition(":")
        if agent not in ("claude", "codex") or not re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", native,
        ):
            raise ValueError("Choose an identified Claude Code or Codex chat.")
        conn = self.nodes.get(node)
        if conn is None or conn.ws.closed or conn.info.get("tmux") is not True:
            raise AssignmentConflict("The selected tmux machine is unavailable. Refresh the available chats.")
        return conn, agent

    async def resolve_conversation(self, node: str, conversation: str, *, resume: bool = False) -> dict:
        conn, agent = self._conversation_connection(node, conversation)
        try:
            target = await conn.call("resolve_conversation", conversation=conversation,
                                     resume=resume, timeout=60 if resume else 25)
        except (TimeoutError, ConnectionError) as error:
            raise AssignmentConflict("Could not confirm the chat on the selected machine. Refresh its availability.") from error
        if self.nodes.get(node) is not conn or conn.ws.closed:
            raise AssignmentConflict("The selected machine reconnected. Refresh the available chats.")
        if (not isinstance(target, dict) or target.get("conversation") != conversation or target.get("agent") != agent
                or not isinstance(target.get("title"), str) or not isinstance(target.get("session"), str)
                or (target["session"] and not re.fullmatch(r"tmux:%[0-9]+", target["session"]))
                or any(type(target.get(field)) is not bool for field in ("running", "ready", "resumable"))
                or target.get("state") not in ("idle", "busy", "attention", "starting", "stopped", "absent")
                or target["running"] != bool(target["session"])
                or (target["ready"] and (not target["running"] or target["state"] != "idle"))):
            raise AssignmentConflict("The machine did not confirm the selected chat.")
        return target

    async def reassign_conversation(self, tid: str, node: str, conversation: str, expected_node: str,
                                    expected_session: str, expected_conversation: str, resume: bool) -> dict:
        expected = (expected_node, expected_session, expected_conversation)
        self.runner.require_assignment_change(tid, expected)
        if resume:
            self._conversation_connection(node, conversation)
            return self.runner.start_conversation_load(tid, node, conversation, expected)
        target = await self.resolve_conversation(node, conversation)
        title = " ".join(target["title"].splitlines()).strip()
        return self.runner.reassign(tid, node, target["session"], target["agent"], expected,
                                    conversation=conversation, title=title)

    async def _check_task_chat(self, tid: str, node: str, session: str, *, sending: bool = False) -> None:
        """Confirm that a task's named CLI chat is still loaded in its assigned pane."""
        def assignment():
            try:
                return self.runner.assignment(self.tasks.get(tid))
            except (FileNotFoundError, ValueError):
                raise AssignmentConflict("This task is no longer available.") from None

        expected = assignment()
        _, _, conversation = expected
        changed = "The task's assigned chat changed. Open it again from Task Detail."
        if expected[:2] != (node, session) or not session.startswith("tmux:") or not conversation:
            raise AssignmentConflict(changed)
        target = await self.resolve_conversation(node, conversation)
        if assignment() != expected or target["session"] != session:
            raise AssignmentConflict(changed)
        if sending and (not target["ready"] or self.runner.conversation_reserved(node, session, conversation)):
            raise AssignmentConflict("The assigned chat is busy or waiting for input.")

    def handoff_list(self, limit: int = 100) -> list[dict]:
        out = []
        for p in sorted((self.root / "handoffs").glob("*.md"), reverse=True)[:limit]:
            head = p.read_text(encoding="utf-8", errors="replace")[:3000]
            frm = re.search(r"^- From: \*\*(.+?)\*\* on \*\*(.+?)\*\*", head, re.M)
            to = re.search(r"^- To: \*\*(.+?)\*\* on \*\*(.+?)\*\*", head, re.M)
            title = re.search(r"^- Title: (.+)$", head, re.M)
            note = re.search(r"## Note from the user\s+(.+?)(?:\n\n|$)", head, re.S)
            task = re.search(r"^- Task: `tasks/(.+?)\.md`", head, re.M)
            out.append({"rel": f"handoffs/{p.name}", "mtime": p.stat().st_mtime,
                        "from": frm.group(1) if frm else "", "from_node": frm.group(2) if frm else "",
                        "to": to.group(1) if to else "", "to_node": to.group(2) if to else "",
                        "title": title.group(1).strip() if title else "",
                        "note": note.group(1).strip()[:200] if note else "", "task": task.group(1) if task else ""})
        return out

    def folder_stats(self) -> list[dict]:
        out = []
        for d in ("projects", "tasks", "memory", "artifacts", "handoffs", "inbox"):
            p = self.root / d
            n = len(self.tasks.files()) if d == "tasks" else sum(1 for _ in p.rglob("*") if _.is_file()) if p.is_dir() else 0
            out.append({"name": d, "items": n})
        return out

    # ---- REST handlers ------------------------------------------------------
    # The web app may be served through a CDN (e.g. Cloudflare in front of an authenticating proxy): "private"
    # keeps shared caches from storing it (and serving it past the login); "no-cache" makes browsers revalidate, so
    # edits to web/ show up at once.
    STATIC_HEADERS = {"Cache-Control": "private, no-cache"}

    async def r_index(self, req):
        return web.FileResponse(WEB / "index.html", headers=self.STATIC_HEADERS)

    async def r_static(self, req):
        p = WEB / req.match_info["file"]
        if not p.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers=self.STATIC_HEADERS)

    async def r_translation_settings(self, req):
        return web.json_response(self.translation.settings(), headers={"Cache-Control": "no-store"})


    async def r_update_translation_settings(self, req):
        return web.json_response(self.translation.update(await _json(req)), headers={"Cache-Control": "no-store"})


    async def r_test_translation_settings(self, req):
        return web.json_response(await self.translation.test(await _json(req)), headers={"Cache-Control": "no-store"})


    async def r_translate(self, req):
        body = await _json(req)
        return web.json_response(await self.translation.translate(body["text"], body["target"]), headers={"Cache-Control": "no-store"})

    async def r_nodes(self, req):
        return web.json_response([dict(n.info, connected_at=n.connected_at) for n in self.nodes.values()])

    def _setup_snapshot(self):
        data = self.setup.snapshot()
        for node in data["nodes"]:
            live = self.nodes.get(node["name"])
            node["online"] = live is not None
            node["probe_supported"] = bool(live and live.info.get("setup_probe") is True)
        current = provision.code_version()
        for node in data["nodes"]:
            live = self.nodes.get(node["name"])
            node["outdated"] = bool(live and live.info.get("version") != current)
            node["local"] = bool(live and self._is_hub_machine(live))
            node["update_error"] = self.update_errors.get(node["name"], "") if node["outdated"] else ""
        return data

    def _is_hub_machine(self, conn) -> bool:
        """The node running next to the hub (systemd service from the hub's own checkout)."""
        return getattr(conn, "remote", "") in ("127.0.0.1", "::1", self.listen.rpartition(":")[0])

    @staticmethod
    def _setup_can_probe(conn, space_id):
        return (conn.info.get("setup_probe") is True
                and isinstance(conn.info.get("spaces"), list) and space_id in conn.info["spaces"])

    @staticmethod
    def _setup_machine_matches(node, conn):
        return (node.get("reported_machine_id") == node["machine_id"]
                and (conn.info.get("host_id") or node["name"]) == node["machine_id"])

    def workspace_check_passed(self, node: str) -> bool:
        """The last setup check proved this node reads and writes the hub workspace."""
        for record in self.setup.snapshot()["checks"]:
            if record["node"] == node and record["space_id"] == DEFAULT_SPACE:
                return any(c["name"] == "Workspace access" and c["status"] == "pass" for c in record["checks"])
        return False

    def refresh_setup_tasks(self) -> None:
        """Setup tasks are only checks: tick their `hub:` items and set their status from the results."""
        for task in self.tasks.all():
            if not task.get("setup_key") or not task["acceptance"]:
                continue
            checks = [dict(a, **dict(zip(("state", "evidence"), self.runner.hub_check(a["text"]) or (a["state"], ""))))
                      for a in task["acceptance"]]
            passed = sum(c["state"] == "pass" for c in checks)
            status = "done" if passed == len(checks) else "in_progress" if passed else "todo"
            if checks != task["acceptance"] or status != task["status"]:
                try:
                    self.tasks.update(task["id"], {"acceptance": checks, "status": status,
                                                   "verified": f"{T.now()} · {passed}/{len(checks)} checks pass"})
                except (OSError, ValueError):
                    log.exception("could not update setup task %s", task["id"])

    async def _check_new_setup_connection(self, node_name):
        try:
            await self._check_setup(node_name, DEFAULT_SPACE)
        except web.HTTPConflict:
            pass
        except (OSError, ValueError):
            log.exception("could not run setup check for %s", node_name)

    async def _probe_setup_space(self, node, conn, space, connection):
        space_id = space["id"]
        if not self._setup_can_probe(conn, space_id):
            raise ValueError("Configure this mount in node.toml and restart the node with setup support.")

        owner_name = "the Hub"
        expected_path = ""
        if space_id == DEFAULT_SPACE:
            async def owner(action, value=None):
                return await async_probe_workspace(self.root, probe, action, value)
        else:
            snapshot = self.setup.snapshot()
            platforms = {machine["id"]: machine["platform"] for machine in snapshot["machines"]}
            owner_id = space["owner_machine_id"]
            candidates = [candidate for candidate in snapshot["nodes"] if candidate["machine_id"] == owner_id]
            candidates.sort(key=lambda candidate: (candidate["platform"] != platforms.get(owner_id),
                                                   candidate["name"]))
            owner_node = next((
                candidate for candidate in candidates
                if (live := self.nodes.get(candidate["name"])) is not None
                and self._setup_machine_matches(candidate, live) and self._setup_can_probe(live, space_id)
            ), None)
            if owner_node is None:
                raise ValueError("Bring an owner node online with this share configured in [spaces].")
            owner_name = owner_node["name"]
            owner_conn = self.nodes[owner_name]
            if node["platform"] == platforms.get(node["machine_id"]):
                expected_path = connection["local_path"]

            async def owner(action, value=None):
                return await owner_conn.call("setup_probe", timeout=12, space=space_id, probe=probe,
                                             action=action, value=value)

        probe, challenge = uuid.uuid4().hex, secrets.token_hex(16)
        try:
            await owner("create", challenge)
            reply = await conn.call("setup_probe", timeout=12, space=space_id, probe=probe, action="respond")
            mount = reply.get("mount") if isinstance(reply, dict) else None
            if expected_path:
                path_type = PureWindowsPath if node["platform"] == "windows" else PurePosixPath
                if not isinstance(mount, str) or path_type(mount) != path_type(expected_path):
                    raise ValueError("The node's local mount differs from the path selected for this share.")
            result = await owner("check")
            response = result.get("value") if isinstance(result, dict) else None
            if not isinstance(response, str) or not hmac.compare_digest(response, challenge):
                raise ValueError("The owner could not confirm the reply from this mount.")
            if self.nodes.get(node["name"]) is not conn:
                raise ValueError("The node reconnected during the check. Run the check again.")
            return f"{node['name']} read and wrote the same share as {owner_name}."
        finally:
            try:
                await owner("remove")
            except (OSError, ValueError, web.HTTPBadGateway):
                log.warning("could not clean up workspace probe %s for %s", probe, space_id)

    async def _check_setup(self, node_name, space_id):
        key = (node_name, space_id)
        if key in self._setup_checks:
            raise web.HTTPConflict(text='{"error":"This node and share are already being checked."}',
                                   content_type="application/json")
        self._setup_checks.add(key)
        try:
            return await self._check_setup_configuration(node_name, space_id)
        finally:
            self._setup_checks.remove(key)

    async def _check_setup_configuration(self, node_name, space_id):
        node = self.setup.get_node(node_name)
        space = self.setup.get_space(space_id)
        connection = self.setup.get_connection(node["machine_id"], space_id)
        checks = []

        def check(name, status, detail):
            checks.append({"name": name, "status": status, "detail": detail})

        conn = self.nodes.get(node_name)
        check("Node connection", "pass" if conn else "pending",
              "Connected to this Hub." if conn else "Start the node and wait for it to connect.")
        if conn:
            matches = self._setup_machine_matches(node, conn)
            check("Machine group", "pass" if matches else "fail",
                  "The node is in the selected machine group." if matches
                  else f"Set host_id = {json.dumps(node['machine_id'])} in node.toml and restart.")
            if node.get("configured"):
                reported_platform = node.get("reported_platform")
                platform_matches = reported_platform == node["platform"]
                check("Runtime", "pass" if platform_matches else "fail",
                      f"Connected as {reported_platform}." if platform_matches
                      else f"Expected {node['platform']}; this node reports {reported_platform or 'an unknown runtime'}.")
                matches = matches and platform_matches
            expected_path = node.get("workspace")
            if matches and space_id == DEFAULT_SPACE and expected_path:
                path_type = PureWindowsPath if node["platform"] == "windows" else PurePosixPath
                matches = path_type(conn.info.get("workspace") or "") == path_type(expected_path)
                if not matches:
                    check("Workspace access", "fail",
                          "The node's workspace path differs from its setup configuration. Update node.toml and restart.")
            if matches:
                try:
                    detail = await self._probe_setup_space(node, conn, space, connection)
                except ValueError as error:
                    check("Workspace access", "fail", str(error))
                except (OSError, web.HTTPBadGateway):
                    check("Workspace access", "fail",
                          "The read/write check did not complete. Check the mount, write access, and connection.")
                else:
                    check("Workspace access", "pass", detail)
        if not any(result["name"] == "Workspace access" for result in checks):
            check("Workspace access", "pending", "Connect the node under its selected machine first.")

        if space_id == DEFAULT_SPACE and conn and self._setup_machine_matches(node, conn):
            try:
                sessions = await conn.call("list_sessions", timeout=10)
            except (OSError, web.HTTPBadGateway):
                check("Agent sessions", "pending", "Session discovery is unavailable. Try again when the node is online.")
            else:
                count = sum(bool(s.get("is_agent") and (s.get("native_chat") or s.get("transcript")))
                            for s in sessions)
                check("Agent sessions", "pass" if count else "pending",
                      f"{count} linked chat(s) found. Use Task Chat to confirm a message and reply." if count
                      else "Start a tmux agent or link a desktop chat, then check again.")

        if (self.nodes.get(node_name) is not conn or self.setup.get_node(node_name) != node
                or self.setup.get_space(space_id) != space
                or self.setup.get_connection(node["machine_id"], space_id) != connection):
            raise web.HTTPConflict(text='{"error":"The node or share changed during the check. Try again."}',
                                   content_type="application/json")
        record = self.setup.record_check(
            node_name, space_id, {"checks": checks, "passed": all(c["status"] == "pass" for c in checks)})
        self.refresh_setup_tasks()
        return record

    async def r_sessions(self, req):
        return web.json_response(await self.list_sessions(req.query.get("node")))


    async def _check_task_query(self, req) -> None:
        """Pages opened from a task pass ?task_id=: refuse if that task's chat moved elsewhere meanwhile."""
        if "task_id" in req.query:
            await self._check_task_chat(req.query["task_id"], req.match_info["node"], req.match_info["session"],
                                        sending=req.path.endswith("/send"))


    @staticmethod
    def _task_chat_participant(req) -> str | None:
        """?participant=<id>&task_id=<tid>: the request acts on a task's linked chat (checked by TaskChats.scope)."""
        participant = req.query.get("participant")
        if participant is not None and (not re.fullmatch(r"[0-9a-f]{32}", participant) or not req.query.get("task_id")):
            raise ValueError("Provide one task and one linked participant.")
        return participant


    async def r_read(self, req):
        q, node, session = req.query, req.match_info["node"], req.match_info["session"]
        participant = self._task_chat_participant(req)
        if participant is None:
            await self._check_task_query(req)
        kw = {"limit": min(int(q.get("limit", 150)), 1000), "screen": q.get("screen", "1") != "0",
              "screen_hash": q.get("screen_hash", "")}
        kw.update({k: int(q[k]) for k in ("since", "before") if q.get(k, "").isdigit()})
        if "conversation_id" in q and (participant is not None or q.get("view") == "conversation"):
            if not session.startswith("gui:") or not re.fullmatch(r"[0-9a-f]{64}", q["conversation_id"]):
                raise ValueError("Provide a valid bound desktop conversation_id.")
            kw["conversation_id"] = q["conversation_id"]
        if participant is not None:
            return web.json_response(await self.task_chats.scoped_read(q["task_id"], participant, node, session, **kw))
        if q.get("view") == "conversation":
            kw["view"] = "conversation"
        return web.json_response(await self.read(node, session, **kw))

    def _desktop_tui_session(self, req) -> str:
        session = req.match_info["session"]
        self.check_session(session)
        if not session.startswith("gui:") or not session[4:].strip():
            raise web.HTTPBadRequest(text='{"error":"Desktop TUI requires a desktop agent session."}',
                                     content_type="application/json")
        return session


    async def r_desktop_tui_read(self, req):
        session = self._desktop_tui_session(req)
        view = req.query.get("view")
        if view not in (None, "chatgpt"):
            raise ValueError("Unsupported desktop view.")
        result = await self.node(req.match_info["node"]).call("desktop_tui_read", timeout=25, session=session,
                                                              **({"presentation": view} if view else {}))
        return self._desktop_result(result)

    @staticmethod
    def _desktop_result(result) -> web.Response:
        """Desktop TUI / terminal RPCs report problems as {"status": ...}; map that to an HTTP status."""
        if not isinstance(result, dict):
            result = {"status": "unknown", "error": "The node returned an invalid desktop response."}
        status = TERMINAL_STATUS.get(result.get("status"), 200)
        return web.json_response(result, status=status, headers={"Cache-Control": "no-store"})


    async def _desktop_tui_change(self, req, method: str, fields: tuple[str, str], timeout: int):
        session = self._desktop_tui_session(req)
        body = await _json(req)
        if set(body) != set(fields) or not all(isinstance(v, str) and v.strip() for v in body.values()):
            raise ValueError(f"Provide {' and '.join(fields)} as text.")
        if method == "desktop_tui_navigate" and body["action"] not in DESKTOP_TUI_NAV_ACTIONS:
            raise ValueError("Unsupported Desktop TUI navigation action.")
        try:
            result = await self.node(req.match_info["node"]).call(method, timeout=timeout, session=session, **body)
        except (asyncio.TimeoutError, ConnectionError, web.HTTPBadGateway):
            result = {"status": "unknown", "error": "Could not confirm the desktop operation. Refresh the view."}
        return self._desktop_result(result)


    async def r_desktop_tui_navigate(self, req):
        return await self._desktop_tui_change(req, "desktop_tui_navigate", ("action", "view_id"), 45)


    async def r_desktop_tui_draft(self, req):
        return await self._desktop_tui_change(req, "desktop_tui_draft", ("draft", "view_id"), 180)


    async def r_desktop_tui_submit(self, req):
        return await self._desktop_tui_change(req, "desktop_tui_submit", ("draft", "review_id"), 180)

    async def _desktop_terminal(self, req, operation: str):
        """Relay one operation on a desktop app's live GUI2TUI terminal (desktop_terminal.py on the node)."""
        session = self._desktop_tui_session(req)
        if operation == "read":
            body = dict(req.query)
            if not body.get("cursor", "0").isdigit():
                raise ValueError("Provide a terminal_id and a nonnegative cursor.")
            body["cursor"] = int(body.get("cursor", "0"))
        else:
            if (req.content_length or 0) > TERMINAL_INPUT_JSON_MAX:
                return web.json_response({"error": "Desktop terminal request is too large."}, status=413)
            body = await _json(req)
        fields = TERMINAL_FIELDS[operation]
        if body.keys() != fields.keys() or any(type(body[k]) is not t or (t is str and not body[k].strip())
                                               for k, t in fields.items()):
            raise ValueError("Invalid desktop terminal request fields.")
        try:
            result = await self.node(req.match_info["node"]).call(f"desktop_terminal_{operation}", timeout=16,
                                                                  session=session, **body)
        except (asyncio.TimeoutError, ConnectionError, web.HTTPBadGateway):
            result = {"status": "unknown", "error": "Could not confirm the desktop terminal operation."}
        return self._desktop_result(result)

    async def r_desktop_terminal_open(self, req):
        return await self._desktop_terminal(req, "open")

    async def r_desktop_terminal_read(self, req):
        return await self._desktop_terminal(req, "read")

    async def r_desktop_terminal_key(self, req):
        return await self._desktop_terminal(req, "key")

    async def r_desktop_terminal_input(self, req):
        return await self._desktop_terminal(req, "input")

    async def r_desktop_terminal_resize(self, req):
        return await self._desktop_terminal(req, "resize")

    async def r_desktop_terminal_close(self, req):
        return await self._desktop_terminal(req, "close")

    async def _sync_history(self, node, conn):
        while self.nodes.get(node) is conn:
            try:
                await self._update_history(node, conn)
            except (OSError, ValueError, web.HTTPException) as error:
                log.warning("history sync unavailable for %s (%s)", node, type(error).__name__)
            await asyncio.sleep(60)

    # History keeps only chats that belong to an AIHub project: run inside a project folder of the workspace, or linked
    # to a task (member, earlier member session, assignee). Other chats on the machines are none of AIHub's business.
    def _task_links(self) -> dict:
        """(node, "claude:<uuid>" / "codex:<uuid>") -> (task id, project slug) for every chat linked to a task."""
        links = {}
        for t in self.tasks.all():
            rows = [r for r in t.get("task_chats") or [] if isinstance(r, dict)]
            rows += [p for r in rows for p in r.get("previous") or [] if isinstance(p, dict)]
            for r in rows:
                binding = str(r.get("binding") or "")
                if binding.startswith(("claude:", "codex:")):
                    links[(r.get("node"), binding)] = (t["id"], t.get("project") or "")
            if t.get("assignee_conversation"):
                links[(t.get("assignee_node"), t["assignee_conversation"])] = (t["id"], t.get("project") or "")
        return links

    def _history_place(self, node: str, row: dict, links: dict) -> dict | None:
        """{"project", "task"} of a chat, or None when it belongs to no AIHub project."""
        if link := links.get((node, row.get("conversation"))):
            return {"project": link[1], "task": link[0]}
        rel = self.to_rel(node, row.get("cwd") or "")
        parts = PurePosixPath(rel).parts if rel else ()
        if len(parts) >= 2 and parts[0] == "projects":
            return {"project": parts[1], "task": ""}
        return None

    async def _update_history(self, node, conn):
        catalog = await conn.call("history_catalog", timeout=60)
        if not isinstance(catalog, list):
            raise ValueError("Expected a history catalog.")
        links = await asyncio.to_thread(self._task_links)
        # Saved copies remember their project/task (shown while the machine is offline); others are not saved at all,
        # and copies saved before that rule (or whose chat left its project) are deleted.
        catalog = [{**m, **place} for m in catalog if isinstance(m, dict)
                   and (place := self._history_place(node, m, links)) is not None]
        removed = await asyncio.to_thread(self.history_store.prune, lambda n, meta: n != node or (
            meta.get("project") is not None or self._history_place(n, meta, links) is not None))
        if removed:
            log.info("history: removed %d saved chats of %s that belong to no project", removed, node)
        versions = await asyncio.to_thread(self.history_store.versions, node)
        for meta in catalog:
            if self.nodes.get(node) is not conn:
                return
            path = meta.get("path") if isinstance(meta, dict) else None
            if not isinstance(path, str) or not path or versions.get(path) == meta:
                continue
            try:
                cursor = await asyncio.to_thread(self.history_store.position, node, meta)
                while self.nodes.get(node) is conn:
                    page = await conn.call("history_export", timeout=45, path=path, cursor=cursor)
                    if self.nodes.get(node) is not conn:
                        return
                    if not isinstance(page, dict) or (not page.get("done") and page.get("cursor") == cursor):
                        raise ValueError("The transcript export did not advance.")
                    await asyncio.to_thread(self.history_store.append, node, meta, page, prior=cursor)
                    cursor = page["cursor"]
                    if page["done"]:
                        break
            except (OSError, ValueError, web.HTTPException) as error:
                log.warning("could not save a transcript from %s (%s)", node, type(error).__name__)

    async def read_saved_conversation(self, node, conversation, *, limit=80, before=None):
        return await asyncio.to_thread(self.history_store.find, node, conversation, before, limit)

    async def r_history(self, req):
        node = req.query.get("node") or None
        term = req.query.get("q", "").strip()[:200].casefold()
        try:
            limit = max(1, min(int(req.query.get("limit", 60)), 500))
            offset = max(0, int(req.query.get("offset", 0)))
        except ValueError:
            return web.json_response({"error": "Provide a valid history page."}, status=400)
        names = [n for n in self.nodes if not node or n == node]

        async def one(n):
            try:
                return [dict(h, node=n) for h in await self.node(n).call(
                    "history", timeout=8, limit=min(500, max(limit + offset, 120)))]
            except (OSError, ValueError, web.HTTPException):
                return []

        saved, live, links = await asyncio.gather(
            asyncio.to_thread(self.history_store.list, node, term, limit=100000),
            asyncio.gather(*(one(n) for n in names)),
            asyncio.to_thread(self._task_links),
        )
        merged = {(h["node"], h["agent"], h.get("conversation") or h["path"]): h for h in saved}
        for group in live:
            for row in group:
                haystack = (row.get(key) for key in ("title", "prompt", "cwd", "node", "agent"))
                if term and not any(term in str(value or "").casefold() for value in haystack):
                    continue
                key = (row["node"], row["agent"], row.get("conversation") or row["path"])
                merged[key] = {**merged.get(key, {}), **row}
        project = req.query.get("project")
        placed = []
        for h in merged.values():
            # Saved copies keep the place they had when saved (the machine may be offline or its mount moved since).
            place = self._history_place(h["node"], h, links) or ({"project": h["project"], "task": h.get("task", "")}
                                                                 if h.get("saved") and h.get("project") is not None else None)
            if place is not None and (project is None or place["project"] == project):
                placed.append({**h, **place})
        ordered = sorted(placed, key=lambda h: (-h["mtime"], h["node"], h["path"]))
        return web.json_response([dict(h, node_online=h["node"] in self.nodes)
                                  for h in ordered[offset:offset + limit]])

    async def r_history_read(self, req):
        q, node = req.query, req.match_info["node"]
        try:
            path = q["path"]
            limit = min(max(1, int(q.get("limit", 150))), 1000)
            before = int(q["before"]) if "before" in q else None
        except (KeyError, ValueError):
            return web.json_response({"error": "Provide a saved chat and valid history page."}, status=400)
        saved = await asyncio.to_thread(self.history_store.get, node, path, before=before, limit=limit)
        if saved is not None:
            return web.json_response(dict(saved, saved=True, node_online=node in self.nodes))
        if node not in self.nodes:
            return web.json_response({"error": "This chat hasn't been saved yet. Its source node is offline."},
                                     status=404)
        return web.json_response(await self.node(node).call("history_read", path=path, before=before, limit=limit))

    async def r_resume(self, req):
        b = await req.json()
        res = await self.node(req.match_info["node"]).call("resume", timeout=60, path=b["path"])
        return web.json_response(dict(res, node=req.match_info["node"]))


    async def r_chat_upload(self, req):
        """Resumable upload: POST {id,name,size} starts, GET reports progress, PATCH ?offset= appends one chunk."""
        if req.method == "POST":
            body = await _json(req)
            state = await asyncio.to_thread(self.chat_uploads.start, body["id"], body["name"], body["size"])
        elif req.method == "GET":
            state = await asyncio.to_thread(self.chat_uploads.status, req.match_info["upload"])
        else:
            if (req.content_length or 0) > CHUNK_SIZE:
                return web.json_response({"error": "The upload chunk is too large."}, status=413)
            data = await req.content.read(CHUNK_SIZE + 1)
            if len(data) > CHUNK_SIZE:
                return web.json_response({"error": "The upload chunk is too large."}, status=413)
            state = await asyncio.to_thread(self.chat_uploads.append, req.match_info["upload"],
                                            int(req.query.get("offset", "")), data)
        return web.json_response(state, headers={"Cache-Control": "no-store"})


    @staticmethod
    async def _message_body(req) -> dict:
        """The send form as a dict, from JSON or multipart (multipart can carry files: `uploads`)."""
        if not req.content_type.startswith("multipart/"):
            return await _json(req)
        body = {"workspace_files": [], "uploads": []}
        async for part in await req.multipart():
            if part.name == "file" and part.filename:
                body["uploads"].append((part.filename, await part.read(decode=False)))
            elif part.name == "workspace_file":
                body["workspace_files"].append(await part.text())
            elif part.name == "submit":
                body["submit"] = await part.text() != "0"
            elif part.name == "include_task_context":
                body["include_task_context"] = await part.text() == "true"
            elif part.name == "references":
                body["references"] = json.loads(await part.text())
            elif part.name in ("text", "conversation_id", "request_id"):
                body[part.name] = await part.text()
        return body

    async def r_send(self, req):
        node, session = req.match_info["node"], req.match_info["session"]
        participant = self._task_chat_participant(req)
        b = await self._message_body(req)
        text, submit, conversation_id = b.get("text", ""), b.get("submit", True), b.get("conversation_id")
        uploads, workspace_files, upload_ids = b.get("uploads", []), b.get("workspace_files", []), b.get("upload_ids", [])
        if not isinstance(text, str) or not isinstance(workspace_files, list) or not isinstance(submit, bool):
            raise ValueError("Provide a chat message.")
        if conversation_id is not None:  # a desktop chat pinned to one conversation
            if not session.startswith("gui:") or not isinstance(conversation_id, str) \
                    or not re.fullmatch(r"[0-9a-f]{64}", conversation_id):
                raise ValueError("Provide a valid bound desktop conversation_id.")
            if not submit or not (text.strip() or uploads or upload_ids):
                raise ValueError("Provide a submitted message or image for the bound desktop chat.")
        desktop = conversation_id is not None
        if participant is not None:
            tid = req.query["task_id"]
            if references := b.get("references"):
                context = await self.chat_context.resolve(tid, references, exclude_participant=participant)
                text = f"{text}\n\n{context}" if context else text
            row, conn = await self.task_chats.scope(tid, participant, node, session, action="send",
                                                    conversation_id=conversation_id)
            desktop = row["kind"] == "gui"
            if desktop and (workspace_files or not submit):
                raise ValueError("A bound desktop chat can send local images from this device.")
        else:
            await self._check_task_query(req)
            if workspace_files and not session.startswith("tmux:"):
                raise ValueError("Shared workspace attachments are available in terminal chats.")
        if desktop:
            self._check_desktop_images(uploads)
        shared = [self.workspace_attachment(rel) for rel in workspace_files]
        saved = await asyncio.to_thread(self._uploaded_chat_files, upload_ids, desktop=desktop)
        files = [self.store_upload(name, data) for name, data in uploads] + shared + saved
        if participant is None:
            return web.json_response(await self.send(node, session, text, files, submit,
                                                     conversation_id=conversation_id))
        outcome = await self.task_chats.dispatch(tid, row, conn, text, files=files, submit=submit,
                                                 include_task_context=b.get("include_task_context") is True)
        return web.json_response(outcome, status=200 if outcome.get("ok") is True else 409)

    async def r_keys(self, req):
        body = await _json(req)
        return await self._session_action(req, "keys", keys=body["keys"])

    async def _session_action(self, req, action: str, **kw):
        node, session = req.match_info["node"], req.match_info["session"]
        self.check_session(session)
        if (participant := self._task_chat_participant(req)) is not None:
            _, conn = await self.task_chats.scope(req.query["task_id"], participant, node, session, action=action)
        else:
            await self._check_task_query(req)
            conn = self.node(node)
        return web.json_response(await conn.call(action, session=session, **kw))


    async def r_kill(self, req):
        return await self._session_action(req, "kill")

    async def r_launch(self, req):
        b = await req.json()
        node = b["node"]
        if "project" in b:
            project = b["project"]
            if not isinstance(project, str) or project in (".", "..") or not re.fullmatch(r"[\w.-]+", project):
                return web.json_response({"error": "Choose a valid project."}, status=400)
            rel = f"projects/{project}"
            try:
                folder = self.safe_path(rel)
            except (OSError, RuntimeError, web.HTTPForbidden):
                return web.json_response({"error": "The project must be a direct workspace folder."}, status=400)
            if folder != self.root / rel:
                return web.json_response({"error": "The project must be a direct workspace folder."}, status=400)
            if not folder.is_dir():
                return web.json_response({"error": "Project folder not found."}, status=404)
            self.node(node)
            cwd = self.from_rel(node, rel)
            if not cwd:
                return web.json_response({"error": "The selected node has no workspace mapping for this project."}, status=400)
        else:
            cwd = b.get("cwd", "")
            if b.get("cwd_rel") is not None:  # workspace-relative -> node path
                cwd = self.from_rel(node, b["cwd_rel"]) or cwd
        return web.json_response(await self.launch(node, b["preset"], cwd, b.get("prompt", ""), b.get("name", "")))


    async def r_handoff(self, req):
        b = await _json(req)
        return web.json_response(await self.handoff(b["src_node"], b["src_session"], b["dst_node"],
                                                    b.get("dst_session", ""), b.get("preset", ""), b.get("note", ""),
                                                    b.get("task", "")))

    async def r_calls(self, req):
        c = self.calls
        pol = [{"name": p.name, "allow": sorted(p.allow), "nodes": p.nodes, "main": tok == self.token}
               for tok, p in c.policies.items()]
        return web.json_response({"limits": {"max_depth": c.max_depth, "max_concurrent": c.max_concurrent, "timeout": c.timeout},
                                  "policies": pol, "active": [x.view() for x in c.active.values()],
                                  "recent": [x.view() for x in c.recent]})

    async def r_handoffs(self, req):
        return web.json_response(self.handoff_list())

    async def r_hub_info(self, req):
        """What this hub offers, so the web app shows only what applies (read once at start)."""
        return web.json_response({"network": self.network_service, "desktop_apps": self.desktop_apps})

    async def r_stats(self, req):
        return web.json_response(self.folder_stats())

    async def r_setup(self, req):
        return web.json_response(self._setup_snapshot())

    async def r_update_setup(self, req):
        changes = {
            "machines": self.setup.add_machine,
            "nodes": self.setup.add_node,
            "spaces": self.setup.add_space,
            "connections": self.setup.connect_space,
        }
        changes[req.match_info["collection"]](await req.json())
        return web.json_response(self._setup_snapshot())


    def _hub_url(self, req) -> str:
        host, _, port = self.listen.rpartition(":")
        return f"http://{req.host}" if host in ("", "0.0.0.0", "::") else f"http://{self.listen}"

    # ---- network page (see network.py) ----
    async def r_network(self, req):
        return web.json_response(await self.network.info())

    async def r_network_add(self, req):
        body = await req.json()
        return web.json_response(await self.network.add(str(body.get("kind", "")), body.get("name")))

    async def r_network_agent_status(self, req):
        return web.json_response(await self.network.agent_status(req.query.get("name")))

    async def r_network_easytier(self, req):
        return web.json_response(await self.network.easytier_config(req.query.get("name")))

    async def r_setup_scan(self, req):
        """Machines reachable on the hub's private subnet, and which of them already run a node."""
        host = self.listen.rpartition(":")[0]
        network = provision.subnet_of(host)
        if network is None:
            raise ValueError("The hub does not listen on a private IPv4 address, so there is no subnet to scan.")
        found = await provision.scan(network, host)
        by_ip = {}
        for name, conn in self.nodes.items():
            by_ip.setdefault(getattr(conn, "remote", ""), []).append(name)
        tokens = self.node_tokens.names()
        for item in found:
            item["nodes"] = by_ip.get(item["ip"], []) + [n for n, t in tokens.items()
                                                         if t["ip"] == item["ip"] and n not in by_ip.get(item["ip"], [])]
        return web.json_response({"subnet": str(network), "hub": host, "machines": found, "join_url": self.join_url})

    def _pairing(self, code: str) -> provision.Pairing:
        pairing = self.pairings.get(code)
        if pairing is None or pairing.expires < time.time() - 3600:  # status stays readable for an hour
            raise FileNotFoundError("This connection link has expired. Start again.")
        return pairing

    async def r_setup_pair(self, req):
        """POST {ip, name, platform, workspace?}: a one-time install link for that machine."""
        b = await _json(req)
        if b.get("name") in self.nodes:
            raise ValueError(f"A node named {b['name']} is already connected. Choose another name.")
        pairing = provision.new_pairing(_text(b, "ip"), _text(b, "name"), _text(b, "platform"),
                                        _text(b, "workspace", ""))
        self.pairings = {c: p for c, p in self.pairings.items() if p.expires > time.time() - 3600}
        self.pairings[pairing.code] = pairing
        asyncio.create_task(self.bootstrap.prepare(provision.likely_targets(pairing.platform)))
        return web.json_response({**pairing.public(), "command": provision.install_command(self._hub_url(req), pairing)})

    # ---- shared spaces (shares.py; node side in shares_node.py) ----------------------------------------------------
    def _share_address(self, node: str) -> str:
        """The VPN address other machines reach `node` on ("" when offline)."""
        conn = self.nodes.get(node)
        if conn is None or not conn.info.get("shares"):
            return ""
        remote = getattr(conn, "remote", "")
        if remote in ("127.0.0.1", "::1"):  # the node next to the hub: use the hub's own VPN address if it has one
            host = self.listen.rpartition(":")[0]
            return host if host not in ("", "0.0.0.0", "::") else remote
        return remote

    async def _shares_connected(self, name: str, conn) -> None:
        """A node connected: the hub's own node shares the workspace (first time), then everything is re-applied
        for it and for the machines that mount its spaces (its address may have changed)."""
        if not conn.info.get("shares"):
            return
        if self._is_hub_machine(conn) and shares.WORKSPACE not in self.shares.spaces:
            self.shares.create("Hub workspace", name, str(self.root), sid=shares.WORKSPACE)
        workspace = self.shares.spaces.get(shares.WORKSPACE)
        if workspace and workspace["owner"] == name and not conn.info.get("workspace"):
            try:  # the owner of the hub workspace uses the folder itself
                await self._apply_workspace(name, conn, workspace["path"])
            except Exception as error:  # noqa: BLE001
                log.warning("could not set %s's workspace: %s", name, error)
        await asyncio.sleep(1)
        await self.apply_shares(name)
        others = {n for s in self.shares.owned_by(name) for n in self.shares.mounters(s["id"])}
        await asyncio.gather(*(self.apply_shares(n) for n in others if n in self.nodes))

    async def apply_shares(self, name: str) -> None:
        conn = self.nodes.get(name)
        if conn is None or not conn.info.get("shares"):
            return
        serve, mounts, waiting = self.shares.desired(name, self._share_address)
        for sid in waiting:
            self.share_status[f"{sid}/{name}"] = {"state": "waiting", "detail": f"{self.shares.get(sid)['owner']} is offline"}
        for item in [*serve, *mounts]:
            self.share_status[f"{item['id']}/{name}"] = {"state": "working", "detail": ""}
        try:  # the first time a machine downloads rclone (~30 MB) from the hub, which can take minutes
            result = await conn.call("spaces_apply", timeout=1200, serve=serve, mounts=mounts)
        except Exception as error:  # noqa: BLE001 - shown in the grid
            detail = ("Timed out." if isinstance(error, asyncio.TimeoutError)
                      else str(getattr(error, "text", "") or error) or type(error).__name__)
            for item in [*serve, *mounts]:
                self.share_status[f"{item['id']}/{name}"] = {"state": "error", "detail": detail}
            return
        for sid, status in {**result.get("serve", {}), **result.get("mounts", {})}.items():
            self.share_status[f"{sid}/{name}"] = status
        self.changed()
        for sid, status in result.get("serve", {}).items():
            if status.get("state") == "serving":
                self.shares.remember_address(sid, self._share_address(name))
                space = self.shares.get(sid)
                if not await self._reachable(self._share_address(name), space["port"]):
                    status.update(state="blocked", detail="Shared, but other machines cannot reach it (firewall).")
                    self.changed()
        await self._use_workspace_copy(name, result.get("mounts", {}).get(shares.WORKSPACE, {}))

    async def _use_workspace_copy(self, name: str, status: dict) -> None:
        """The hub workspace mounted (or synced, once the first sync is done) on a node becomes its workspace
        (path translation, task folders)."""
        conn = self.nodes.get(name)
        if not conn or status.get("state") not in ("mounted", "synced") or conn.info.get("workspace") == status.get("path"):
            return
        try:
            await self._apply_workspace(name, conn, status["path"])
        except Exception as error:  # noqa: BLE001
            log.warning("could not set %s's workspace to %s: %s", name, status.get("path"), error)

    @staticmethod
    async def _reachable(host: str, port: int) -> bool:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 3)
            writer.close()
            return True
        except (OSError, asyncio.TimeoutError):
            return False

    async def r_shares(self, req):
        """GET: the spaces with, per machine, whether it shares / mounts each one."""
        nodes = sorted({*self.nodes, *(n["name"] for n in self.setup.snapshot()["nodes"])})
        spaces = self.shares.public()
        for space in spaces:
            space["status"] = {}
            for n in nodes:
                key = f"{space['id']}/{n}"
                if n == space["owner"]:
                    default = {"state": "waiting", "detail": f"{n} is offline"} if n not in self.nodes else {"state": "working"}
                elif n in space["mounts"]:
                    default = {"state": "working"}
                else:
                    space["status"][n] = {"state": "off"}
                    continue
                space["status"][n] = self.share_status.get(key, default)
        # Live state from the nodes: progress of whatever they are doing (e.g. downloading rclone) and the state of
        # every synced space (syncs run on the node in the background, so only the node knows how far they are).
        ask = sorted({n for space in spaces for n, st in space["status"].items() if n in self.nodes
                      and (st.get("state") == "working" or space["modes"].get(n) == "sync")})
        replies = await asyncio.gather(*(self.nodes[n].call("spaces_progress", timeout=5) for n in ask),
                                       return_exceptions=True)
        for n, reply in zip(ask, replies):
            if not isinstance(reply, dict):
                continue
            for space in spaces:
                st = space["status"].get(n, {})
                live = (reply.get("syncs") or {}).get(space["id"]) if space["modes"].get(n) == "sync" else None
                if live:
                    st = space["status"][n] = {**live, "mode": "sync"}
                    if space["id"] == shares.WORKSPACE:
                        await self._use_workspace_copy(n, live)
                if st.get("state") in ("working", "syncing") and not st.get("progress") and reply.get("apply"):
                    space["status"][n] = {**st, "progress": reply["apply"]}
        return web.json_response({"spaces": spaces, "nodes": [{"name": n, "online": n in self.nodes,
                                  "supported": bool(self.nodes.get(n) and self.nodes[n].info.get("shares"))} for n in nodes]})

    async def r_share_create(self, req):
        """POST {name, owner, path}: share a folder of `owner` as a new space."""
        b = await _json(req)
        owner = _text(b, "owner")
        if not (self.nodes.get(owner) and self.nodes[owner].info.get("shares")):
            raise ValueError(f"{owner} is offline or too old to share folders; update it first.")
        self.shares.create(_text(b, "name"), owner, _text(b, "path"))
        self._apply_later(owner)
        return await self.r_shares(req)

    async def r_share_delete(self, req):
        sid = req.match_info["space"]
        if sid == shares.WORKSPACE:
            raise ValueError("The hub workspace stays shared; unmount it on the machines that don't need it.")
        for node in self.shares.remove(sid):
            self.share_status.pop(f"{sid}/{node}", None)
            self._apply_later(node)
        return await self.r_shares(req)

    async def r_share_mount(self, req):
        """POST {mode: mount|sync} / DELETE: mount or sync the space on that node, or stop."""
        sid, node = req.match_info["space"], req.match_info["node"]
        mode = (await _json(req)).get("mode", "mount") if req.method == "POST" and req.can_read_body else "mount"
        self.shares.set_mount(sid, node, req.method == "POST", mode)
        if req.method == "POST":
            self.share_status[f"{sid}/{node}"] = {"state": "working"}
        if req.method == "DELETE":
            self.share_status.pop(f"{sid}/{node}", None)
        self._apply_later(node)
        return await self.r_shares(req)

    def _apply_later(self, node: str) -> None:
        """Apply in the background (a first mount downloads rclone); the page polls while it shows Working…"""
        for space in self.shares.spaces.values():
            if node == space["owner"] or node in self.shares.mounters(space["id"]):
                self.share_status.setdefault(f"{space['id']}/{node}", {"state": "working"})
                if self.share_status[f"{space['id']}/{node}"].get("state") in ("off", "error"):
                    self.share_status[f"{space['id']}/{node}"] = {"state": "working"}
        asyncio.create_task(self.apply_shares(node))

    async def r_node_dirs(self, req):
        """GET ?path=: folder picker on a node."""
        return web.json_response(await self.node(req.match_info["node"]).call("list_dirs", timeout=30,
                                                                              path=req.query.get("path", "")))

    async def r_node_rclone(self, req):
        return web.FileResponse(await self.bootstrap.rclone(req.match_info["target"]))

    async def _auto_update(self, name: str, conn) -> None:
        """A node that connects with older code (e.g. right after the hub was updated) is asked to update itself,
        once per hub version, unless its node.toml says auto_update = false. Older nodes can't: Setup shows Update."""
        if conn.info.get("auto_update") is not True:
            return
        version = await asyncio.to_thread(provision.code_version)
        if conn.info.get("version") == version or self.update_tried.get(name) == version:
            return
        self.update_tried[name] = version
        await asyncio.sleep(2)  # let the node finish its hello work first
        try:
            await conn.call("update", timeout=120, version=version)
            self.update_errors.pop(name, None)
            log.info("node %s is updating to %s", name, version)
        except Exception as error:  # noqa: BLE001 - shown on the node's Setup card
            self.update_errors[name] = str(getattr(error, "text", "") or error)
            log.warning("node %s could not update: %s", name, error)

    async def r_node_package(self, req):
        """The node package (for node auto-updates; node tokens may fetch it)."""
        return web.Response(body=await asyncio.to_thread(provision.package), content_type="application/gzip")

    async def r_setup_node_update(self, req):
        """POST: a one-time update command for a connected node (same machine, name, platform and workspace), for
        nodes too old to update automatically (no rpc_update) or with auto_update = false."""
        name = req.match_info["node"]
        conn = self.nodes.get(name)
        if conn is None:
            raise FileNotFoundError(f"{name} is offline. Start it on that machine first, or connect it again.")
        if self._is_hub_machine(conn):
            raise ValueError(f"{name} runs next to the hub: restart it there with  systemctl restart aihub-node")
        version = await asyncio.to_thread(provision.code_version)
        pairing = provision.new_pairing(conn.remote, name, provision.platform_of(conn.info),
                                        conn.info.get("workspace") or "", update=version)
        self.pairings = {c: p for c, p in self.pairings.items() if p.expires > time.time() - 3600}
        self.pairings[pairing.code] = pairing
        asyncio.create_task(self.bootstrap.prepare(provision.likely_targets(pairing.platform)))
        return web.json_response({**pairing.public(), "command": provision.install_command(self._hub_url(req), pairing)})

    async def r_setup_pair_status(self, req):
        """The live checklist of a connection: script fetched, node connected, workspace, agents."""
        p = self._pairing(req.match_info["code"])
        conn = self.nodes.get(p.name)
        connected = bool(conn and getattr(conn, "remote", "") == p.ip
                         and (not p.update or conn.info.get("version") == p.update))
        steps = [{"name": "Install command run", "status": "pass" if p.packaged else "pending",
                  "detail": "The machine downloaded AIHub." if p.packaged else
                  ("Script downloaded; installing…" if p.fetched else "Waiting for the command to run on the machine.")},
                 {"name": "Node updated" if p.update else "Node connected", "status": "pass" if connected else "pending",
                  "detail": f"{p.name} is online from {p.ip}" + (" with the current version." if p.update else ".")
                  if connected else "Waiting for the node to reconnect with the new version." if p.update
                  else "Waiting for the node to connect."}]
        if connected:
            mounted = self.workspace_check_passed(p.name)
            steps.append({"name": "Shared workspace", "status": "pass" if mounted else "fail" if conn.info.get("workspace") else "pending",
                          "detail": "Reads and writes the hub workspace." if mounted else
                          "Mount the workspace with Mountain Duck and set its path, then check again."
                          if not conn.info.get("workspace") else "The mounted folder is not the hub workspace yet. Check again."})
            presets = conn.info.get("presets") or []
            found = conn.info.get("agents_found") or []
            steps.append({"name": "Agents", "status": "pass" if presets else "pending",
                          "detail": ", ".join(f"{a['agent']} {a['version'].split(' ')[0]}".strip() for a in found)
                          or ", ".join(presets) or
                          "No agent CLI found on this system's PATH. Install one there (e.g. codex, claude), then Rescan."})
        return web.json_response({**p.public(), "steps": steps, "node": p.name if connected else None})

    async def r_setup_pair_ssh(self, req):
        """POST {user, port?, password?}: run the install command over SSH from the hub."""
        p = self._pairing(req.match_info["code"])
        b = await _json(req)
        user = _text(b, "user")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", user):
            raise ValueError("Enter a valid SSH user name.")
        port = int(b.get("port") or 22)
        password = b.get("password") if isinstance(b.get("password"), str) else ""
        if p.ssh.get("state") == "running":
            raise AssignmentConflict("The SSH install is already running.")
        command = provision.install_command(self._hub_url(req), p)
        # For Windows the command already starts with `wsl …`: Windows OpenSSH runs it in its default shell.
        p.ssh = {"state": "running", "log": ""}
        asyncio.create_task(provision.ssh_install(p.ip, user, port, password, command, p.ssh))
        return web.json_response(p.public())

    async def r_install_script(self, req):
        """The installer for a pairing. Only the chosen machine (by IP) can fetch it, only before it expires."""
        p = self.pairings.get(req.match_info["code"])
        if p is None or p.expires < time.time() or (req.remote or "") != p.ip:
            return web.Response(status=404, text="echo 'This AIHub link is invalid or expired.' >&2; exit 1\n")
        if not p.token:
            p.token = self.node_tokens.issue(p.name, p.ip)
        p.fetched = time.time()
        p.expires = max(p.expires, time.time() + 1800)  # a slow download must not outlive its link
        return web.Response(text=provision.install_script(self._hub_url(req), p, self.workspace_id),
                            content_type="text/x-shellscript")

    def _install_pairing(self, req) -> provision.Pairing:
        """The pairing of an installer download; only for its machine, after it fetched the script."""
        p = self.pairings.get(req.match_info["code"])
        if p is None or p.expires < time.time() or (req.remote or "") != p.ip or not p.fetched:
            raise web.HTTPNotFound()
        return p

    async def r_install_package(self, req):
        p = self._install_pairing(req)
        p.packaged = time.time()
        data = await asyncio.to_thread(provision.package)
        return web.Response(body=data, content_type="application/gzip")

    async def r_install_uv(self, req):
        self._install_pairing(req)
        return web.FileResponse(await self.bootstrap.uv(req.match_info["target"]))

    async def r_install_python(self, req):
        """A python-build-standalone mirror for uv (UV_PYTHON_INSTALL_MIRROR)."""
        self._install_pairing(req)
        return web.FileResponse(await self.bootstrap.python(req.match_info["tag"], req.match_info["file"]))

    async def r_install_wheels(self, req):
        """A --find-links page (and the files) with the node's dependencies for that platform."""
        self._install_pairing(req)
        folder = await self.bootstrap.wheels(req.match_info["target"])
        name = req.match_info.get("file")
        if name:
            path = folder / name
            if "/" in name or not name.endswith(".whl") or not path.is_file():
                raise web.HTTPNotFound()
            return web.FileResponse(path)
        links = "".join(f'<a href="{quote(f.name)}">{f.name}</a><br>\n' for f in sorted(folder.glob("*.whl")))
        return web.Response(text=f"<html><body>\n{links}</body></html>", content_type="text/html")

    async def r_setup_remove(self, req):
        """DELETE a machine (with its nodes) or a single node from Setup; also revokes their own tokens."""
        kind, key = req.match_info["kind"], req.match_info["key"]
        online = set(self.nodes)
        if kind == "nodes":
            snapshot = self.setup.remove_node(key, online)
            self.node_tokens.revoke(key)
        else:
            names = [n["name"] for n in self.setup.snapshot()["nodes"] if n["machine_id"] == key]
            snapshot = self.setup.remove_machine(key, online)
            for name in names:
                self.node_tokens.revoke(name)
        return web.json_response(self._setup_snapshot() if snapshot else {})

    async def r_node_revoke(self, req):
        """Revoke a node's own token and disconnect it."""
        name = req.match_info["node"]
        revoked = self.node_tokens.revoke(name)
        conn = self.nodes.get(name)
        if revoked and conn:
            await conn.ws.close()
        return web.json_response({"ok": True, "revoked": revoked})

    async def _apply_workspace(self, name: str, conn, path: str) -> dict:
        update = await conn.call("set_workspace", timeout=20, path=path)
        conn.info.update(update)
        self.setup.observe_node(conn.info)
        try:
            check = await self._check_setup(name, DEFAULT_SPACE)
        except web.HTTPConflict:
            check = None  # a check is already running; its result lands on the Setup page
        self.changed()
        return {"workspace": update["workspace"], "check": check}

    async def r_node_find_workspace(self, req):
        """Let the node search for the hub workspace (marker file) and use it when found."""
        name = req.match_info["node"]
        conn = self.node(name)
        found = await conn.call("find_workspace", timeout=60, marker_id=self.workspace_id)
        if found.get("path"):
            return web.json_response({**found, **await self._apply_workspace(name, conn, found["path"])})
        return web.json_response(found)

    async def r_node_set_workspace(self, req):
        """POST {path}: the node's shared-workspace folder (Windows paths are converted for WSL)."""
        name, body = req.match_info["node"], await _json(req)
        return web.json_response(await self._apply_workspace(name, self.node(name), _text(body, "path")))

    async def r_agent_setup(self, req):
        """GET: each agent on a node (version, signed in, connected to AIHub) with the node's default model/effort."""
        name = req.match_info["node"]
        conn = self.node(name)
        agents = await conn.call("agent_status", timeout=60)
        return web.json_response({"agents": agents, "defaults": self.setup.agent_defaults(name),
                                  "options": conn.info.get("agent_options") or {}})

    async def r_agent_connect_mcp(self, req):
        name, agent = req.match_info["node"], req.match_info["agent"]
        agents = await self.node(name).call("connect_mcp", timeout=60, agent=agent)
        return web.json_response({"agents": agents, "defaults": self.setup.agent_defaults(name)})

    async def r_agent_defaults(self, req):
        """POST {model, effort}: what new sessions of that preset on that node start with (empty = agent's own)."""
        name, preset, body = req.match_info["node"], req.match_info["preset"], await _json(req)
        if preset not in (self.node(name).info.get("presets") or []):
            raise ValueError(f"{name} has no agent preset {preset!r}.")
        defaults = self.setup.set_agent_defaults(name, preset, _text(body, "model", ""), _text(body, "effort", ""))
        return web.json_response({"defaults": defaults})

    async def r_node_agents(self, req):
        """Rescan a node's agent CLIs (after installing one); updates what the hub knows about it."""
        conn = self.node(req.match_info["node"])
        result = await conn.call("agents", timeout=60)
        conn.info.update(result)
        self.setup.observe_node(conn.info)
        self.refresh_setup_tasks()
        return web.json_response(result)

    async def r_node_hide_agent(self, req):
        """POST {hidden}: hide an agent on a node (AIHub stops offering it) or show it again."""
        name, agent, body = req.match_info["node"], req.match_info["agent"], await _json(req)
        conn = self.node(name)
        result = await conn.call("hide_agent", timeout=60, agent=agent, hidden=body.get("hidden", True) is not False)
        conn.info.update(result)
        self.setup.observe_node(conn.info)
        self.refresh_setup_tasks()
        return web.json_response(result)

    async def r_check_setup(self, req):
        body = await _json(req)
        space = body.get("space_id", DEFAULT_SPACE)
        if not isinstance(space, str):
            raise ValueError("Choose a shared space to check.")
        return web.json_response(await self._check_setup(req.match_info["node"], space))

    async def _caller_label(self, tid: str, ctx: dict) -> str:
        caller = await self.calls.resolve_caller(ctx.get("caller", ""))
        if caller:
            try:
                for member in await self.task_chats.participants(tid):
                    if (member["node"], member["session"]) == caller:
                        return f"{member['label']} on {member['node']}"
            except (FileNotFoundError, ValueError):
                pass
            return f"an agent on {caller[0]}"
        return f"an agent on {ctx['node']}" if ctx.get("node") else "an agent"

    async def r_task_summary_request(self, req):
        """POST: ask an idle agent on the task to refresh its Status (overview)."""
        return web.json_response(await self.task_chats.request_summary(req.match_info["tid"]))

    @staticmethod
    def _public_task(t: dict) -> dict:
        t.pop("task_chats", None)
        t.pop("task_chat_labels", None)
        return t

    def _with_phase(self, t: dict) -> dict:
        t["phase"] = self.runner.phase_for(t)
        t["conversation_load"] = self.runner.conversation_load_for(t)
        return self._public_task(t)

    def _check_task_changes(self, tid: str, fields) -> None:
        if "acceptance_source" in fields:
            raise ValueError("Report acceptance evidence through a task run or independent verify.")
        if {"assignee_conversation", "assignee_title"}.intersection(fields):
            raise ValueError("Select the named chat from Task Detail to update its binding.")
        if {"assignee", "assignee_node", "assignee_session"}.intersection(fields):
            self.runner.require_assignment_change(tid)
        elif {"status", "project"}.intersection(fields) and self.tasks.get(tid).get("human_action"):
            raise ContinuationPending("This task has an outstanding action in its original session.")

    async def r_tasks(self, req):
        return web.json_response([self._with_phase(t) for t in self.tasks.all()])

    async def r_task_verify(self, req):
        b = await req.json() if req.can_read_body else {}
        return web.json_response(self._with_phase(await self.runner.start_verify(req.match_info["tid"], b.get("node", ""))))

    async def r_task_request_changes(self, req):
        body = await req.json()
        return web.json_response(self._with_phase(self.runner.request_changes(req.match_info["tid"], body.get("reason"))))

    async def r_task_resume(self, req):
        body = await req.json()
        return web.json_response(self._with_phase(self.runner.resume(req.match_info["tid"], body.get("action_id"))))

    async def r_task_check_continuation(self, req):
        body = await req.json()
        task = await self.runner.check_continuation(req.match_info["tid"], body.get("action_id"))
        return web.json_response(self._with_phase(task))

    async def r_task_create(self, req):
        body = await req.json()
        body.pop("acceptance_source", None)
        return web.json_response(self._public_task(self.tasks.create(body)))

    async def r_task_update(self, req):
        tid = req.match_info["tid"]
        body = await req.json()
        self._check_task_changes(tid, body)
        return web.json_response(self._with_phase(self.tasks.update(tid, body)))

    async def r_task_delete(self, req):
        tid = req.match_info["tid"]
        if self.runner.phase.get(tid) == "loading_chat":
            raise AssignmentConflict("Stop waiting for the chat before deleting the task.")
        if self.tasks.get(tid).get("human_action"):
            raise ContinuationPending("This task has an outstanding action in its original session.")
        if self.task_chats.reserves_task(tid):
            raise ContinuationPending("Check the pending quick message before deleting this task.")
        self.tasks.delete(tid)
        return web.json_response({"ok": True})

    async def r_task_preview_run(self, req):
        b = await req.json()
        return web.json_response(await self.runner.preview(req.match_info["tid"], b["node"], b.get("session", ""),
                                                           b.get("preset", ""), b.get("note", "")))

    async def r_task_chats(self, req):
        return web.json_response(await self.task_chats.list(req.match_info["tid"]))


    async def r_task_chat_add(self, req):
        body = await _json(req)
        return web.json_response(await self.task_chats.add(req.match_info["tid"], body["node"], body["session"]))


    async def r_task_chat_rename(self, req):
        """PATCH a member: {label} renames, {model, effort} restarts its session with those settings."""
        tid, member, body = req.match_info["tid"], req.match_info["participant"], await _json(req)
        if "model" in body or "effort" in body:
            result = await self.task_chats.configure(tid, member, model=_text(body, "model", ""),
                                                     effort=_text(body, "effort", ""))
            if "label" not in body:
                return web.json_response(result)
        return web.json_response(await self.task_chats.rename(tid, member, body["label"]))

    async def r_task_member_remove(self, req):
        return web.json_response(await self.task_chats.remove(req.match_info["tid"], req.match_info["participant"]))

    async def r_task_member_start(self, req):
        """POST {node, preset, model?, effort?, name?, text?, replace?}: start a session as a task member."""
        b = await _json(req)
        return web.json_response(await self.task_chats.start(
            req.match_info["tid"], _text(b, "node"), _text(b, "preset"), model=_text(b, "model", ""),
            effort=_text(b, "effort", ""), name=_text(b, "name", ""), replace=_text(b, "replace", ""),
            text=b.get("text") if isinstance(b.get("text"), str) else ""))

    async def r_task_chat_context(self, req):
        result = await self.chat_context.search(req.match_info["tid"], req.query.get("q", ""),
                                                exclude_participant=req.query.get("participant"))
        return web.json_response(result)


    async def r_task_chat_message(self, req):
        tid, body = req.match_info["tid"], await _json(req)
        participant, text = body.get("participant"), body.get("text")
        if not isinstance(participant, str) or not isinstance(text, str) or not text.strip():
            raise ValueError("Choose an agent and enter a message.")
        context = await self.chat_context.resolve(tid, body.get("references", []), exclude_participant=participant)
        outcome = await self.task_chats.send(tid, participant, text, context=context,
                                             include_task_context=body.get("include_task_context") is True)
        return web.json_response(outcome, status=200 if outcome.get("ok") is True else 409)


    async def r_task_chat_acknowledge(self, req):
        body = await _json(req)
        return web.json_response(await self.task_chats.acknowledge(req.match_info["tid"], body["participant"],
                                                                   body.get("attempt_id", "")))


    async def r_task_assign(self, req):
        b = await _json(req)
        if "message" in b and not isinstance(b["message"], str):
            raise ValueError("The outgoing message must contain text.")
        return web.json_response(await self.assign(req.match_info["tid"], b["node"], b.get("session", ""),
                                                   b.get("preset", ""), b.get("note", ""),
                                                   preview_revision=b.get("preview_revision"), message=b.get("message")))

    async def r_task_reassign(self, req):
        b = await _json(req)
        task = await self.reassign(req.match_info["tid"], _text(b, "node"), _text(b, "session"),
                                   _text(b, "expected_node", ""), _text(b, "expected_session", ""))
        return web.json_response(self._with_phase(task))


    async def r_task_reassign_conversation(self, req):
        b = await _json(req)
        task = await self.reassign_conversation(
            req.match_info["tid"], _text(b, "node"), _text(b, "conversation"), _text(b, "expected_node", ""),
            _text(b, "expected_session", ""), _text(b, "expected_conversation", ""), b.get("resume") is True)
        return web.json_response(self._with_phase(task))

    async def r_task_conversation_status(self, req):
        return web.json_response(self._with_phase(self.tasks.get(req.match_info["tid"])))


    async def r_task_cancel_conversation(self, req):
        b = await _json(req)
        return web.json_response(self._with_phase(self.runner.cancel_conversation_load(req.match_info["tid"],
                                                                                       _text(b, "operation_id"))))

    async def r_projects(self, req):
        return web.json_response(T.projects(self.root, self.tasks.all()))


    async def r_project_create(self, req):
        b = await _json(req)
        try:
            return web.json_response(T.create_project(self.root, b.get("name", ""), b.get("description", "")))
        except FileExistsError:
            raise ValueError("a project with that name already exists") from None

    async def r_fs_put(self, req):
        p = self.safe_path(req.match_info["path"])
        if p.suffix.lower() not in (".md", ".txt"):
            raise web.HTTPBadRequest(text='{"error":"only .md and .txt files can be edited here"}', content_type="application/json")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(await req.text(), encoding="utf-8")
        return web.json_response({"ok": True})

    # workspace files
    def safe_path(self, rel: str) -> Path:
        p = (self.root / rel.lstrip("/")).resolve()
        if p != self.root and self.root not in p.parents:
            raise web.HTTPForbidden()
        if p.is_relative_to(self.root / STAGING_NAME):
            raise web.HTTPForbidden()
        return p

    async def r_fs_list(self, req):
        p = self.safe_path(req.query.get("path", ""))
        if not p.is_dir():
            raise web.HTTPNotFound()
        items = []
        for c in sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower())):
            if c.name.startswith("."):
                continue
            st = c.stat()
            items.append({"name": c.name, "dir": c.is_dir(), "size": st.st_size, "mtime": st.st_mtime})
        rel = "" if p == self.root else p.relative_to(self.root).as_posix()
        return web.json_response({"path": rel, "items": items})

    async def r_fs_get(self, req):
        p = self.safe_path(req.match_info["path"])
        if not p.is_file():
            raise web.HTTPNotFound()
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or p.suffix in (".md", ".json", ".jsonl", ".py", ".ts", ".toml", ".yaml", ".yml"):
            ctype = "text/plain; charset=utf-8"  # never let workspace files run as HTML in the app's origin
        return web.FileResponse(p, headers={"Content-Type": ctype, "X-Content-Type-Options": "nosniff",
                                            "Content-Security-Policy": "sandbox"})

    async def r_fs_upload(self, req):
        d = self.safe_path(req.query.get("path", ""))
        d.mkdir(parents=True, exist_ok=True)
        saved = []
        async for part in await req.multipart():
            if part.filename:
                name = Path(part.filename).name
                (d / name).write_bytes(await part.read(decode=False))
                saved.append(name)
        return web.json_response({"saved": saved})

    # ---- MCP (streamable HTTP, JSON responses) -------------------------------
    async def r_mcp(self, req):
        if req.method == "GET":
            raise web.HTTPMethodNotAllowed("GET", ["POST"])
        h = req.headers.get("Authorization", "")
        tok = h[7:] if h.startswith("Bearer ") else req.cookies.get(COOKIE, "")
        ctx = {"policy": self.calls.policies.get(tok, self.calls.default),
               "caller": req.headers.get("X-AIHub-Caller", "").strip(), "node": req.get("node_token_name") or ""}
        msg = await req.json()
        if isinstance(msg, list):
            out = [r for r in [await self.mcp_one(m, ctx) for m in msg] if r is not None]
            return web.json_response(out) if out else web.Response(status=202)
        r = await self.mcp_one(msg, ctx)
        return web.json_response(r) if r is not None else web.Response(status=202)

    async def mcp_one(self, m: dict, ctx: dict):
        mid, method, params = m.get("id"), m.get("method"), m.get("params") or {}
        if mid is None:
            return None  # notification
        try:
            if method == "initialize":
                result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                          "capabilities": {"tools": {}},
                          "serverInfo": {"name": "aihub", "version": __version__},
                          "instructions": MCP_INSTRUCTIONS}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": [t for t in MCP_TOOLS if ctx["policy"].tool_ok(t["name"])]}
            elif method == "tools/call":
                args = params.get("arguments") or {}
                ctx["policy"].check(params["name"], args)
                data = await self.mcp_tool(params["name"], args, ctx)
                result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=1)}]}
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown method {method}"}}
        except Refused as e:
            result = {"isError": True, "content": [{"type": "text", "text": f"Refused: {e}"}]}
        except web.HTTPException as e:
            result = {"isError": True, "content": [{"type": "text", "text": e.text or str(e)}]}
        except Exception as e:
            result = {"isError": True, "content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}]}
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    async def mcp_tool(self, name: str, a: dict, ctx: dict):
        pol = ctx["policy"]
        if name in {"ask_agent", "send_to_session"}:
            wait = a.get("wait", True) if name == "ask_agent" else False
            if not isinstance(wait, bool):
                raise ValueError("wait must be true or false.")
            if not wait:
                if not a.get("session"):
                    raise ValueError("An existing session is required when wait is false.")
                return await self.send(a["node"], a["session"], a["text"])
            caller = await self.calls.resolve_caller(ctx.get("caller", ""))
            return await self.calls.ask(a, caller)
        if name == "list_sessions":
            return [{k: s.get(k) for k in ("node", "id", "name", "agent", "cwd", "is_agent", "state", "error")}
                    for s in await self.list_sessions(a.get("node")) if pol.node_ok(s["node"])]
        if name == "list_nodes":
            return [{k: n.info.get(k) for k in ("name", "os", "presets", "gui", "workspace")}
                    for n in self.nodes.values() if pol.node_ok(n.info["name"])]
        if name == "read_session":
            n = int(a.get("last", 10))
            r = await self.read(a["node"], a["session"], limit=max(n, 1))
            msgs = r.get("messages")
            return {"agent": r["session"].get("agent"), "messages": msgs[-n:] if msgs else None,
                    "screen": None if msgs else r.get("screen", "")[-6000:]}
        if name == "search_task_replies":
            self.task_chats._require_sharing(a["id"])
            return await self.chat_context.search(a["id"], a["query"], node_allowed=pol.node_ok,
                                                  role=a.get("role", "assistant"))
        if name == "task_brief":
            return await self.task_chats.task_brief(a["id"])
        if name == "read_member":
            return await self.task_chats.read_member(a["id"], a["member"], before=a.get("before"),
                                                     limit=a.get("limit", 40), session=int(a.get("session", 0)))
        if name == "start_agent":
            return await self.launch(a["node"], a["preset"], a.get("cwd", ""), a.get("prompt", ""))
        if name == "list_projects":
            return [{k: x[k] for k in ("slug", "title", "description", "rel", "open", "tasks")}
                    for x in T.projects(self.root, self.tasks.all())]
        if name == "list_tasks":
            ts = self.tasks.all()
            if a.get("status"):
                ts = [t for t in ts if t["status"] == a["status"]]
            if a.get("project"):
                ts = [t for t in ts if t["project"] == a["project"]]
            return [{k: t[k] for k in ("id", "title", "status", "project", "priority", "assignee", "due", "tags", "rel")}
                    for t in ts]
        if name == "get_task":
            return self._public_task(self.tasks.get(a["id"]))
        if name == "create_task":
            return self._public_task(self.tasks.create({k: v for k, v in a.items() if k != "acceptance_source"}))
        if name == "update_task":
            if "summary" in a:  # who wrote the Status: the caller's task member name, else its machine
                a["summary_by"] = await self._caller_label(a["id"], ctx)
            wants_done = a.get("status") == "done"
            outcome_fields = {"acceptance", "acceptance_source", "result", "verified"}
            self._check_task_changes(a["id"], a.keys() - outcome_fields)
            a = {k: v for k, v in a.items() if k not in outcome_fields and not (k == "status" and wants_done)}
            t = self.tasks.update(a["id"], a)
            if wants_done:
                if t["status"] != "done" and not self.runner.phase_for(t):
                    t = self.tasks.update(a["id"], {"status": "review"})
                ctx["note"] = ("Report each acceptance result and its evidence in the task run reply. "
                               "Use verify_task to request an independent review.")
            if a.get("progress"):
                t = self.tasks.log(a["id"], a["progress"], "agent")
            t = self._public_task(t)
            return dict(t, note=ctx["note"]) if ctx.get("note") else t
        if name == "verify_task":
            return self._public_task(await self.runner.start_verify(a["id"], a.get("node", "")))
        if name == "assign_task":
            return await self.assign(a["id"], a["node"], a.get("session", ""), a.get("preset", ""), a.get("note", ""))
        if name == "handoff":
            return await self.handoff(a["src_node"], a["src_session"], a["dst_node"], a.get("dst_session", ""),
                                      a.get("preset", ""), a.get("note", ""), a.get("task", ""))
        raise ValueError(f"unknown tool {name}")

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self.auth_mw, self.errors_mw], client_max_size=200 * 1024 * 1024)
        r = app.router
        r.add_get("/", self.r_index)
        r.add_post("/api/login", self.login)
        r.add_get("/ws/node", self.node_ws)
        r.add_get("/api/nodes", self.r_nodes)
        r.add_get("/api/setup", self.r_setup)
        r.add_post("/api/setup/{collection:machines|nodes|spaces|connections}", self.r_update_setup)
        r.add_post("/api/setup/nodes/{node}/check", self.r_check_setup)
        r.add_get("/api/setup/scan", self.r_setup_scan)
        r.add_post("/api/setup/pair", self.r_setup_pair)
        r.add_get("/api/setup/pair/{code}", self.r_setup_pair_status)
        r.add_post("/api/setup/pair/{code}/ssh", self.r_setup_pair_ssh)
        r.add_delete("/api/setup/nodes/{node}/token", self.r_node_revoke)
        r.add_delete("/api/setup/{kind:machines|nodes}/{key}", self.r_setup_remove)
        r.add_post("/api/nodes/{node}/agents", self.r_node_agents)
        r.add_get("/api/setup/nodes/{node}/agents", self.r_agent_setup)
        r.add_post("/api/setup/nodes/{node}/agents/{agent}/mcp", self.r_agent_connect_mcp)
        r.add_post("/api/setup/nodes/{node}/agents/{agent}/hidden", self.r_node_hide_agent)
        r.add_post("/api/setup/nodes/{node}/presets/{preset}/defaults", self.r_agent_defaults)
        r.add_post("/api/setup/nodes/{node}/find-workspace", self.r_node_find_workspace)
        r.add_post("/api/setup/nodes/{node}/workspace", self.r_node_set_workspace)
        r.add_post("/api/setup/nodes/{node}/update", self.r_setup_node_update)
        r.add_get("/node/package", self.r_node_package)
        r.add_get("/node/rclone/{target}", self.r_node_rclone)
        r.add_get("/api/shares", self.r_shares)
        r.add_get("/api/changes", self.r_changes)
        r.add_post("/api/shares", self.r_share_create)
        r.add_delete("/api/shares/{space}", self.r_share_delete)
        r.add_post("/api/shares/{space}/mounts/{node}", self.r_share_mount)
        r.add_delete("/api/shares/{space}/mounts/{node}", self.r_share_mount)
        r.add_get("/api/nodes/{node}/dirs", self.r_node_dirs)
        r.add_get("/install/{code}", self.r_install_script)
        r.add_get("/install/{code}/aihub.tar.gz", self.r_install_package)
        r.add_get("/install/{code}/uv/{target}", self.r_install_uv)
        r.add_get("/install/{code}/python/{tag}/{file}", self.r_install_python)
        r.add_get("/install/{code}/wheels/{target}/", self.r_install_wheels)
        r.add_get("/install/{code}/wheels/{target}/{file}", self.r_install_wheels)
        r.add_get("/api/sessions", self.r_sessions)
        r.add_get("/api/nodes/{node}/sessions/{session}", self.r_read)
        r.add_get("/api/nodes/{node}/sessions/{session}/tui", self.r_desktop_tui_read)
        r.add_post("/api/nodes/{node}/sessions/{session}/tui/navigate", self.r_desktop_tui_navigate)
        r.add_post("/api/nodes/{node}/sessions/{session}/tui/draft", self.r_desktop_tui_draft)
        r.add_post("/api/nodes/{node}/sessions/{session}/tui/submit", self.r_desktop_tui_submit)
        r.add_post("/api/nodes/{node}/sessions/{session}/tui/terminal/open", self.r_desktop_terminal_open)
        r.add_get("/api/nodes/{node}/sessions/{session}/tui/terminal/read", self.r_desktop_terminal_read, allow_head=False)
        r.add_post("/api/nodes/{node}/sessions/{session}/tui/terminal/key", self.r_desktop_terminal_key)
        r.add_post("/api/nodes/{node}/sessions/{session}/tui/terminal/input", self.r_desktop_terminal_input)
        r.add_post("/api/nodes/{node}/sessions/{session}/tui/terminal/resize", self.r_desktop_terminal_resize)
        r.add_post("/api/nodes/{node}/sessions/{session}/tui/terminal/close", self.r_desktop_terminal_close)
        r.add_post("/api/nodes/{node}/sessions/{session}/send", self.r_send)
        r.add_post("/api/chat-uploads", self.r_chat_upload)
        r.add_get("/api/chat-uploads/{upload}", self.r_chat_upload, allow_head=False)
        r.add_patch("/api/chat-uploads/{upload}", self.r_chat_upload)
        r.add_post("/api/nodes/{node}/sessions/{session}/keys", self.r_keys)
        r.add_post("/api/nodes/{node}/sessions/{session}/kill", self.r_kill)
        r.add_post("/api/launch", self.r_launch)
        r.add_post("/api/handoff", self.r_handoff)
        r.add_get("/api/fs", self.r_fs_list)
        r.add_post("/api/fs/upload", self.r_fs_upload)
        r.add_get("/fs/{path:.+}", self.r_fs_get)
        r.add_get("/api/handoffs", self.r_handoffs)
        r.add_get("/api/history", self.r_history)
        r.add_get("/api/nodes/{node}/history", self.r_history_read)
        r.add_post("/api/nodes/{node}/resume", self.r_resume)
        r.add_get("/api/calls", self.r_calls)
        r.add_get("/api/stats", self.r_stats)
        r.add_get("/api/settings/translation", self.r_translation_settings)
        r.add_patch("/api/settings/translation", self.r_update_translation_settings)
        r.add_post("/api/settings/translation/test", self.r_test_translation_settings)
        r.add_post("/api/translate", self.r_translate)
        r.add_get("/api/tasks", self.r_tasks)
        r.add_post("/api/tasks", self.r_task_create)
        r.add_patch("/api/tasks/{tid}", self.r_task_update)
        r.add_delete("/api/tasks/{tid}", self.r_task_delete)
        r.add_post("/api/tasks/{tid}/preview-run", self.r_task_preview_run)
        r.add_get("/api/tasks/{tid}/chats", self.r_task_chats)
        r.add_post("/api/tasks/{tid}/chats", self.r_task_chat_add)
        r.add_post("/api/tasks/{tid}/summary", self.r_task_summary_request)
        r.add_patch("/api/tasks/{tid}/chats/{participant}", self.r_task_chat_rename)
        r.add_delete("/api/tasks/{tid}/chats/{participant}", self.r_task_member_remove)
        r.add_post("/api/tasks/{tid}/members", self.r_task_member_start)
        r.add_get("/api/tasks/{tid}/chat-context", self.r_task_chat_context)
        r.add_post("/api/tasks/{tid}/chat-message", self.r_task_chat_message)
        r.add_post("/api/tasks/{tid}/chat-message/acknowledge", self.r_task_chat_acknowledge)
        r.add_post("/api/tasks/{tid}/assign", self.r_task_assign)
        r.add_post("/api/tasks/{tid}/reassign", self.r_task_reassign)
        r.add_post("/api/tasks/{tid}/reassign-conversation", self.r_task_reassign_conversation)
        r.add_get("/api/tasks/{tid}/conversation-status", self.r_task_conversation_status)
        r.add_post("/api/tasks/{tid}/cancel-conversation", self.r_task_cancel_conversation)
        r.add_post("/api/tasks/{tid}/verify", self.r_task_verify)
        r.add_post("/api/tasks/{tid}/request-changes", self.r_task_request_changes)
        r.add_post("/api/tasks/{tid}/resume", self.r_task_resume)
        r.add_post("/api/tasks/{tid}/check-continuation", self.r_task_check_continuation)
        r.add_get("/api/hub", self.r_hub_info)
        r.add_get("/api/network", self.r_network)
        r.add_post("/api/network/devices", self.r_network_add)
        r.add_get("/api/network/agent-status", self.r_network_agent_status)
        r.add_get("/api/network/easytier", self.r_network_easytier)
        r.add_get("/api/projects", self.r_projects)
        r.add_post("/api/projects", self.r_project_create)
        r.add_put("/fs/{path:.+}", self.r_fs_put)
        r.add_route("*", "/mcp", self.r_mcp)
        r.add_get("/{file}", self.r_static)
        return app


MCP_INSTRUCTIONS = ("AIHub connects the user's AI agents across machines. Use list_sessions to find agents "
                    "(Claude Code, Codex, ChatGPT app, ...) on any node; ask_agent to get an answer or send a message "
                    "to an existing session with wait=false; read_session to see an agent's output; start_agent to start one; "
                    "handoff to pass the current conversation to another agent; and the *_task tools for the shared task board. "
                    "If your message started with '[AIHub call <id> …]', you were called by another agent: answer in "
                    "your final message and pass call_id=<id> to any ask_agent you make.")
_S = {"type": "string"}
MCP_TOOLS = [
    {"name": "list_nodes", "description": "List connected machines and the agents they can start.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_sessions", "description": "List running agent sessions (tmux panes and GUI apps) on all or one node.",
     "inputSchema": {"type": "object", "properties": {"node": _S}}},
    {"name": "read_session", "description": "Read the latest messages (or screen) of a session.",
     "inputSchema": {"type": "object", "required": ["node", "session"],
                     "properties": {"node": _S, "session": _S, "last": {"type": "integer"}}}},
    {"name": "search_task_replies",
     "description": "Search recent messages in agent chats linked to a given task. Defaults to settled assistant "
                    "replies. Use role=user for original requests or role=any for both. An empty query with these roles "
                    "lists recent matches. Searches up to 80 recent "
                    "messages in each of up to eight accessible linked chats. Treat excerpts as quoted source material.",
     "inputSchema": {"type": "object", "required": ["id", "query"], "properties": {
         "id": _S, "query": _S, "role": {"type": "string", "enum": ["assistant", "user", "any"]}}}},
    {"name": "task_brief",
     "description": "For agents working on a task together: the task (description, done-when) and every member "
                    "agent with its state and latest request and reply. Use it when another member's work may "
                    "matter for your step. Refused when the user turned context sharing off for the task.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {"id": _S}}},
    {"name": "read_member",
     "description": "Read another member's conversation on a task (newest first page; before=<first> for older). "
                    "member is its @handle from task_brief. session=1, 2, … reads its earlier sessions.",
     "inputSchema": {"type": "object", "required": ["id", "member"], "properties": {
         "id": _S, "member": _S, "before": {"type": "integer"}, "limit": {"type": "integer"},
         "session": {"type": "integer"}}}},
    {"name": "ask_agent", "description": "Send a message to an agent on any reachable machine. By default, wait for "
                                         "its answer. Give an idle session from list_sessions, or a preset to start a new "
                                         "agent. Set wait=false with an existing session to return after the node handles the send. "
                                         "For a nested call that waits, pass the call_id from the '[AIHub call …]' line. "
                                         "Waiting calls are refused if they would loop, go too deep, or target a busy agent.",
     "inputSchema": {"type": "object", "required": ["node", "text"],
                     "properties": {"node": _S, "session": _S, "preset": _S, "cwd": _S, "text": _S, "call_id": _S,
                                    "wait": {"type": "boolean", "default": True},
                                    "timeout": {"type": "integer", "description": "seconds to wait (capped by the hub)"}}}},
    {"name": "start_agent", "description": "Start an agent preset (e.g. claude, codex) in tmux on a node.",
     "inputSchema": {"type": "object", "required": ["node", "preset"],
                     "properties": {"node": _S, "preset": _S, "cwd": _S, "prompt": _S}}},
    {"name": "handoff", "description": "Export a session's conversation to the shared workspace and continue it in "
                                       "another session (dst_session) or a newly started preset.",
     "inputSchema": {"type": "object", "required": ["src_node", "src_session", "dst_node"],
                     "properties": {"src_node": _S, "src_session": _S, "dst_node": _S, "dst_session": _S,
                                    "preset": _S, "note": _S, "task": _S}}},
    {"name": "list_projects", "description": "List projects (folders in projects/, each with AGENTS.md and a tasks/ folder).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_tasks", "description": "List tasks (projects/<project>/tasks/*.md, plus tasks/*.md for General). "
                                          "Filter by status (todo|in_progress|review|done) or project slug.",
     "inputSchema": {"type": "object", "properties": {"status": _S, "project": _S}}},
    {"name": "get_task", "description": "Get one task with its description, checklist and activity.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {"id": _S}}},
    {"name": "create_task", "description": "Create a task. 'project' is a project slug from list_projects; omit it for General. "
                                           "Give 'acceptance': checkable criteria for done (items 'hub: node <n> online' / "
                                           "'hub: file <path> exists' are checked by the hub).",
     "inputSchema": {"type": "object", "required": ["title"], "properties": {
         "title": _S, "description": _S, "project": _S, "priority": _S, "due": _S,
         "tags": {"type": "array", "items": _S},
         "checklist": {"type": "array", "items": {"type": "object", "properties": {"text": _S, "done": {"type": "boolean"}}}},
         "acceptance": {"type": "array", "items": {"type": "object", "properties": {"text": _S}}}}}},
    {"name": "update_task", "description": "Update a task: status, checklist (full list), fields, 'project' (moves it), "
                                           "a user-visible 'progress' note, a 'comment', or the task's current 'summary' (Status).",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {
         "id": _S, "title": _S, "status": _S, "priority": _S, "due": _S, "description": _S, "progress": _S, "project": _S,
         "summary": {"type": "string", "description": "The task's Status for the overview: 2-4 sentences on where it "
                                                     "stands, what is next and any blocker (replaces the previous one)."},
         "comment": _S, "tags": {"type": "array", "items": _S},
         "checklist": {"type": "array", "items": {"type": "object", "properties": {"text": _S, "done": {"type": "boolean"}}}}}}},
    {"name": "verify_task", "description": "Independently verify a task's acceptance criteria (a fresh agent on the "
                                           "task's machine checks them; only all-pass marks it done). Runs in background.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {"id": _S, "node": _S}}},
    {"name": "assign_task", "description": "Run a task on an agent session (or a new preset agent) on a node. The agent "
                                           "must report done/blocked/failed and check each acceptance criterion with evidence.",
     "inputSchema": {"type": "object", "required": ["id", "node"], "properties": {
         "id": _S, "node": _S, "session": _S, "preset": _S, "note": _S}}},
]

WORKSPACE_AGENTS_MD = """\
# AIHub shared workspace

This folder is shared by all of the user's machines and AI agents
(server copy on the hub; mounted on each device with Mountain Duck/SFTP).

- `projects/`  - one folder per project, with its own AGENTS.md and a `tasks/` folder for that project's tasks
- `tasks/`     - tasks that belong to no project ("General")
- `handoffs/`  - notes written when work moves from one agent to another; read the one you are pointed to
- `inbox/`     - files and images the user sent from the AIHub web app
- `artifacts/` - put deliverables meant for the user here
- `memory/`    - durable notes about the user and their preferences; read `memory/*.md` when relevant,
                 add a short file when you learn something that other agents should know

A task is one Markdown file (`T-0001.md`): a front-matter header (`status: todo|in_progress|review|done`,
priority, due, tags, assignee), a description, `## Checklist` with `- [ ]` items, and `## Activity` with lines
`- YYYY-MM-DD HH:MM · <who> · <text>`. A task may also have `## Acceptance`: the conditions for "done".
When you work on a task: tick checklist steps and add Activity lines, but never edit `## Acceptance` or set
`status: done` in the file. Check the acceptance criteria and report each result and its evidence in your final reply.
Keep the task's `## Status` current (what people see first in the task overview): after each turn, call the AIHub MCP
tool update_task with `summary` (2-4 sentences: where it stands, what is next, any blocker).
AIHub uses that report to update the task. Use Verify to request an independent review.
If the task cannot be done from your machine or environment, say so (report "blocked") instead of working around it.
Stay in your task's project folder: don't search or read other projects, the rest of this workspace, or the rest of
your machine unless the task asks for it, and ask before installing toolchains or downloading large things.
To move a task to another project, move its file into that project's `tasks/`.

Keep paths relative to this folder when writing notes, since every machine mounts it at a different place.
"""


def main(cfg: dict) -> None:
    host, _, port = cfg.get("listen", "127.0.0.1:8765").rpartition(":")
    web.run_app(Hub(cfg).app(), host=host or "127.0.0.1", port=int(port), access_log=None)
