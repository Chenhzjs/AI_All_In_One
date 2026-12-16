"""Config loading. Both roles use one small TOML file (stdlib tomllib)."""
from __future__ import annotations

import os
import platform
import secrets
import socket
import tomllib
from pathlib import Path


def config_dir() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home())) / "aihub"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "aihub"


def load(path: str | None, role: str) -> dict:
    p = Path(path) if path else config_dir() / f"{role}.toml"
    if not p.exists():
        raise SystemExit(f"config not found: {p}  (run `aihub init {role}`)")
    with open(p, "rb") as f:
        cfg = tomllib.load(f)
    cfg["_path"] = str(p)
    return cfg


HUB_TEMPLATE = """\
# AIHub hub config
listen = "{listen}"          # bind only to your private network address
token = "{token}"            # shared secret for browsers, nodes and MCP clients
workspace = "{workspace}"    # shared workspace root (mounted on devices via Mountain Duck / SFTP)

{network}
# Desktop apps (ChatGPT/Claude/Codex apps through GUI2TUI, configured as [[gui]] on nodes). Off by default;
# when off, the hub ignores the nodes' desktop apps and the web app shows no desktop features.
# desktop_apps = true

# Agent-to-agent access over MCP (/mcp). Defaults shown; the main token gets this policy.
# Permissions: read (list/read agents, tasks), send (send_to_session, ask_agent), start (start agents),
#              tasks (create/update/assign tasks), handoff.
# [mcp]
# allow = ["read", "send", "start", "tasks", "handoff"]
# nodes = ["*"]            # machines MCP clients may reach (glob patterns)
# max_depth = 3            # A asks B asks C
# max_concurrent = 4       # ask_agent calls in flight
# timeout = 900            # seconds an ask_agent call may wait
#
# Extra MCP-only tokens with narrower rights (cannot use the web app or REST API):
# [[mcp.tokens]]
# name = "read-only"
# token = "generate-a-long-random-string"
# allow = ["read", "tasks"]
# nodes = ["vps"]
"""

NODE_TEMPLATE = """\
# AIHub node config
name = "{name}"
hub = "{hub}"
token = "{token}"

# Where this machine sees the hub workspace (Mountain Duck / rclone / sshfs mount).
# Used to translate paths when handing work between machines. Leave "" if not mounted.
workspace = "{workspace}"

# auto_presets = true   # also offer every known agent CLI found on PATH (claude, codex, gemini, opencode, aider, qwen)
# auto_update = false   # don't take the hub's code automatically when it is updated (default: on; Setup → Update still works)

# Agents this node can start in tmux. The key is the name shown in the web app.
[presets]
claude = "claude"
codex = "codex"
# gemini = "gemini"

# Model and effort choices offered for a preset's sessions (Claude Code: --model/--effort, Codex: -m and
# model_reasoning_effort). Defaults: claude models opus/sonnet/haiku, efforts low..max; codex efforts low..high.
# [options.claude]
# models = ["opus", "sonnet"]
# efforts = ["medium", "high", "xhigh"]

# GUI agents driven through GUI2TUI's gui2tui-agent bridge (macOS AX, Windows UIA, Linux AT-SPI).
# [gui2tui]
# bin = "gui2tui-agent"
# session = "desktop"
#
# [[gui]]
# name = "ChatGPT"      # label in the web app
# app = "ChatGPT"       # application name as GUI2TUI lists it
"""


NETWORK_ON = """\
# Network service: this machine also runs the private network's services, so the hub shows the Network page and
# links new machines to the join site. Set network = false for a plain AIHub.
network = true
# Page that puts a new machine on the private network (VPN onboarding). "Connect a machine" links to it
# for machines that are not on the subnet yet.
{join_url}
# Network page: that site's backend on this machine, which lists the network's devices and adds new ones
# (graphWAN agent invitations, EasyTier phone configs). The hub keeps no network credentials itself.
{network_api}
"""

NETWORK_OFF = """\
# Network service: off, a plain AIHub. Set network = true (with join_url and network_api) when this machine also
# runs your private network's services (join site, graphWAN controller); see `aihub init hub --network`.
network = false
"""


def _network_block(on: bool, join_url: str = "", network_api: str = "") -> str:
    if not on:
        return NETWORK_OFF
    line = lambda key, value, example: f'{key} = "{value}"' if value else f'# {key} = "{example}"'
    return NETWORK_ON.format(join_url=line("join_url", join_url, "https://join.example.com"),
                             network_api=line("network_api", network_api, "http://127.0.0.1:8781"))


def init(role: str, path: str | None, **kw) -> Path:
    p = Path(path) if path else config_dir() / f"{role}.toml"
    if p.exists():
        raise SystemExit(f"refusing to overwrite {p}")
    p.parent.mkdir(parents=True, exist_ok=True)
    if role == "hub":
        text = HUB_TEMPLATE.format(
            listen=kw.get("listen") or "127.0.0.1:8765",
            token=kw.get("token") or secrets.token_urlsafe(24),
            workspace=kw.get("workspace") or str(Path.home() / "aihub-workspace"),
            network=_network_block(bool(kw.get("network")), kw.get("join_url") or "", kw.get("network_api") or ""),
        )
    else:
        text = NODE_TEMPLATE.format(
            name=kw.get("name") or socket.gethostname().split(".")[0],
            hub=kw.get("hub") or "http://127.0.0.1:8765",
            token=kw.get("token") or "",
            workspace=(kw.get("workspace") or "").replace("\\", "\\\\"),
        )
    p.write_text(text, encoding="utf-8")
    if os.name != "nt":
        p.chmod(0o600)
    return p


def os_name() -> str:
    return {"Darwin": "macos", "Windows": "windows"}.get(platform.system(), "linux")
