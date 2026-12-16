"""Shared spaces: a folder on one machine (its owner node) that other machines mount, chosen per machine.

The hub only keeps the list and tells nodes what to do (node `rpc_spaces_apply`): the owner shares the folder on
its VPN address with a password made for that space, the other machines mount it from there directly.
Stored in hub.spaces.json next to hub.toml (0600: it holds the passwords), never in the workspace.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import time
from pathlib import Path

PORT_BASE = 18700
WORKSPACE = "workspace"  # the hub's workspace, shared by the node next to the hub
MODES = ("mount", "sync")


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]


class Shares:
    def __init__(self, path: Path | None):
        self.path = path
        self.data = {"spaces": {}, "mounts": {}}
        if path and path.exists():
            try:
                self.data = {**self.data, **json.loads(path.read_text(encoding="utf-8"))}
            except ValueError:
                pass

    def _save(self) -> None:
        if not self.path:
            return
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    @property
    def spaces(self) -> dict:
        return self.data["spaces"]

    def get(self, sid: str) -> dict:
        if sid not in self.spaces:
            raise FileNotFoundError(f"No shared space {sid}.")
        return self.spaces[sid]

    def create(self, name: str, owner: str, path: str, sid: str = "") -> dict:
        name = name.strip()
        if not name or len(name) > 60 or any(ord(c) < 32 for c in name):
            raise ValueError("Give the space a name (up to 60 characters).")
        if not path.startswith("/") or "\n" in path:
            raise ValueError("Choose a folder on that machine.")
        sid = sid or slug(name)
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", sid or ""):
            raise ValueError("Use letters or digits in the name.")
        if sid in self.spaces:
            raise ValueError(f"A space called {name} already exists.")
        used = {s["port"] for s in self.spaces.values()}
        port = next(p for p in range(PORT_BASE, PORT_BASE + 1000) if p not in used)
        space = {"id": sid, "name": name, "owner": owner, "path": path, "port": port, "user": "aihub",
                 "password": secrets.token_urlsafe(18), "created": int(time.time())}
        self.spaces[sid] = space
        self._save()
        return space

    def remove(self, sid: str) -> list[str]:
        """Delete a space; returns the nodes that have to stop sharing / unmount it."""
        space = self.get(sid)
        nodes = [space["owner"], *self.mounters(sid)]
        del self.spaces[sid]
        self.data["mounts"] = {k: v for k, v in self.data["mounts"].items() if v["space"] != sid}
        self._save()
        return nodes

    def mounters(self, sid: str) -> list[str]:
        return [m["node"] for m in self.data["mounts"].values() if m["space"] == sid]

    def set_mount(self, sid: str, node: str, on: bool, mode: str = "mount") -> None:
        """mode "mount": live, nothing stored on that machine; "sync": a local copy kept in sync both ways."""
        space = self.get(sid)
        if node == space["owner"]:
            raise ValueError(f"{node} owns {space['name']}; it uses the folder itself.")
        if mode not in MODES:
            raise ValueError("Choose mount or sync.")
        key = f"{sid}/{node}"
        if on:
            self.data["mounts"][key] = {"space": sid, "node": node, "mode": mode}
        else:
            self.data["mounts"].pop(key, None)
        self._save()

    def remember_address(self, sid: str, address: str) -> None:
        if sid in self.spaces and address and self.spaces[sid].get("address") != address:
            self.spaces[sid]["address"] = address
            self._save()

    def owned_by(self, node: str) -> list[dict]:
        return [s for s in self.spaces.values() if s["owner"] == node]

    def desired(self, node: str, address_of) -> tuple[list[dict], list[dict], list[str]]:
        """What `node` should share and mount now. address_of(node) -> VPN address, or "" when offline.
        Returns (serve, mounts, spaces whose owner is offline)."""
        serve = [{"id": s["id"], "path": s["path"], "address": address_of(node), "port": s["port"],
                  "user": s["user"], "password": s["password"]} for s in self.owned_by(node)]
        mounts, waiting = [], []
        for m in self.data["mounts"].values():
            if m["node"] != node or m["space"] not in self.spaces:
                continue
            space = self.spaces[m["space"]]
            # The owner's last known address while it is offline: a synced copy keeps working and catches up later,
            # a mount reports the owner as unreachable instead of disappearing.
            address = address_of(space["owner"]) or space.get("address", "")
            if not address:
                waiting.append(space["id"])
                continue
            mounts.append({"id": space["id"], "name": space["name"], "url": f"http://{address}:{space['port']}",
                           "user": space["user"], "password": space["password"], "mode": m.get("mode", "mount")})
        return serve, mounts, waiting

    def public(self) -> list[dict]:
        return [{k: v for k, v in s.items() if k not in ("password", "user", "address")} | {"mounts": self.mounters(s["id"]),
                "modes": {m["node"]: m.get("mode", "mount") for m in self.data["mounts"].values() if m["space"] == s["id"]}}
                for s in sorted(self.spaces.values(), key=lambda s: (s["id"] != WORKSPACE, s["name"].lower()))]
