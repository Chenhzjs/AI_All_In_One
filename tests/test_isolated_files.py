"""Only synthetic projects and session directories are used here."""
import json
import os
import stat
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from aihub.isolated_files import IsolatedFiles


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project, self.private = self.root / "project", self.root / "private"
        self.project.mkdir()
        self.private.mkdir(mode=0o700)
        self.exchange = IsolatedFiles(self.project, self.private)
        self.name = "sample.py"
        self.source = self.project / self.name
        self.original = "# host header\ndef get(): return 1\n# host footer\n"
        self.source.write_text(self.original)

    def request(self, name=None):
        return self.exchange.request([name or self.name])["reviews"][-1]["id"]

    def submit(self, name=None):
        return self.exchange.submit([name or self.name])["reviews"][-1]["id"]

    def approve(self, id, content=None):
        revision = self.exchange.preview(id)["revision"]
        return self.exchange.decide(id, "approve", revision, content)

    def test_tools_never_probe_host(self):
        ex = IsolatedFiles(self.root / "missing", self.private)
        rows = ex.request([self.name, "unknown.txt", "./sample.py"])["reviews"]
        self.assertEqual([r["status"] for r in rows], ["pending", "pending"])
        self.assertEqual(set(rows[0]), {"id", "kind", "path", "status"})
        self.assertEqual(ex.list_files()["files"], [])
        for path in (self.name, "unknown.txt"):
            with self.assertRaises(ValueError):
                ex.read(path)
        ex.decide(rows[1]["id"], "deny")
        self.assertEqual(ex.view()["reviews"][1]["status"], "denied")
        ex.write("new.txt", "hello")
        self.assertEqual(ex.submit(["new.txt"])["reviews"][-1]["status"], "pending")
        self.assertFalse((self.root / "missing").exists())

    def test_approval_and_persistence(self):
        ex = self.exchange
        request = self.request()
        with self.assertRaises(ValueError):
            ex.decide(request, "approve")
        self.approve(request)
        self.assertEqual(ex.read(self.name)["content"], self.original)
        ex.write(self.name, "changed")
        self.assertEqual(self.source.read_text(), self.original)
        submit = self.submit()
        self.assertIn("+changed", ex.preview(submit)["diff"])
        self.approve(submit, "host curated")
        self.assertEqual(self.source.read_text(), "host curated")
        reopened = IsolatedFiles(self.project, self.private)
        self.assertEqual(reopened.read(self.name)["content"], "changed")
        self.assertNotIn("host curated", json.dumps(reopened.list_files()))
        self.assertEqual((self.private / "backups" / submit).read_text(), self.original)
        self.assertTrue(all(r["status"] == "approved" for r in reopened.view()["reviews"]))
        for path in self.private.rglob("*"):
            self.assertFalse(stat.S_IMODE(path.stat().st_mode) & 0o077)
        with self.assertRaises(ValueError):
            ex.decide(submit, "deny")

    def test_excerpt_keeps_unshared_sections_across_rounds(self):
        ex = self.exchange
        excerpt = "def get(): return 1\n"
        self.approve(self.request(), excerpt)
        for number in ("2", "3"):
            ex.write(self.name, excerpt.replace("1", number))
            pending = self.submit()
            result = ex.preview(pending)
            self.assertTrue(result["excerpt"])
            self.assertFalse(result["manual_merge"])
            self.assertEqual(result["content"], self.original.replace("1", number))
            with self.assertRaises(ValueError):
                self.approve(pending, result["working"])
            self.approve(pending)
            self.assertEqual(self.source.read_text(), result["content"])
            for public in [ex.read(self.name), ex.list_files()]:
                self.assertNotIn("host header", json.dumps(public))

    def test_derived_copy_needs_explicit_merge(self):
        ex = self.exchange
        self.approve(self.request(), "get() -> int")
        ex.write(self.name, "get() -> str")
        pending = self.submit()
        result = ex.preview(pending)
        self.assertEqual(result["content"], self.original)
        self.assertTrue(result["manual_merge"])
        self.assertEqual(result["baseline"], "get() -> int")
        self.assertIn("+get() -> str", result["diff"])
        for content in [None, self.original, "get() -> str\n"]:
            with self.assertRaises(ValueError):
                self.approve(pending, content)
        self.approve(pending, self.original.replace("1", "'a'"))
        self.assertEqual(self.source.read_text(), self.original.replace("1", "'a'"))
        self.assertEqual(ex.read(self.name)["content"], "get() -> str")

    def test_non_unique_excerpt_requires_manual_merge(self):
        self.source.write_text("ababa")
        self.approve(self.request(), "aba")
        self.exchange.write(self.name, "x")
        self.assertTrue(self.exchange.preview(self.submit())["manual_merge"])

    def test_snapshot_only_contains_tracked_and_intact_copies(self):
        ex = self.exchange
        self.approve(self.request(), "just a snippet")
        ex.write("new.txt", "hello")
        (self.private / "work" / "untracked").write_text("not for checks")
        self.assertEqual(ex.snapshot(), {self.name: "just a snippet", "new.txt": "hello"})
        (self.private / "work" / "new.txt").write_text("different")
        with self.assertRaises(ValueError):
            ex.snapshot()

    def test_host_edits_are_never_reused_as_an_automatic_mapping(self):
        ex = self.exchange
        self.approve(self.request(), "public signature")
        ex.write(self.name, "result")
        self.approve(self.submit(), "original with result also somewhere else")
        ex.write(self.name, "next")
        self.assertTrue(ex.preview(self.submit())["manual_merge"])

    def test_read_only_rejected_and_executable_mode_preserved(self):
        self.source.chmod(0o444)
        self.approve(self.request())
        self.exchange.write(self.name, "changed")
        pending = self.submit()
        with self.assertRaises(ValueError):
            self.approve(pending)
        self.assertEqual(self.source.read_text(), self.original)
        self.source.chmod(0o750)
        self.approve(pending)
        self.assertEqual(stat.S_IMODE(self.source.stat().st_mode), 0o750)
        self.assertEqual((self.private / "backups" / pending).read_text(), self.original)

    def test_nonpublic_exchange_files_remain_untouched(self):
        for name in ("session.json", "mcp.json", "cli"):
            (self.private / name).write_text("protected")
            self.exchange.write(name, "visible")
            self.assertEqual(self.exchange.read(name)["content"], "visible")
            self.assertEqual((self.private / name).read_text(), "protected")

    def test_source_changed_during_review(self):
        pending = self.request()
        original = self.exchange.preview(pending)
        self.source.write_text("edited elsewhere")
        with self.assertRaises(ValueError):
            self.exchange.decide(pending, "approve", original["revision"], original["content"])
        self.assertFalse((self.private / "work" / self.name).exists())
        self.approve(pending)
        self.assertEqual(self.exchange.read(self.name)["content"], "edited elsewhere")

    def test_copy_changed_during_review(self):
        ex = self.exchange
        self.approve(self.request())
        ex.write(self.name, "v1")
        pending = self.submit()
        revision = ex.preview(pending)["revision"]
        ex.write(self.name, "v2")
        with self.assertRaises(ValueError):
            ex.decide(pending, "approve", revision)
        self.assertEqual(ex.view()["reviews"][-1]["status"], "conflict")
        self.assertEqual(ex.list_files()["reviews"][-1]["status"], "denied")
        new = self.submit()
        (self.private / "work" / self.name).write_text("changed outside")
        with self.assertRaises(ValueError):
            ex.preview(new)
        self.assertEqual(self.source.read_text(), self.original)

    def test_two_sessions_only_one_merge(self):
        other = self.root / "second"
        other.mkdir(mode=0o700)
        sessions = [self.exchange, IsolatedFiles(self.project, other)]
        def prepare(ex, value):
            request = ex.request([self.name])["reviews"][-1]["id"]
            ex.decide(request, "approve", ex.preview(request)["revision"])
            ex.write(self.name, value)
            return ex.preview(ex.submit([self.name])["reviews"][-1]["id"])
        def commit(item):
            ex, review = item
            try:
                ex.decide(review["id"], "approve", review["revision"])
                return True
            except ValueError:
                return False
        reviews = [prepare(ex, str(i)) for i, ex in enumerate(sessions)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(commit, zip(sessions, reviews))), 1)
        statuses = {ex.view()["reviews"][-1]["status"] for ex in sessions}
        self.assertEqual(statuses, {"approved", "conflict"})

    def test_new_file_never_overwrites_existing(self):
        ex = self.exchange
        ex.write(self.name, "unknown")
        with self.assertRaises(ValueError):
            ex.preview(self.submit())
        self.assertEqual(self.source.read_text(), self.original)
        nested = "src/数据/模型.py"
        ex.write(nested, "hello")
        pending = self.submit(nested)
        self.assertEqual(ex.preview(pending)["content"], "hello")
        self.assertFalse((self.project / "src").exists())
        self.approve(pending)
        self.assertEqual((self.project / nested).read_text(), "hello")
        self.assertEqual(stat.S_IMODE((self.project / nested).stat().st_mode), 0o600)

    def test_restricted_names_and_text(self):
        ex = self.exchange
        for name in ("", ".env", "x/../sample.py", "/root", "a\\b", ".git/config",
                     "a//b.py", "src/*.js", "Tasks/file", "id_rsa", "a.pem", "auth.json",
                     "foo/credentials.json", "AGENTS.md", ".claude/mcp.json", "a\x00x", "a\u202eb"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                ex.request([name])
            with self.assertRaises(ValueError):
                ex.write(name, "x")
        boundary, key_type = "-" * 5, "OPENSSH PRIVATE KEY"
        pem_header = f"{boundary}BEGIN {key_type}{boundary}"
        assignment = " = ".join(("api_key", repr("x" * 14)))
        token = "-".join(("sk", "proj", "f" * 48))
        for content in ("\0", "文" * 90000, pem_header, assignment, token):
            with self.assertRaises(ValueError):
                ex.write(self.name, content)
            self.source.write_text(content)
            pending = self.request()
            with self.assertRaises(ValueError):
                ex.preview(pending)
            ex.decide(pending, "deny")

    def test_symbolic_and_hard_links_and_nonregular_files(self):
        outside = self.root / "outside"
        outside.write_text("not shared")
        (self.project / "link").symlink_to(outside)
        (self.project / "parent").symlink_to(self.root, target_is_directory=True)
        os.link(outside, self.project / "hard")
        os.mkfifo(self.project / "pipe")
        self.source.write_bytes(b"\xff")
        for path in ("link", "parent/outside", "hard", "pipe", self.name):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.exchange.preview(self.request(path))
        (self.private / "work").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.exchange.write("added", "blocked")
        self.assertFalse((self.root / "added").exists())

    def test_path_swapped_after_review(self):
        self.approve(self.request())
        self.exchange.write(self.name, "no")
        pending = self.submit()
        review = self.exchange.preview(pending)
        outside = self.root / "outside"
        self.source.rename(outside)
        self.source.symlink_to(outside)
        with self.assertRaises(ValueError):
            self.exchange.decide(pending, "approve", review["revision"])
        self.assertEqual(outside.read_text(), self.original)
