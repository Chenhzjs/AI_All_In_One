"""Shared artifacts keep one complete file, including after failures or simultaneous uploads."""
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aihub.artifact_versions import replace_artifact
from aihub.hub import Hub


@unittest.skipUnless(os.name == "posix", "Local POSIX hub")
class UploadRoute(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hub = Hub.__new__(Hub)
        self.hub.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.hub.changed = Mock()

    async def upload(self, files, path="artifacts/sample", target=None, confirm=None):
        async def parts():
            for name, payload in files:
                yield SimpleNamespace(filename=name, read=AsyncMock(return_value=payload))
        query = {"path": path}
        if target is not None:
            query["replace"] = target
        if confirm is not None:
            query["confirm"] = confirm
        req = SimpleNamespace(query=query, multipart=AsyncMock(return_value=parts()))
        response = await self.hub.r_fs_upload(req)
        self.status = response.status
        return json.loads(response.body)

    async def test_replace_retains_original_name_and_link(self):
        file = self.hub.root / "artifacts/sample/报告.pdf"
        self.assertEqual((await self.upload([(file.name, b"old")]))["replaced"], [])
        conflict = await self.upload([(file.name, b"new")])
        self.assertEqual(self.status, 409)
        self.assertEqual(conflict["upload"]["conflicts"], [file.name])
        self.assertEqual(file.read_bytes(), b"old")
        self.assertEqual((await self.upload([(file.name, b"new")], confirm=conflict["upload"]["stamp"]))["replaced"], [file.name])
        self.assertEqual(file.read_bytes(), b"new")
        reply = await self.upload([("draft-v3.PDF", b"latest")], target=file.name)
        self.assertEqual(reply, dict(saved=[file.name], replaced=[file.name]))
        self.assertEqual(file.read_bytes(), b"latest")
        self.assertEqual(list(file.parent.iterdir()), [file])
        self.assertEqual(self.hub.changed.call_count, 3)

    async def test_invalid_batch_never_writes_or_overwrites(self):
        file = self.hub.root / "artifacts/sample/demo.txt"
        await self.upload([(file.name, b"before")])
        for bad in (".hidden", "nested/file", "demo.txt", "DEMO.txt"):
            with self.assertRaises(ValueError):
                await self.upload([(file.name, b"after"), ("another", b"new"), (bad, b"bad")])
            self.assertEqual(list(file.parent.iterdir()), [file])
            self.assertEqual(file.read_bytes(), b"before")
        self.hub.changed.assert_called_once()

    async def test_confirmation_expires_if_source_changes(self):
        file = self.hub.root / "artifacts/sample/demo.txt"
        await self.upload([(file.name, b"before")])
        batch = [("new", b"new"), (file.name, b"after")]
        conflict = await self.upload(batch)
        file.write_bytes(b"concurrent")
        await self.upload(batch, confirm=conflict["upload"]["stamp"])
        self.assertEqual(self.status, 409)
        self.assertEqual(file.read_bytes(), b"concurrent")
        self.assertFalse((file.parent / "new").exists())

    async def test_partial_failure_reports_and_refreshes_successes(self):
        def publish(root, rel, content, **kwargs):
            if rel.endswith("second"):
                raise OSError()
            return replace_artifact(root, rel, content, **kwargs)
        with patch("aihub.hub.replace_artifact", publish):
            result = await self.upload([("first", b"1"), ("second", b"2"), ("third", b"3")])
        self.assertEqual(self.status, 207)
        self.assertEqual(result, {"saved": ["first", "third"], "replaced": [], "failed": ["second"]})
        self.hub.changed.assert_called_once()

    async def test_invalid_replacement_does_not_write(self):
        file = self.hub.root / "artifacts/sample/file.zip"
        await self.upload([(file.name, b"old")])
        new = [("new.zip", b"update")]
        for parts in ([], new * 2, [("file.txt", b"changed")]):
            with self.assertRaises(ValueError):
                await self.upload(parts, target=file.name)
        for target in ("missing.zip", "../file.zip", "", "sub/file.zip"):
            with self.assertRaises(ValueError):
                await self.upload(new, target=target)
        with self.assertRaises(ValueError):
            await self.upload(new, path="projects/example", target=file.name)
        self.assertEqual(file.read_bytes(), b"old")
        self.assertEqual(list(file.parent.iterdir()), [file])
        self.hub.changed.assert_called_once()


@unittest.skipUnless(os.name == "posix", "Local POSIX hub")
class ArtifactUploads(unittest.TestCase):
    def setUp(self):
        space = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = space / "workspace"
        self.root.mkdir()
        self.rel = "artifacts/demo/样例.zip"
        self.file = self.root / self.rel

    def test_replaces_in_place_with_no_backups_or_metadata(self):
        self.assertFalse(replace_artifact(self.root, self.rel, bytearray(b"first")))
        self.file.chmod(0o640)
        with self.file.open("rb") as reader:
            self.assertTrue(replace_artifact(self.root, self.rel, b"two", require_existing=True))
            self.assertEqual(reader.read(), b"first")
        self.assertEqual(self.file.read_bytes(), b"two")
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o640)
        self.assertTrue(replace_artifact(self.root, self.rel, b"two"))
        self.assertEqual([f for f in self.root.parent.rglob("*") if f.is_file()], [self.file])

    def test_bad_paths_and_missing_targets_do_not_create_files(self):
        for bad in (None, "", "artifacts", "artifacts/", "artifacts//x", "/artifacts/x", "artifacts/../x",
                    "artifacts/.hidden/x", "artifacts/a\\b", "artifacts/x\n", "projects/demo/x"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                replace_artifact(self.root, bad, b"data")
        with self.assertRaises(ValueError):
            replace_artifact(self.root, self.rel, b"data", require_existing=True)
        self.assertFalse(list(self.root.iterdir()))

    def test_no_symlinks_hardlinks_or_special_files(self):
        other = self.root.parent / "outside"
        other.write_bytes(b"original")
        folder = self.root / "artifacts"
        folder.mkdir()
        (folder / "alias").symlink_to(other.parent, target_is_directory=True)
        (folder / "symlink").symlink_to(other)
        (folder / "hardlink").hardlink_to(other)
        os.mkfifo(folder / "pipe")
        for name in ("alias/outside", "symlink", "hardlink", "pipe"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                replace_artifact(self.root, "artifacts/" + name, b"replacement")
        self.assertEqual(other.read_bytes(), b"original")

    def test_failure_leaves_previous_file_and_cleans_up(self):
        replace_artifact(self.root, self.rel, b"old")
        for operation in ("fsync", "replace"):
            with patch("os." + operation, side_effect=OSError()), self.assertRaises(ValueError):
                replace_artifact(self.root, self.rel, b"new")
            self.assertEqual(self.file.read_bytes(), b"old")
            self.assertEqual(list(self.file.parent.iterdir()), [self.file])

    def test_simultaneous_uploads_publish_one_complete_file(self):
        choices = [bytes([i]) * 65536 for i in range(5)]
        with ThreadPoolExecutor(max_workers=5) as pool:
            outcomes = list(pool.map(lambda body: replace_artifact(self.root, self.rel, body), choices))
        self.assertEqual(outcomes.count(False), 1)
        self.assertIn(self.file.read_bytes(), choices)
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])
