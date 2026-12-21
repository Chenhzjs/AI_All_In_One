"""Index synthetic project files by metadata only."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aihub import artifacts


class ProjectArtifacts(unittest.TestCase):
    def setUp(self):
        space = tempfile.TemporaryDirectory()
        self.addCleanup(space.cleanup)
        self.root = Path(space.name)
        self.project = self.root / "projects" / "demo"

    def file(self, rel, timestamp=100):
        path = self.project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"sample")
        os.utime(path, (timestamp, timestamp))
        return path

    def test_discover_outputs_without_reading_files_or_scanning_repositories(self):
        self.file("preview.html", 300)
        self.file("outputs/v1/mobile/手册.PDF", 200)
        self.file("交付物/demo.zip")
        self.file("docs/intro.md")
        for path in ("src/index.html", "reports/node_modules/p/icon.png", "outputs/a/b/c/memo.md",
                     "README.md", "package.json", "tasks/T-0001.md", "AGENTS.md", "notes.py"):
            self.file(path)
        (self.root / "artifacts").mkdir()
        (self.root / "artifacts" / "direct.pdf").touch()
        with patch.object(Path, "open", side_effect=AssertionError("file read")):
            items = artifacts.project_artifacts(self.root, [])
        self.assertEqual([i["name"] for i in items], ["preview.html", "手册.PDF", "intro.md", "demo.zip"])
        self.assertEqual(items[0], dict(rel="projects/demo/preview.html", project="demo", name="preview.html",
                                        task="", size=6, mtime=300))

    def test_task_references_include_unscanned_folders_and_are_deduplicated(self):
        page = self.file("site/view.html")
        for path in ("site/a b.pdf", "site/报告.zip", "site/model.json", "site/unrelated.html", "preview.jpg"):
            self.file(path)
        task = dict(id="T-0001", project="demo", summary="[打开](./site/a%20b.pdf#page=1) [页面](<" + str(page) + ">)",
                    description="预览：./preview.jpg。见 projects/demo/site/报告.zip",
                    activity=[{"text": "Results in \x60site/model.json\x60 and \x60./preview.jpg\x60"}])
        items = artifacts.project_artifacts(self.root, [task])
        self.assertEqual([i["name"] for i in items], ["preview.jpg", "a b.pdf", "model.json", "view.html", "报告.zip"])
        self.assertEqual({i["task"] for i in items}, {task["id"]})

    def test_private_task_references_are_not_used_for_discovery_or_attribution(self):
        self.file("site/hidden.json")
        self.file("preview.html")
        task = dict(id="T-0001", project="demo", context_sharing="off",
                    summary="site/hidden.json", activity=[{"text": "preview.html"}])
        items = artifacts.project_artifacts(self.root, [task])
        self.assertEqual([(item["name"], item["task"]) for item in items], [("preview.html", "")])

    def test_references_cannot_cross_boundaries_or_expose_sensitive_files(self):
        paths = ["tasks/notes.pdf", "build/index.html", "dist/bundle.zip", "private/notes.md",
                 ".hidden/output.pdf", "secrets.txt", "tmp/note.pdf", "auth.json", "exports/~$draft.docx",
                 "exports/access_token.csv", "T-0001.md", "GEMINI.md", "reports/sample.bak.zip"]
        for path in paths:
            self.file(path)
        self.file("site/only-via-link.html")
        self.file("inbox/wrong.pdf")
        self.file("../other/site/report.md")
        paths.extend(["../other/site/report.md", "projects/other/site/report.md", "site/%2e%2e/site/only-via-link.html",
                      "https://example.org/site/only-via-link.html", str(self.root / "inbox" / "wrong.pdf")])
        tasks = [dict(id="T-0001", project="demo", description="\n".join(paths))]
        self.assertEqual(artifacts.project_artifacts(self.root, tasks), [])

    @unittest.skipIf(os.name == "nt", "Windows symlink creation may require privileges")
    def test_no_symlinks_or_special_files(self):
        target = self.file("../../outside/report.pdf")
        (self.project / "exports").symlink_to(target.parent, target_is_directory=True)
        (self.project / "link.pdf").symlink_to(target)
        (self.project.parent / "alias").symlink_to(target.parent, target_is_directory=True)
        os.mkfifo(self.project / "pipe.txt")
        task = dict(id="T-0001", project="demo", summary="exports/report.pdf link.pdf pipe.txt")
        self.assertEqual(artifacts.project_artifacts(self.root, [task]), [])

    def test_limits_and_missing_projects(self):
        self.assertEqual(artifacts.project_artifacts(self.root, []), [])
        for i in range(8):
            self.file(f"{i}.pdf", 100 + i)
        with patch.object(artifacts, "MAX_ITEMS", 2):
            items = artifacts.project_artifacts(self.root, [])
            self.assertEqual([item["name"] for item in items], ["7.pdf", "6.pdf"])
        with patch.object(artifacts, "MAX_ENTRIES", 3):
            self.assertEqual(len(artifacts.project_artifacts(self.root, [])), 2)
