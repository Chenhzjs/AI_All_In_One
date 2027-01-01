"""Web tracking, background refresh and private version downloads."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from aiohttp import web

from aihub.local_mac import MacHub


def request(**fields):
    return SimpleNamespace(json=AsyncMock(return_value=fields))


class ArtifactAPI(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.hub = MacHub(dict(workspace=str(data / "workspace"), token="web"), data)
        self.addAsyncCleanup(self.hub.artifact_review.close)
        self.api = self.hub.artifact_api
        self.rel = "projects/demo/图 1.excalidraw"
        self.file = self.hub.root / self.rel
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(b"original")

    async def test_capture_download_and_remove(self):
        result = await self.api.save(request(rel=self.rel))
        item = json.loads(result.body)["item"]
        self.assertEqual(item["revision"], 1)
        self.file.write_bytes(b"edited")
        self.hub.changed = Mock()
        await self.api.capture()
        await self.api.capture()
        self.hub.changed.assert_called_once()
        state = json.loads((await self.api.list(None)).body)
        self.assertEqual([v["revision"] for v in state["items"][0]["versions"]], [2, 1])
        ref = SimpleNamespace(match_info=dict(id=item["id"], revision="1"))
        response = await self.api.download(ref)
        self.assertEqual(response.body, b"original")
        self.assertIn("attachment;", response.headers["Content-Disposition"])
        self.assertIn("%20", response.headers["Content-Disposition"])
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(response.headers["Content-Security-Policy"], "sandbox")
        await self.api.remove(request(id=item["id"]))
        self.assertEqual(self.file.read_bytes(), b"edited")
        self.assertEqual(json.loads((await self.api.list(None)).body)["stored_bytes"], 0)
        with self.assertRaises(FileNotFoundError):
            await self.api.download(ref)

    async def test_invalid_request_and_authentication(self):
        for bad in (dict(rel=self.rel, policy=1), dict(rel=self.rel, task="test"), dict(id="1")):
            with self.assertRaises(ValueError):
                await self.api.save(request(**bad))
        with self.assertRaises(web.HTTPNotFound):
            await self.api.download(SimpleNamespace(match_info={"revision": "0"}))
        for suffix in ("", "/abc/versions/1", "/remove"):
            req = SimpleNamespace(path="/api/tracked-artifacts" + suffix, headers={}, cookies={})
            handler = AsyncMock()
            with self.assertRaises(web.HTTPUnauthorized):
                await self.hub.auth_mw(req, handler)
            handler.assert_not_awaited()
