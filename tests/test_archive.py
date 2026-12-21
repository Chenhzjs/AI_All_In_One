"""ZIP preview uses an authenticated, read-only directory listing."""
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from aihub import archive
from aihub.chat_uploads import STAGING_NAME
from aihub.hub import Hub


class ArchivePreview(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.hub = Hub({"workspace": str(root / "workspace"), "token": "test"})
        self.path = self.hub.root / "样例 1.ZIP"

    async def listing(self, path=None):
        query = urlencode({"path": path or self.path.name})
        req = make_mocked_request("GET", "/api/fs/archive?" + query)
        return await self.hub.errors_mw(req, self.hub.r_fs_archive)

    async def test_metadata_only(self):
        with zipfile.ZipFile(self.path, "w") as z:
            z.comment = b"preview"
            z.writestr("web/", "")
            z.writestr("./web/目录.md", "readme")
            z.writestr("dist\\big.dat", b"x" * (2 * 1024 * 1024))
        stat = self.path.stat()
        with patch.object(zipfile.ZipFile, "open", side_effect=AssertionError("read a member")):
            response = await self.listing()
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(json.loads(response.body), {
            "size": stat.st_size, "mtime": stat.st_mtime, "truncated": False, "entries": [
                {"path": "web", "size": 0, "dir": True},
                {"path": "web/目录.md", "size": 6, "dir": False},
                {"path": "dist/big.dat", "size": 2 * 1024 * 1024, "dir": False},
            ]})
        self.assertFalse((self.hub.root / "web").exists())

    async def test_permissions(self):
        req = make_mocked_request("GET", "/api/fs/archive")
        route = await self.hub.app().router.resolve(req)
        self.assertEqual(route.handler, self.hub.r_fs_archive)
        with self.assertRaises(web.HTTPUnauthorized):
            await self.hub.auth_mw(req, route.handler)
        (self.hub.root / "private.zip").symlink_to(self.hub.root.parent / "elsewhere.zip")
        for path in ("private.zip", "../private.zip", STAGING_NAME + "/a.zip"):
            with self.assertRaises(web.HTTPForbidden):
                await self.listing(path)

    async def test_empty_broken_missing_and_non_zip(self):
        with zipfile.ZipFile(self.path, "w"):
            pass
        result = json.loads((await self.listing()).body)
        self.assertEqual(result["entries"], [])
        self.assertFalse(result["truncated"])
        self.path.write_bytes(b"invalid")
        self.assertEqual((await self.listing()).status, 400)
        self.assertEqual((await self.listing("AGENTS.md")).status, 400)
        self.assertEqual((await self.listing("missing.zip")).status, 404)

    async def test_skip_unsafe_or_unwieldy_paths(self):
        with zipfile.ZipFile(self.path, "w") as z:
            for name in ("../a", "web/../b", "/x", "C:\\test", "x\ny", "d/" * 33, "x" * 1025, "ok"):
                z.writestr(name, "")
        result = json.loads((await self.listing()).body)
        self.assertTrue(result["truncated"])
        self.assertEqual([i["path"] for i in result["entries"]], ["ok"])

    async def test_limit_listing_and_reject_large_central_directory(self):
        with zipfile.ZipFile(self.path, "w") as z:
            for name in ("one", "two", "three"):
                z.writestr(name, "")
        for limit, value in (("MAX_ENTRIES", 2), ("MAX_NAME_CHARS", 6)):
            with patch.object(archive, limit, value):
                result = json.loads((await self.listing()).body)
                self.assertTrue(result["truncated"])
                self.assertEqual(len(result["entries"]), 2)
        with patch.object(archive, "MAX_DIRECTORY", 100):
            response = await self.listing()
            self.assertEqual(response.status, 400)
            self.assertIn("too large", json.loads(response.body)["error"])
