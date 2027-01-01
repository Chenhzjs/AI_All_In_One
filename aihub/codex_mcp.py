"""Refresh an existing managed Codex client's MCP configuration without touching its terminal."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import aiohttp

from . import tmux, transcripts


def required_tools(delegation: bool) -> set[str]:
    names = {"update_task", "task_brief", "list_linked_chats", "read_linked_chat", "search_codex_history"}
    names.update(("search_memory", "get_memory", "propose_memory", "write_memory"))
    names.update(("track_artifact", "list_tracked_artifacts"))
    if delegation:
        names.update(("read_member", "start_discussion", "read_discussion", "ask_agent", "check_delivery", "start_agent",
                      "wake_agent", "handoff", "assign_task", "verify_task"))
    return names


def _control_socket(server: int) -> Path:
    home = transcripts.codex_home()
    pid = json.loads((home / "app-server-daemon/daemon.pid").read_text())
    path = (home / "app-server-control/app-server-control.sock").resolve(strict=True)
    if (not isinstance(pid, dict) or pid.get("pid") != server or not path.is_socket()
            or path.stat().st_uid != os.getuid()):
        raise ValueError("Unexpected Codex daemon.")
    return path


async def _request(ws, seq: int, method: str, params=None) -> dict:
    call = {"id": seq, "method": method}
    if params is not None:
        call["params"] = params
    await ws.send_json(call)
    while True:
        reply = await ws.receive_json()
        if not isinstance(reply, dict) or reply.get("id") != seq or "method" in reply:
            continue
        if not isinstance(reply.get("result"), dict) or "error" in reply:
            raise ValueError("Codex did not confirm the MCP request.")
        return reply["result"]


async def _refresh(ws, thread: str, required: set[str], *, reload: bool) -> bool:
    await _request(ws, 1, "initialize", {"capabilities": {"experimentalApi": True},
                   "clientInfo": {"name": "aihub", "title": "AIHub", "version": "0.1.0"}})
    await ws.send_json({"method": "initialized"})

    async def ready(seq):
        # A global inventory can be up to date while an individual thread still has stale tools.
        result = await _request(ws, seq, "mcpServerStatus/list", {
            "threadId": thread, "serverName": "aihub", "detail": "toolsAndAuthOnly", "limit": 100})
        return any(isinstance(s, dict) and s.get("name") == "aihub" and isinstance(s.get("tools"), dict)
                   and required <= s["tools"].keys() for s in result["data"])

    if await ready(2):
        return True
    if reload:
        # Codex queues a config refresh for loaded threads. It may take effect on their next turn.
        await _request(ws, 3, "config/mcpServer/reload")
        for seq in range(4, 8):
            await asyncio.sleep(0.5)
            if await ready(seq):
                return True
    return False


async def refresh(pane: dict, meta: dict, delegation: bool, *, reload: bool = True) -> bool:
    """Clear the stale flag only after a fresh thread-scoped read and a second ownership check."""
    try:
        async with asyncio.timeout(12 if reload else 3):
            owner = await tmux.codex_server_owner(pane, meta)
            if not owner:
                raise ValueError("No verified Codex owner.")
            path = _control_socket(owner[1])
            _, thread = transcripts.conversation_parts(meta["conversation"])
            async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path))) as client:
                async with client.ws_connect("http://localhost/", max_msg_size=16 * 1024**2) as ws:
                    ready = await _refresh(ws, thread, required_tools(delegation), reload=reload)
            if ready:
                if owner != await tmux.codex_server_owner(pane, meta):
                    raise ValueError("Codex changed.")
                await tmux.run("set-option", "-pu", "-t", pane["pane"], "@aihub_mcp_missing")
            return ready
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, aiohttp.ClientError) as exc:
        raise ValueError("Could not verify Codex MCP. Your chat is still open. Check /mcp in its terminal.") from exc
