import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aihub.file_claims import FileClaims


class FileClaimsTest(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name) / "workspace"
        self.base = self.root / "projects" / "demo"
        self.base.mkdir(parents=True)
        self.file = self.root.parent / "private/claims.json"
        self.claims = FileClaims(self.root, self.file)
        self.task = dict(id="T-0001", project="demo", created="2026-12-17")
        self.a = dict(id="1", handle="@codex")
        self.b = dict(id="2", handle="@claude")
        self.empty = {"claims": [], "conflicts": []}

    def test_batch_collision_is_all_or_nothing_and_survives_restart(self):
        src = self.base / "main.py"
        src.write_text("unmodified")
        original = self.claims.change(self.task, self.a, "claim", ["main.py", "other"])
        self.assertTrue(original["ok"])
        if os.name != "nt":
            self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        restarted = FileClaims(self.root, self.file)
        for _ in range(2):
            result = restarted.change(self.task, self.b, "claim", ["new", "main.py"])
            self.assertFalse(result["ok"])
            self.assertEqual(result["conflicts"], [dict(owner="@codex", paths=["main.py"])])
        view = restarted.view(self.task)
        self.assertEqual(len(view["conflicts"]), 1)
        self.assertEqual(view["conflicts"][0]["requester"], "@claude")
        self.assertEqual(view["claims"], [dict(owner="@codex", paths=["main.py", "other"],
                                              expires=original["expires"])])
        self.assertEqual(src.read_text(), "unmodified")
        self.assertFalse((self.base / "new").exists())
        restarted.change(self.task, self.a, "release", ["main.py"])
        self.assertFalse(restarted.view(self.task)["conflicts"])
        self.assertTrue(restarted.change(self.task, self.b, "claim", ["new", "main.py"])["ok"])

    def test_cross_task_conflict_only_reveals_involved_paths_and_task_numbers(self):
        peer = dict(self.task, id="T-0002")
        self.claims.change(self.task, self.a, "claim", ["main", "private"])
        self.assertEqual(self.claims.view(peer), self.empty)
        failed = self.claims.change(peer, self.b, "claim", ["main"])
        self.assertEqual(failed["conflicts"], [dict(owner="T-0001", paths=["main"])])
        self.assertEqual(self.claims.view(self.task)["conflicts"][0]["requester"], "T-0002")
        other = self.claims.view(peer)
        self.assertEqual(other["conflicts"][0]["owner"], "T-0001")
        self.assertNotIn("private", str(other))
        self.assertNotIn("@codex", str(other))
        self.assertEqual(self.claims.view(dict(peer, id="T-0003")), self.empty)
        self.assertEqual(self.claims.view(dict(peer, created="new task")), self.empty)
        (self.base.parent / "other").mkdir()
        self.assertTrue(self.claims.change(dict(peer, project="other"), self.b, "claim", ["main"])["ok"])
        result = self.claims.change(peer, self.b, "release", ["main"])
        self.assertEqual(result["held_by_others"], [dict(owner="T-0001", paths=["main"])])
        self.assertEqual(result["remaining"], [])
        self.assertNotIn("@codex", str(result))
        self.assertNotIn("private", str(result))
        self.assertFalse(self.claims.view(self.task)["conflicts"])
        self.assertTrue(self.claims.view(self.task)["claims"])

    def test_release_after_expiry_and_retry_reports_no_residual_lock(self):
        with patch("aihub.file_claims.time.time", return_value=1000) as clock:
            claim = self.claims.change(self.task, self.b, "claim", ["demo.py"])
            clock.return_value = claim["expires"]
            restarted = FileClaims(self.root, self.file)
            result = restarted.change(self.task, self.b, "release", ["./demo.py", "DEMO.py"])
            self.assertTrue(result["ok"])
            self.assertEqual(result["paths"], [])
            self.assertEqual(result["expired"], ["demo.py"])
            self.assertEqual(result["already_free"], [])
            self.assertEqual(result["remaining"], [])
            self.assertIn("No manual release needed", result["note"])
            again = restarted.change(self.task, self.b, "release", ["demo.py"])
            self.assertEqual(again["paths"], [])
            self.assertEqual(again["expired"], [])
            self.assertEqual(again["already_free"], ["demo.py"])
            self.assertEqual(again["remaining"], [])
            self.assertFalse(restarted.in_use(self.task, self.b["id"]))

    def test_mixed_release_preserves_other_owners_and_lists_own_remaining_files(self):
        with patch("aihub.file_claims.time.time", return_value=1000) as clock:
            self.claims.change(self.task, self.b, "claim", ["slow", "reassigned"])
            clock.return_value += 30
            self.claims.change(self.task, self.b, "claim", ["done", "more"])
            self.claims.change(self.task, self.a, "claim", ["other", "private"])
            self.assertFalse(self.claims.change(self.task, self.b, "claim", ["other"])["ok"])
            clock.return_value = 2800
            result = self.claims.change(self.task, self.b, "release", ["done", "slow", "absent", "other"])
            self.assertEqual(result["paths"], ["done"])
            self.assertEqual(result["expired"], ["slow"])
            self.assertEqual(result["already_free"], ["absent"])
            self.assertEqual(result["held_by_others"], [dict(owner="@codex", paths=["other"])])
            self.assertEqual(result["remaining"], ["more"])
            self.assertNotIn("private", str(result))
            self.assertFalse(self.claims.view(self.task)["conflicts"])
            self.assertTrue(self.claims.change(self.task, self.a, "claim", ["reassigned"])["ok"])
            late = self.claims.change(self.task, self.b, "release", ["reassigned"])
            self.assertEqual(late["held_by_others"], [dict(owner="@codex", paths=["reassigned"])])
            self.assertEqual(late["expired"], [])
            self.assertEqual(late["paths"], [])
            self.assertTrue(self.claims.reserved("demo", "reassigned"))

    def test_work_checkpoints_never_revive_or_transfer_a_reservation(self):
        with patch("aihub.file_claims.time.time", return_value=1000) as clock:
            args = (self.task, self.b, "claim", ["slow.py"])
            claim = self.claims.change(*args, exchange="request")
            before = self.file.read_bytes()
            clock.return_value = claim["expires"] - 60
            for task, member, exchange in ((self.task, self.a, "request"),
                                           (dict(self.task, created="other"), self.b, "request"),
                                           (self.task, self.b, "another")):
                self.claims.renew_work(task, member["id"], exchange)
                self.assertEqual(self.file.read_bytes(), before)
            clock.return_value = claim["expires"]
            self.claims.renew_work(self.task, self.b["id"], "request")
            self.assertFalse(self.claims.reserved("demo", "slow.py"))
            self.claims.change(self.task, self.a, "claim", ["slow.py"])
            reassigned = self.file.read_bytes()
            clock.return_value += 1500
            self.claims.renew_work(self.task, self.b["id"], "request")
            self.assertEqual(self.file.read_bytes(), reassigned)

    def test_expiry_renewal_and_member_identity(self):
        with patch("aihub.file_claims.time.time", return_value=1000) as clock:
            entry = self.claims.change(self.task, self.a, "claim", ["src/É.py", "src/é.PY"])
            self.assertEqual(entry["expires"], 2800)
            self.assertEqual(entry["paths"], ["src/É.py"])
            path = ["./SRC/e\u0301.py"]
            imposter = dict(self.b, handle=self.a["handle"])
            self.assertEqual(self.claims.change(self.task, imposter, "release", path)["paths"], [])
            self.assertFalse(self.claims.change(self.task, self.b, "claim", path)["ok"])
            clock.return_value = 1100
            renewed = self.claims.change(self.task, dict(self.a, handle="@new"), "claim", path)
            self.assertEqual(renewed["expires"], 2900)
            self.assertEqual(self.claims.view(self.task)["conflicts"][0]["owner"], "@new")
            clock.return_value = 2800
            self.assertFalse(self.claims.view(self.task)["conflicts"])
            self.assertFalse(self.claims.change(self.task, self.b, "claim", path)["ok"])
            clock.return_value = 2900
            self.assertEqual(self.claims.view(self.task), self.empty)
            self.assertTrue(self.claims.change(self.task, self.b, "claim", path)["ok"])

    def test_invalid_paths_and_tasks_leave_no_state(self):
        (self.base / "src").mkdir()
        (self.base / "existing").write_text("file")
        for item in ["/tmp/x", "x//y", "X:/win", "~/*", "x/../y", "a\\b", "a\x00", "a\n", "src", "foo/",
                     "existing/sub", "src/.GiT/index", "Tasks/x.md", ".onboarding.json", "a?.txt", "[x]", "", None, 34]:
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.claims.change(self.task, self.a, "claim", ["safe", item])
        for paths in [[], "x", ["x"] * 65]:
            with self.assertRaises(ValueError):
                self.claims.change(self.task, self.a, "claim", paths)
        for project in ["", "..", ".", "../demo", "/tmp", "missing", None]:
            with self.assertRaises(ValueError):
                self.claims.change(dict(self.task, project=project), self.a, "claim", ["safe"])
        with self.assertRaises(ValueError):
            self.claims.change(self.task, self.a, "take", ["safe"])
        self.assertFalse(self.file.exists())

    @unittest.skipIf(os.name == "nt", "symlinks can require administrator privileges")
    def test_symlinks_and_broken_links(self):
        (self.base / "escape").symlink_to(self.root.parent, target_is_directory=True)
        (self.base / "broken").symlink_to(self.root / "missing")
        (self.base.parent / "external").symlink_to(self.root.parent, target_is_directory=True)
        for project, path in [("demo", "escape/test"), ("demo", "broken"), ("external", "foo")]:
            with self.assertRaises(ValueError):
                self.claims.change(dict(self.task, project=project), self.a, "claim", [path])

    def test_failed_atomic_replace_preserves_original_and_corruption_fails_closed(self):
        self.claims.change(self.task, self.a, "claim", ["main"])
        with patch("aihub.file_claims.os.replace", side_effect=OSError("full")), self.assertRaises(OSError):
            self.claims.change(self.task, self.a, "release", ["main"])
        self.assertTrue(self.claims.view(self.task)["claims"])
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])
        for invalid in ("invalid", '{"demo":{"main":{"expires":9999999999, "waiting":[]}}}'):
            self.file.write_text(invalid)
            with self.assertRaises(ValueError):
                self.claims.change(self.task, self.b, "claim", ["main"])
            self.assertIn("warning", self.claims.view(self.task))
            self.assertEqual(self.file.read_text(), invalid)
