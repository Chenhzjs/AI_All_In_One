"""Synthetic files only. The private version store must not modify any workspace source."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aihub import tracked_artifacts as tracked


@unittest.skipUnless(os.name == "posix", "Local Mac artifact tracking requires POSIX")
class TrackedArtifacts(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.data / "workspace"
        self.store = tracked.TrackedArtifacts(self.root, self.data)
        self.rel = "projects/demo/diagrams/架构 图.excalidraw"
        self.src = self.file(self.rel)

    def file(self, rel, data=b"v1"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_opt_in_idempotent_and_persistent(self):
        self.assertEqual(self.store.list(), [])
        self.assertFalse(self.store.refresh())
        self.assertFalse(self.store.path.exists())
        first = self.store.track(self.rel, title="架构", task="T-0001")
        self.assertEqual(first["title"], "架构")
        self.assertEqual(first["revision"], 1)
        self.assertEqual(first["project"], "demo")
        self.assertEqual(first["policy"], "auto")
        self.assertEqual(first["stored_bytes"], 2)
        self.assertFalse(first["missing"])
        self.assertFalse(first["notice"])
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)
        reloaded = tracked.TrackedArtifacts(self.root, self.data)
        before = reloaded.path.stat().st_mtime_ns
        self.assertFalse(reloaded.refresh())
        self.assertEqual(reloaded.track(self.rel), first)
        self.assertEqual(reloaded.list(), [first])
        self.assertEqual(before, reloaded.path.stat().st_mtime_ns)
        self.assertEqual(reloaded.read_version(first["id"], 1), (self.src.name, b"v1"))
        self.assertEqual(self.src.read_bytes(), b"v1")

    def test_content_revisions_not_timestamps_and_only_last_three_by_default(self):
        item = self.store.track(self.rel)
        for i in range(2, 6):
            self.src.write_bytes(f"v{i}".encode())
            self.assertTrue(self.store.refresh())
            self.assertFalse(self.store.refresh())
        self.src.write_bytes(b"v5")
        self.store.refresh()
        after = self.store.track(self.rel, title="Updated title")
        self.assertEqual(after["id"], item["id"])
        self.assertEqual(after["revision"], 5)
        self.assertEqual(after["stored_bytes"], 6)
        self.assertEqual([v["revision"] for v in after["versions"]], [5, 4, 3])
        with self.assertRaises(FileNotFoundError):
            self.store.read_version(item["id"], 2)
        self.assertEqual(self.store.read_version(item["id"], 3), (self.src.name, b"v3"))

    def test_download_cannot_resolve_source_paths_or_follow_a_storage_link(self):
        for item, revision in (("a" * 32, 1), (self.rel, 1), ("a" * 32, True), ("a" * 32, 2**63)):
            with self.assertRaisesRegex(FileNotFoundError, "Version not found"):
                self.store.read_version(item, revision)
        self.assertFalse(self.store.path.exists())
        self.store.path.symlink_to(self.src)
        with self.assertRaises(OSError):
            self.store.track(self.rel)
        with self.assertRaises(OSError):
            self.store.list()
        self.assertEqual(self.src.read_bytes(), b"v1")

    def test_manual_retention_and_stop_never_touch_source(self):
        self.src.write_bytes(b"x" * (6 * 1024 * 1024))
        first = self.store.track(self.rel)
        self.assertEqual(first["versions"], [])
        self.assertIn("5 MiB", first["notice"])
        saved = self.store.track(self.rel, policy="history")
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(saved["stored_bytes"], self.src.stat().st_size)
        disk = self.store.path.stat().st_size
        for i in range(2, 7):
            self.src.write_bytes(bytes([i]))
            saved = self.store.track(self.rel)
        self.assertEqual([v["revision"] for v in saved["versions"]], [6, 5, 4, 3, 2])
        self.assertLess(self.store.path.stat().st_size, disk)
        current = self.store.track(self.rel, policy="latest")
        self.assertEqual(current["stored_bytes"], 0)
        self.assertEqual(current["versions"], [])
        self.src.write_bytes(b"new")
        self.assertTrue(self.store.refresh())
        self.assertEqual(self.store.list()[0]["revision"], 7)
        self.assertEqual(self.store.list()[0]["versions"], [])
        self.store.remove(saved["id"])
        self.assertEqual(self.src.read_bytes(), b"new")
        self.assertEqual(self.store.list(), [])
        with self.assertRaises(FileNotFoundError):
            self.store.read_version(saved["id"], 6)

    def test_cache_full_does_not_evict_others_or_drop_older_revisions(self):
        with patch.object(tracked, "LIMIT_BYTES", 6):
            a = self.store.track(self.rel)
            self.file("artifacts/final", b"v1")
            b = self.store.track("artifacts/final")
            self.assertEqual(b["project"], "")
            self.assertEqual(self.store.overview()["stored_bytes"], 2)
            self.assertEqual(self.store.overview()["limit_bytes"], 6)
            self.file("artifacts/final", b"b2")
            self.store.refresh()
            self.src.write_bytes(b"v2")
            self.assertTrue(self.store.refresh())
            self.assertEqual(len(self.store.list()[0]["versions"]), 2)
            self.src.write_bytes(b"v3")
            full = self.store.track(self.rel)
            self.assertIn("full", full["notice"])
            self.assertEqual(full["revision"], 3)
            self.assertEqual([v["revision"] for v in full["versions"]], [2, 1])
            self.assertFalse(self.store.refresh())
            self.assertEqual(self.store.read_version(b["id"], 1), ("final", b"v1"))
            self.store.remove(b["id"])
            self.assertEqual(self.store.read_version(a["id"], 1), (self.src.name, b"v1"))
            self.assertTrue(self.store.refresh())
            self.assertEqual(self.store.read_version(a["id"], 3)[1], b"v3")
            self.assertFalse(self.store.list()[0]["notice"])

    def test_oversized_history_and_missing_source_preserve_saved_bytes(self):
        with patch.dict(tracked._POLICIES, history=(2, 5)):
            a = self.store.track(self.rel, policy="history")
            self.src.write_bytes(b"larger")
            self.assertTrue(self.store.refresh())
            self.assertTrue(self.store.list()[0]["notice"])
            self.src.unlink()
            self.assertTrue(self.store.refresh())
            self.assertFalse(self.store.refresh())
            self.assertTrue(self.store.list()[0]["missing"])
            self.assertEqual(self.store.read_version(a["id"], 1), (self.src.name, b"v1"))
            self.src.write_bytes(b"v3")
            self.assertTrue(self.store.refresh())
            self.assertFalse(self.store.list()[0]["missing"])
            self.assertEqual(self.store.read_version(a["id"], 3)[1], b"v3")

    def test_rebind_same_project_and_prevent_policy_changes_by_agent(self):
        original = self.store.track(self.rel, title="Architecture", policy="history", task="T-0001")
        again = self.store.track(self.rel, title="Other", policy="latest", task="T-0002", create_only=True)
        self.assertEqual(again, original)
        new = "projects/demo/dist/release.output"
        self.file(new, b"updated")
        rebound = self.store.track(new, product_id=original["id"])
        self.assertEqual(rebound["title"], "Architecture")
        self.assertEqual(rebound["task"], "T-0001")
        self.assertEqual(rebound["id"], original["id"])
        self.assertEqual(self.store.read_version(original["id"], 1), (self.src.name, b"v1"))
        self.assertEqual(self.store.read_version(original["id"], 2), ("release.output", b"updated"))
        self.store.track(self.rel)
        for rel in [self.rel, "projects/other/result.zip", "artifacts/final"]:
            with self.assertRaises(ValueError):
                self.store.track(rel, product_id=original["id"])
        with self.assertRaises(ValueError):
            self.store.track(self.rel.replace("demo/", "Demo/"), create_only=True)

    def test_no_directory_traversal_metadata_or_secret_names(self):
        for rel in ("", "/absolute", "artifacts", "projects/project", "artifacts/../x", "memory/notes",
                    "projects/p/.git/config", "projects/p/tasks/a", "projects/p/AGENTS.md", "artifacts/.env",
                    "artifacts/id_ed25519", "artifacts/access-token", "artifacts/dev.pem", "artifacts/%2e%2e/res",
                    "artifacts/test\\link", "artifacts/client.key", "artifacts/report\u202e.jpg", "artifacts//a"):
            with self.subTest(rel=rel), self.assertRaises(ValueError):
                tracked.validate_rel(rel)
        for kwargs in ({"title": "x\n"}, {"policy": "unlimited"}, {"product_id": "../abc"}, {"policy": []},
                       {"title": "x" * 121}, {"task": "other"}, {"create_only": "yes"}):
            with self.assertRaises(ValueError):
                self.store.track(self.rel, **kwargs)

    def test_no_link_or_special_file_reads_and_safe_disappearance(self):
        original = self.store.track(self.rel)
        self.src.unlink()
        outside = self.data / self.src.name
        outside.write_bytes(b"outside")
        self.src.symlink_to(outside)
        self.assertTrue(self.store.refresh())
        self.assertTrue(self.store.list()[0]["missing"])
        self.assertEqual(self.store.read_version(original["id"], 1)[1], b"v1")
        with self.assertRaises(ValueError):
            self.store.track(self.rel)
        self.src.unlink()
        os.link(outside, self.src)
        with self.assertRaises(ValueError):
            self.store.track(self.rel)
        self.src.unlink()
        os.mkfifo(self.src)
        with self.assertRaises(ValueError):
            self.store.track(self.rel)
        self.src.unlink()
        self.src.parent.rmdir()
        self.src.parent.symlink_to(self.data, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.store.track(self.rel)
        self.store.remove(original["id"])
        self.assertEqual(outside.read_bytes(), b"outside")

    def test_concurrent_writers_one_product_one_revision(self):
        with ThreadPoolExecutor(max_workers=5) as executor:
            work = [executor.submit(self.store.track, self.rel) if i % 2 else executor.submit(self.store.list)
                    for i in range(20)]
            entries = [future.result() for future in work[1::2]]
            for future in work[::2]:
                self.assertIn(future.result(), ([], [entries[0]]))
        self.assertTrue(all(item == entries[0] for item in entries))
        self.assertEqual(self.store.list(), [entries[0]])
