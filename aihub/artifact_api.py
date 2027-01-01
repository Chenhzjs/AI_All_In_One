"""Local web controls and background capture of user-selected artifacts."""
from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import quote

from aiohttp import web

_HEADERS = {"Cache-Control": "private, no-store"}
_LOG = logging.getLogger(__name__)


class ArtifactAPI:
    def __init__(self, hub):
        self.hub = hub
        self.store = hub.tracked_artifacts

    def register(self, app):
        path = "/api/tracked-artifacts"
        app.router.add_get(path, self.list)
        app.router.add_post(path, self.save)
        app.router.add_post(path + "/remove", self.remove)
        app.router.add_get(path + "/{id}/versions/{revision}", self.download)
        app.cleanup_ctx.append(self.run)

    async def capture(self):
        # A successful workspace write must not be retried because a snapshot failed.
        try:
            if await asyncio.to_thread(self.store.refresh):
                self.hub.changed()
        except (OSError, ValueError):
            _LOG.warning("Could not refresh tracked products. Retrying on the next scan.")

    async def run(self, app):
        async def watch():
            while True:
                await self.capture()
                await asyncio.sleep(15)
        worker = asyncio.create_task(watch())
        try:
            yield
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    async def list(self, req):
        return web.json_response(await asyncio.to_thread(self.store.overview), headers=_HEADERS)

    async def save(self, req):
        body = await req.json()
        if (not isinstance(body, dict) or "rel" not in body or set(body) - {"rel", "id", "title", "policy"}
                or not all(isinstance(v, str) for v in body.values())):
            raise ValueError("Choose a file, title and version policy.")
        item = await asyncio.to_thread(self.store.track, body["rel"], title=body.get("title", ""),
                                       policy=body.get("policy"), product_id=body.get("id", ""),
                                       create_only=not body.get("id"))
        return web.json_response({"item": item}, headers=_HEADERS)

    async def remove(self, req):
        body = await req.json()
        if not isinstance(body, dict) or set(body) != {"id"} or not isinstance(body["id"], str):
            raise ValueError("Choose a tracked product.")
        await asyncio.to_thread(self.store.remove, body["id"])
        return web.json_response({"ok": True}, headers=_HEADERS)

    async def download(self, req):
        revision = req.match_info["revision"]
        if not re.fullmatch("[1-9][0-9]{0,18}", revision):
            raise web.HTTPNotFound()
        name, content = await asyncio.to_thread(self.store.read_version, req.match_info["id"], int(revision))
        return web.Response(body=content, content_type="application/octet-stream", headers={
            **_HEADERS,
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
        })
