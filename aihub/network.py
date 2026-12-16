"""Network page: the private network (graphWAN, optionally with EasyTier) the machines and phones are on.

The hub holds no graphWAN credentials. It asks the network's onboarding service (the user's join site backend,
`network_api` in hub.toml, reachable only from the hub's machine) for the device list and for new devices:
graphWAN agent invitations for computers and EasyTier client configurations for phones.
"""
from __future__ import annotations

import re

import aiohttp

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")


class NetworkUnavailable(Exception):
    """The onboarding service failed or is not configured (shown as 502)."""


class Network:
    def __init__(self, api: str, join_url: str):
        self.api = api.rstrip("/")
        self.join_url = join_url.rstrip("/")

    @property
    def configured(self) -> bool:
        return bool(self.api)

    async def _call(self, method: str, path: str, body: dict | None = None, timeout: float = 20):
        if not self.api:
            raise NetworkUnavailable("No network service configured (network_api in hub.toml).")
        # X-Join is the join service's CSRF guard; it trusts callers on its loopback port.
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s:
                async with s.request(method, self.api + path, json=body, headers={"X-Join": "1"}) as r:
                    data = await r.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as e:
            raise NetworkUnavailable(f"The network service did not answer: {e or type(e).__name__}") from None
        if r.status == 400:
            raise ValueError(data.get("error") or "Rejected by the network service.")
        if r.status >= 300:
            raise NetworkUnavailable(data.get("error") or f"Network service error (HTTP {r.status}).")
        return data

    async def info(self) -> dict:
        out = {"configured": self.configured, "join_url": self.join_url}
        if self.configured:
            out.update(await self._call("GET", "/api/info"))
        return out

    @staticmethod
    def _name(name) -> str:
        name = str(name or "").strip()
        if not NAME_RE.match(name):
            raise ValueError("Name: 1-63 letters, digits, '.', '_' or '-', starting with a letter or digit.")
        return name

    async def add(self, kind: str, name) -> dict:
        name = self._name(name)
        if kind == "easytier":
            return await self._call("POST", "/api/easytier", {"name": name})
        if kind == "agent":
            out = await self._call("POST", "/api/agent", {"name": name})
            # Install commands download graphwan from the join site's public /dl/ when it serves builds.
            out["download_base"] = f"{self.join_url}/dl" if out.get("dist") and self.join_url else ""
            return out
        raise ValueError("kind must be easytier or agent")

    async def agent_status(self, name) -> dict:
        return await self._call("GET", "/api/agent/status?name=" + self._name(name))

    async def easytier_config(self, name) -> dict:
        return await self._call("GET", "/api/easytier/config?name=" + self._name(name))
