"""Workspace preview freshness through aiohttp's GET, HEAD and Range handling."""
import asyncio
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from aihub.hub import Hub


class PreviewCache(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.hub = Hub({"workspace": str(root / "workspace"), "token": "test"})
        self.file = self.hub.root / "artifacts" / "chart.html"
        self.file.write_bytes(b"version1")
        self.url = "/fs/artifacts/chart.html"

    async def read(self, method="GET", headers=None):
        req = make_mocked_request(method, self.url, headers=headers,
                                  match_info={"path": "artifacts/chart.html"}, loop=asyncio.get_running_loop())
        req.writer.write = AsyncMock()
        response = await self.hub.r_fs_get(req)
        # Exercise the real HTTP response preparation without opening a socket.
        with patch("aiohttp.web_fileresponse.NOSENDFILE", True):
            await response.prepare(req)
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["Content-Security-Policy"], "sandbox")
        self.assertEqual(response.content_type, "text/plain")
        self.assertRegex(response.headers["X-AIHub-File-Version"], r"^[a-f0-9]{32}$")
        return response, b"".join(call.args[0] for call in req.writer.write.await_args_list)

    async def test_reused_name_size_and_timestamp(self):
        before, body = await self.read()
        self.assertEqual(body, b"version1")
        old = before.headers["X-AIHub-File-Version"]
        st = self.file.stat()
        replacement = self.file.with_suffix(".new")
        replacement.write_bytes(b"version2")
        os.utime(replacement, ns=(st.st_atime_ns, st.st_mtime_ns))
        replacement.replace(self.file)
        head, body = await self.read("HEAD")
        self.assertEqual((head.status, body), (200, b""))
        new = head.headers["X-AIHub-File-Version"]
        self.assertNotEqual(new, old)
        after, body = await self.read()
        self.assertEqual((after.headers["X-AIHub-File-Version"], body), (new, b"version2"))
        self.file.write_bytes(b"third version")
        edited, body = await self.read()
        self.assertNotEqual(edited.headers["X-AIHub-File-Version"], new)
        self.assertEqual(body, b"third version")

    async def test_range_and_conditions(self):
        head, _ = await self.read("HEAD")
        partial, body = await self.read(headers={"Range": "bytes=2-4"})
        self.assertEqual((partial.status, partial.headers["Content-Range"], body), (206, "bytes 2-4/8", b"rsi"))
        self.assertEqual(partial.headers["X-AIHub-File-Version"], head.headers["X-AIHub-File-Version"])
        unchanged, body = await self.read(headers={"If-None-Match": head.headers["ETag"]})
        self.assertEqual((unchanged.status, body), (304, b""))

    async def test_zip_listing_version_matches_file(self):
        path = "artifacts/chart.zip"
        previous = None
        for name in ("first.txt", "second.txt"):
            with zipfile.ZipFile(self.hub.root / path, "w") as archive:
                archive.writestr(name, name)
            listing = await self.hub.r_fs_archive(make_mocked_request("GET", "/api/fs/archive?path=" + path))
            head = await self.hub.r_fs_get(make_mocked_request("HEAD", "/fs/" + path, match_info={"path": path}))
            version = listing.headers["X-AIHub-File-Version"]
            self.assertEqual(version, head.headers["X-AIHub-File-Version"])
            self.assertNotEqual(previous, version)
            self.assertEqual(json.loads(listing.body)["entries"][0]["path"], name)
            previous = version

    async def test_listing_and_access(self):
        req = make_mocked_request("GET", "/api/fs?path=artifacts")
        listing = await self.hub.r_fs_list(req)
        self.assertEqual(listing.headers["Cache-Control"], "private, no-store")
        self.assertEqual(json.loads(listing.body)["items"][0]["name"], self.file.name)
        for req in (req, make_mocked_request("GET", self.url), make_mocked_request("HEAD", self.url)):
            route = await self.hub.app().router.resolve(req)
            with self.assertRaises(web.HTTPUnauthorized):
                await self.hub.auth_mw(req, route.handler)
        self.file.unlink()
        with self.assertRaises(web.HTTPNotFound):
            await self.read("HEAD")
