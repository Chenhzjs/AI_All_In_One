"""Inventory and incremental work for AIHub Setup."""
from __future__ import annotations

import hashlib
import json
import os
import re
from copy import deepcopy
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit

from .tasks import Store, create_project, now

PROJECT = "aihub-setup"
SETUP_GUIDE = """Connect machines, nodes, agents and shared workspaces to AIHub.

The hub checks this project's setup tasks automatically. Leave their acceptance criteria and status to the hub.
When setting up task integration, verify each selected CLI can sign in, then connect AIHub in Setup → Configure.
On the single-Mac service use Codex and Gemini (Antigravity, agy). Check both MCP tool counts and inspect
the running client's MCP status. Confirm update_task, task_brief, list_linked_chats, read_linked_chat and
search_codex_history are available. A setup probe checks the configuration, not existing CLI processes.
Only terminals known to need the new configuration offer Reload MCP. If offered, save drafts and wait until idle.
Use a disposable task to test writes. Never expose credentials or copy
history into the setup report. If a check fails, identify the client and failed step before reporting readiness."""
DEFAULT_SPACE = "default"
PLATFORMS = {"windows", "wsl", "linux", "macos", "other"}
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")


def _text(data: dict, field: str, *, required: bool = True, limit: int = 100) -> str:
    value = data.get(field, "") if isinstance(data, dict) else None
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValueError(f"Invalid {field.replace('_', ' ')}")
    value = value.strip()
    if required and not value:
        raise ValueError(f"Enter a {field.replace('_', ' ')}")
    return value


def _platform(data: dict) -> str:
    platform = _text(data, "platform").lower()
    if platform not in PLATFORMS:
        raise ValueError("Choose Windows, WSL, Linux, macOS or Other")
    return platform


def _digest(parts: tuple) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or _digest((name,))[:12]


def _path(data: dict, field: str, *, required: bool = False) -> str:
    path = _text(data, field, required=required, limit=2048)
    if path and not (PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute()):
        raise ValueError(f"{field.replace('_', ' ').capitalize()} must be an absolute path")
    return path


def _location(data: dict) -> str:
    location = _text(data, "location", limit=2048)
    try:
        url = urlsplit(location)
        valid = (
            url.scheme == "sftp" and url.hostname and url.path.startswith("/")
            and url.username is None and url.password is None and not url.query and not url.fragment
            and not any(c.isspace() or c == "\\" for c in url.netloc)
            and (url.port is None or url.port > 0)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Use an SFTP URL with an absolute folder path and no credentials")
    return location


def _lookup(items: dict, key: str, label: str) -> dict:
    if not isinstance(key, str) or key not in items:
        raise ValueError(f"Unknown {label}")
    return items[key]


class SetupRegistry:
    """Store setup selections separately from live node state and Markdown tasks."""

    def __init__(self, root: Path, tasks: Store, hub_name: str):
        self.root = root
        self.tasks = tasks
        self.hub_name = hub_name
        self.project = root / "projects" / PROJECT
        self.path = self.project / ".onboarding.json"

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {key: {} for key in ("machines", "nodes", "spaces", "connections", "checks")}

    def _save(self, state: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def _ensure_project(self) -> None:
        if not self.project.is_dir():
            create_project(self.root, "AIHub Setup", SETUP_GUIDE)

    def _spaces(self, state: dict) -> dict:
        default = {
            "id": DEFAULT_SPACE, "name": "Hub workspace", "owner_machine_id": "",
            "location": str(self.root), "is_default": True, "hub": self.hub_name,
        }
        return {DEFAULT_SPACE: default, **state["spaces"]}

    def snapshot(self) -> dict:
        state = self._load()
        return {
            "project": PROJECT,
            "machines": [self._public_machine(state, machine) for machine in state["machines"].values()],
            "nodes": list(state["nodes"].values()),
            "spaces": list(self._spaces(state).values()),
            "connections": list(state["connections"].values()),
            "checks": list(state["checks"].values()),
        }

    def get_node(self, name: str) -> dict:
        return _lookup(self._load()["nodes"], name, "node")

    def get_space(self, space_id: str) -> dict:
        return _lookup(self._spaces(self._load()), space_id, "shared space")

    def get_connection(self, machine_id: str, space_id: str) -> dict:
        return _lookup(self._load()["connections"], f"{machine_id}/{space_id}", "workspace connection")

    @staticmethod
    def _public_machine(state: dict, machine: dict) -> dict:
        default_mount = state["connections"][f"{machine['id']}/{DEFAULT_SPACE}"]
        return {**machine, "workspace": default_mount["local_path"]}

    def _task(self, kind: str, identity: tuple, title: str, description: str, criteria: tuple,
              *, baseline: bool = False) -> str:
        key = f"{kind}-{_digest(identity)}"
        for task in self.tasks.all():
            if task.get("setup_key") == key:
                return task["id"]
        if baseline:
            return ""
        return self.tasks.create({
            "project": PROJECT,
            "title": title,
            "tags": ["Setup", kind.capitalize()],
            "description": description,
            "acceptance": [{"text": criterion} for criterion in criteria],
        }, setup_key=key)["id"]

    def migrate_tasks(self) -> int:
        """Turn setup tasks from before checking-only setup into the current form (once; idempotent).

        Machine / shared-space / per-agent tasks are removed; a node task keeps its id and gets `hub:` checks.
        """
        if not self.path.exists():
            return 0
        state = self._load()
        changed = 0
        for task in self.tasks.all():
            key = task.get("setup_key") or ""
            if not key or all(a["text"].startswith("hub:") for a in task["acceptance"]):
                continue
            if key.startswith("node-"):
                node = next((n for n in state["nodes"].values() if n.get("task_id") == task["id"]), None)
                if node is None:
                    continue
                name = node["name"]
                checks = [f"hub: node {name} online", f"hub: node {name} workspace mounted"]
                checks += [f"hub: node {name} agent {a['name']}" for a in node["agents"] if a["kind"] == "tmux"]
                self.tasks.update(task["id"], {
                    "title": f"Set up {name}", "status": "todo",
                    "description": f"Checks for the AIHub node `{name}`. AIHub ticks them itself; nothing for an agent to do.",
                    "acceptance": [{"text": c} for c in checks]})
            else:
                self.tasks.delete(task["id"])
                for group in ("machines", "connections", "nodes"):
                    for item in state[group].values():
                        if item.get("task_id") == task["id"]:
                            item["task_id"] = ""
                        for agent in item.get("agents", []):
                            if agent.get("task_id") == task["id"]:
                                agent["task_id"] = ""
            changed += 1
        if changed:
            self._save(state)
        return changed

    def agent_defaults(self, node: str) -> dict:
        """Per-preset model, effort and optional Fast overrides for new sessions."""
        return dict(self._load()["nodes"].get(node, {}).get("agent_defaults") or {})

    def set_agent_defaults(self, node: str, preset: str, model: str, effort: str, fast: bool | None = None) -> dict:
        state = self._load()
        entry = _lookup(state["nodes"], node, "node")
        defaults = entry.setdefault("agent_defaults", {})
        if model or effort or fast is not None:
            defaults[preset] = {"model": model, "effort": effort}
            if fast is not None:
                defaults[preset]["fast"] = fast
        else:
            defaults.pop(preset, None)
        self._save(state)
        return dict(defaults)

    def _drop_task(self, task_id: str) -> None:
        if task_id:
            try:
                self.tasks.delete(task_id)
            except FileNotFoundError:
                pass

    def remove_node(self, name: str, online: set[str]) -> dict:
        """Forget a node (and its setup task). A connected node would register itself again, so refuse that."""
        if name in online:
            raise ValueError(f"{name} is online. Stop it (or revoke its token) first, then remove it.")
        state = self._load()
        node = _lookup(state["nodes"], name, "node")
        self._drop_task(node.get("task_id", ""))
        del state["nodes"][name]
        self._clear_checks(state, {name})
        self._save(state)
        return self.snapshot()

    def remove_machine(self, machine_id: str, online: set[str]) -> dict:
        """Forget a machine with its nodes, mounts and checks."""
        state = self._load()
        machine = _lookup(state["machines"], machine_id, "machine")
        nodes = [n for n in state["nodes"].values() if n["machine_id"] == machine_id]
        if busy := sorted(n["name"] for n in nodes if n["name"] in online):
            raise ValueError(f"{', '.join(busy)} on {machine['name']} is online. Stop it first, then remove the machine.")
        for node in nodes:
            self._drop_task(node.get("task_id", ""))
            del state["nodes"][node["name"]]
        self._clear_checks(state, {n["name"] for n in nodes})
        for key in [k for k, c in state["connections"].items() if c["machine_id"] == machine_id]:
            self._drop_task(state["connections"][key].get("task_id", ""))
            del state["connections"][key]
        self._drop_task(machine.get("task_id", ""))
        del state["machines"][machine_id]
        self._save(state)
        return self.snapshot()

    def _add_check(self, task_id: str, check: str) -> None:
        try:
            task = self.tasks.get(task_id)
        except FileNotFoundError:
            return
        if all(a["text"] != check for a in task["acceptance"]):
            self.tasks.update(task_id, {"acceptance": [*task["acceptance"], {"text": check}]})

    def _drop_check(self, task_id: str, check: str) -> None:
        try:
            task = self.tasks.get(task_id)
        except FileNotFoundError:
            return
        if any(a["text"] == check for a in task["acceptance"]):
            self.tasks.update(task_id, {"acceptance": [a for a in task["acceptance"] if a["text"] != check]})

    def _machine(self, state: dict, machine_id: str, name: str, platform: str, workspace: str,
                 *, baseline: bool = False) -> dict:
        machine = state["machines"].get(machine_id)
        if machine is None:
            task_id = ""  # machines have no task; each node's setup task carries the checks
            machine = {"id": machine_id, "name": name, "platform": platform, "task_id": task_id}
            state["machines"][machine_id] = machine
            state["connections"][f"{machine_id}/{DEFAULT_SPACE}"] = {
                "machine_id": machine_id, "space_id": DEFAULT_SPACE, "local_path": workspace, "task_id": task_id,
            }
        return machine

    def add_machine(self, data: dict) -> dict:
        name, platform, workspace = _text(data, "name"), _platform(data), _path(data, "workspace")
        if platform == "wsl":
            raise ValueError("Select the physical Windows machine and add WSL as a node")
        self._ensure_project()
        state = self._load()
        machine_id = _slug(name)
        existing = state["machines"].get(machine_id)
        if existing and (existing["name"].casefold() != name.casefold() or existing["platform"] != platform):
            raise ValueError(f"Machine ID {machine_id} is already in use")
        machine = self._machine(state, machine_id, name, platform, workspace)
        if workspace:
            self._set_mount_path(state, state["connections"][f"{machine_id}/{DEFAULT_SPACE}"], workspace)
        self._save(state)
        return self._public_machine(state, machine)

    def _node(self, state: dict, name: str, machine_id: str, platform: str, workspace: str,
              *, baseline: bool = False) -> dict:
        node = state["nodes"].get(name)
        if node is None:
            task_id = self._task("node", (name,), f"Set up {name}",
                                 f"Checks for the AIHub node `{name}`. AIHub ticks them itself; nothing for an agent to do.",
                                 (f"hub: node {name} online", f"hub: node {name} workspace mounted"),
                                 baseline=baseline)
            node = {
                "name": name, "machine_id": machine_id, "platform": platform, "workspace": workspace,
                "task_id": task_id, "agents": [], "registered": False, "configured": False,
                "reported_machine_id": "", "reported_platform": "", "reported_workspace": "",
                "tmux": False, "presets": [], "gui": [],
            }
            state["nodes"][name] = node
        return node

    def add_node(self, data: dict) -> dict:
        name, machine_id = _text(data, "name"), _text(data, "machine_id")
        platform, workspace = _platform(data), _path(data, "workspace")
        if "/" in name or "\\" in name:
            raise ValueError("Node names cannot contain slashes")
        state = self._load()
        machine = _lookup(state["machines"], machine_id, "physical machine")
        if platform == "wsl" and machine["platform"] != "windows":
            raise ValueError("Select a Windows machine for this WSL node")
        node = self._node(state, name, machine_id, platform, workspace)
        if (machine_id, platform, workspace) != (node["machine_id"], node["platform"], node["workspace"]):
            self._clear_checks(state, {name})
        node.update({"machine_id": machine_id, "platform": platform, "workspace": workspace, "configured": True})
        self._save(state)
        return node

    def add_space(self, data: dict) -> dict:
        name, owner = _text(data, "name"), _text(data, "owner_machine_id")
        location = _location(data)
        state = self._load()
        _lookup(state["machines"], owner, "owner machine")
        space_id = _slug(name)
        if len(space_id) > 64:
            space_id = f"{space_id[:51]}-{_digest((space_id,))[:12]}"
        if space_id == DEFAULT_SPACE:
            raise ValueError("Choose a name other than Default")
        space = {
            "id": space_id, "name": name, "owner_machine_id": owner,
            "location": location, "is_default": False,
        }
        existing = state["spaces"].get(space_id)
        if existing and existing != space:
            raise ValueError(f"Shared space ID {space_id} is already in use")
        state["spaces"][space_id] = space
        self._save(state)
        return space

    def connect_space(self, data: dict) -> dict:
        machine_id, space_id = _text(data, "machine_id"), _text(data, "space_id")
        local_path = _path(data, "local_path", required=True)
        state = self._load()
        _lookup(state["machines"], machine_id, "physical machine")  # both must exist
        _lookup(self._spaces(state), space_id, "shared space")
        key = f"{machine_id}/{space_id}"
        connection = state["connections"].get(key)
        if connection is None:
            connection = {"machine_id": machine_id, "space_id": space_id, "task_id": ""}
            state["connections"][key] = connection
        self._set_mount_path(state, connection, local_path)
        self._save(state)
        return connection

    def observe_node(self, hello: dict, *, baseline: bool = False) -> dict:
        name = _text(hello, "name")
        if "/" in name or "\\" in name:
            raise ValueError("Node names cannot contain slashes")
        platform = hello.get("os", "other")
        if platform == "linux" and ("microsoft" in str(hello.get("platform", "")).lower()
                                    or hello.get("windows_host_powershell")):
            platform = "wsl"
        if not isinstance(platform, str) or platform not in PLATFORMS:
            platform = "other"
        host_id = _text(hello, "host_id", required=False)
        reported_id = host_id or (name if _ID.fullmatch(name) else _slug(name))
        if not _ID.fullmatch(reported_id):
            raise ValueError("Invalid reported machine ID")
        workspace = _text(hello, "workspace", required=False, limit=2048)
        machine_name = _text(hello, "hostname", required=False) or reported_id
        self._ensure_project()
        state = self._load()
        before = deepcopy(state)
        node = state["nodes"].get(name)
        machine_id = node["machine_id"] if node else reported_id
        machine_platform = "windows" if platform == "wsl" else platform
        machine = self._machine(state, machine_id, machine_name, machine_platform,
                                workspace if platform == machine_platform else "", baseline=baseline)
        node = self._node(state, name, machine_id, platform, workspace, baseline=baseline)
        if not node["configured"]:
            node.update({"platform": platform, "workspace": workspace})
        connection = state["connections"][f"{machine_id}/{DEFAULT_SPACE}"]
        if not connection["local_path"] and platform == machine["platform"] and reported_id == machine_id:
            self._set_mount_path(state, connection, workspace)
        node.update({"reported_machine_id": reported_id, "reported_platform": platform, "reported_workspace": workspace,
                     "tmux": hello.get("tmux") is True,
                     "presets": self._profiles(hello.get("presets")), "gui": self._profiles(hello.get("gui"))})
        self._observe_agents(node, baseline)
        if node.get("task_id") and isinstance(hello.get("mcp_tools"), dict) and not baseline:
            for agent in ("codex", "agy"):
                action = self._add_check if agent in node["presets"] else self._drop_check
                action(node["task_id"], f"hub: node {name} mcp {agent}")
        node["registered"] = True
        if before["nodes"].get(name) != node:
            self._clear_checks(state, {name})
        if before != state:
            self._save(state)
        return node

    @staticmethod
    def _profiles(values) -> list[str]:
        if not isinstance(values, list):
            return []
        return sorted({v.strip() for v in values
                       if isinstance(v, str) and v.strip() and len(v) <= 100 and not any(ord(c) < 32 for c in v)})

    def _observe_agents(self, node: dict, baseline: bool) -> None:
        profiles = {"tmux": node["presets"] if node["tmux"] else (), "gui": node["gui"]}
        # Agents the node no longer offers (hidden, uninstalled, preset removed) leave the registry too.
        offered = {"tmux": node["presets"], "gui": node["gui"]}  # not tmux-gated: a missing tmux is not "removed"
        gone = [a for a in node["agents"] if a["name"] not in offered.get(a["kind"], ())]
        for agent in gone:
            if agent["kind"] == "tmux" and node.get("task_id"):
                self._drop_check(node["task_id"], f"hub: node {node['name']} agent {agent['name']}")
        node["agents"] = [a for a in node["agents"] if a not in gone]
        seen = {(agent["kind"], agent["name"]) for agent in node["agents"]}
        for kind, names in profiles.items():
            for profile in names:
                if (kind, profile) in seen:
                    continue
                if kind == "tmux" and node.get("task_id") and not baseline:
                    self._add_check(node["task_id"], f"hub: node {node['name']} agent {profile}")
                node["agents"].append({"kind": kind, "name": profile, "task_id": node.get("task_id", "")})

    def record_check(self, node_name: str, space_id: str, result: dict) -> dict:
        state = self._load()
        node = _lookup(state["nodes"], node_name, "node")
        _lookup(state["connections"], f"{node['machine_id']}/{space_id}", "workspace connection")
        record = {
            "node": node_name, "space_id": space_id, "checks": result["checks"],
            "passed": result["passed"], "checked_at": result.get("checked_at") or now(),
        }
        state["checks"][_digest((node_name, space_id))] = record
        self._save(state)
        return record

    @staticmethod
    def _clear_checks(state: dict, nodes: set[str], space_id: str = "") -> None:
        state["checks"] = {key: record for key, record in state["checks"].items()
                           if record["node"] not in nodes or (space_id and record["space_id"] != space_id)}

    def _set_mount_path(self, state: dict, connection: dict, path: str) -> None:
        if connection.get("local_path") != path:
            nodes = {node["name"] for node in state["nodes"].values() if node["machine_id"] == connection["machine_id"]}
            self._clear_checks(state, nodes, connection["space_id"])
            connection["local_path"] = path
