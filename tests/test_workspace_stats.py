"""Workspace counts include linked records without exposing them or requesting a review."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aihub import tasks
from aihub.hub import Hub
from aihub.local_mac import MacHub


class WorkspaceStats(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = dict(workspace=str(data / "workspace"), token="web", task_collaboration=True)
        self.hub = MacHub(self.cfg, data)
        self.addAsyncCleanup(self.hub.artifact_review.close)
        self.root = self.hub.root
        tasks.create_project(self.root, "demo")
        self.project = self.root / "projects" / "demo"
        self.task = self.hub.tasks.create(dict(title="Project test", project="demo"))

    async def counts(self, hub=None):
        result = await (hub or self.hub).r_stats(None)
        self.assertEqual(result.headers["Cache-Control"], "no-store")
        rows = json.loads(result.body)
        for row in rows:
            self.assertLessEqual(row.keys(), {"name", "items", "linked", "pending"})
        return {row["name"]: (row["items"], row.get("linked")) for row in rows}

    async def test_visible_children_and_project_tasks_are_counted_once(self):
        self.hub.tasks.create(dict(title="General test"))
        for folder in ("artifacts", "memory", "handoffs", "tasks", "inbox"):
            path = self.root / folder
            (path / ".ignored").touch()
            (path / "nested").mkdir()
            for i in range(3):
                (path / "nested" / str(i)).touch()
        with patch.object(Path, "rglob", side_effect=AssertionError("Recursive scan")):
            self.assertEqual(await self.counts(Hub(self.cfg)), {
                "projects": (1, None), "tasks": (3, 1), "inbox": (1, None),
                "handoffs": (1, 0), "artifacts": (1, 0), "memory": (1, 0)})

    async def test_pending_and_active_memories_are_separate_from_shared_notes(self):
        (self.root / "memory" / "note.txt").touch()
        self.hub.memories.create("Use short headings")
        pending = self.hub.memories.create("Use diagrams", "demo", source="agent", pending=True)
        self.assertEqual((await self.counts())["memory"], (3, 2))
        row = next(r for r in self.hub.folder_stats() if r["name"] == "memory")
        self.assertEqual(row["pending"], 1)
        self.hub.memories.delete(pending["id"])
        self.assertFalse(any("pending" in r for r in self.hub.folder_stats()))
        self.assertEqual((await self.counts())["memory"], (2, 1))
        self.hub.memories.path.write_text("{")
        self.assertEqual((await self.counts())["memory"], (1, None))

    async def test_only_current_shareable_handoffs_are_linked(self):
        (self.root / "handoffs" / "note.md").touch()
        exchange = {"id": "exchange", "task": self.task["id"], "born": self.task["created"],
                    "project": "demo", "status": "delivered", "created": 1, "updated": 2,
                    "from": "A", "to": "B", "detail": "Local test"}
        self.hub.collaboration.items = [exchange, dict(exchange, born="stale")]
        self.assertEqual((await self.counts())["handoffs"], (2, 1))
        self.hub.tasks.update(self.task["id"], {"context_sharing": "off"})
        self.assertEqual((await self.counts())["handoffs"], (1, 0))

    async def test_user_tracking_is_independent_of_optional_reviews(self):
        (self.root / "artifacts" / "shared.zip").touch()
        report = self.project / "report.pdf"
        report.write_bytes(b"test")
        review = self.hub.artifact_review
        with patch("aihub.artifact_review._classify", return_value=[1]) as classify:
            self.assertEqual((await self.counts())["artifacts"], (1, 0))
            self.assertIsNone(review._worker)
            page = await self.hub.r_project_artifacts(SimpleNamespace(method="GET"))
            self.assertEqual(json.loads(page.body)["status"], "unreviewed")
            self.assertIsNone(review._worker)
            await self.hub.r_project_artifacts(SimpleNamespace(method="POST"))
            await review._worker
            self.assertEqual((await self.counts())["artifacts"], (1, 0))
            self.hub.tracked_artifacts.track("projects/demo/report.pdf")
            self.hub.tracked_artifacts.track("artifacts/shared.zip")
            self.assertEqual((await self.counts())["artifacts"], (2, 1))
            report.write_bytes(b"changed")
            self.assertEqual((await self.counts())["artifacts"], (2, 1))
            self.hub.tasks.update(self.task["id"], {"context_sharing": "off"})
            self.assertEqual((await self.counts())["artifacts"], (2, 1))
            classify.assert_awaited_once()
            self.assertFalse(review._pending)
