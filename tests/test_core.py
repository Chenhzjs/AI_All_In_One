"""Unit tests for the pure parts of AIHub (no hub, node, tmux or agents needed).

    python -m unittest discover -s tests -v
"""
import json
import tempfile
import unittest
from pathlib import Path

from aihub import tasks as T
from aihub import transcripts
from aihub.calls import Policy, Refused


class TaskFiles(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.store = T.Store(self.root)

    def test_roundtrip_and_sections(self):
        t = self.store.create({"title": "Ship it", "tags": ["A", "B"], "description": "Do **it**.",
                               "checklist": [{"text": "step"}], "acceptance": [{"text": "hub: file x exists"}]})
        self.assertEqual(t["id"], "T-0001")
        self.assertEqual(t["rel"], "tasks/T-0001.md")
        t = self.store.update(t["id"], {"acceptance": [{"text": "hub: file x exists", "state": "fail"}],
                                        "result": "blocked", "result_note": "no access", "comment": "hi"})
        text = (self.root / "tasks/T-0001.md").read_text()
        self.assertIn("- [!] hub: file x exists", text)
        self.assertIn("result: blocked", text)
        self.assertEqual(self.store.get("T-0001")["acceptance"][0]["state"], "fail")
        self.assertTrue(any(a["kind"] == "comment" for a in t["activity"]))

    def test_agent_style_edits_are_tolerated(self):
        p = self.root / "tasks/T-0005.md"
        p.write_text("---\nid: T-0005\ntitle: by hand\nstatus: weird\ntags:\n  - x\n  - y\n---\nbody\n\n"
                     "## Checklist\n- [x] one\n- [ ] two\n")
        t = self.store.get("T-0005")
        self.assertEqual(t["status"], "todo")          # unknown status falls back
        self.assertEqual(t["tags"], ["x", "y"])         # YAML block list
        self.assertEqual([c["done"] for c in t["checklist"]], [True, False])
        self.assertEqual(self.store.next_id(), "T-0006")

    def test_project_folder_is_source_of_truth(self):
        T.create_project(self.root, "Alpha")
        t = self.store.create({"title": "x", "project": "alpha"})
        self.assertEqual(t["rel"], "projects/alpha/tasks/T-0001.md")
        t = self.store.update("T-0001", {"project": ""})
        self.assertEqual(t["rel"], "tasks/T-0001.md")
        self.assertFalse((self.root / "projects/alpha/tasks/T-0001.md").exists())
        with self.assertRaises(ValueError):
            self.store.create({"title": "y", "project": "missing"})

    def test_migrate_flat(self):
        T.create_project(self.root, "Beta")
        (self.root / "tasks/T-0002.md").write_text("---\nid: T-0002\ntitle: t\nstatus: todo\nproject: beta\n---\n")
        self.assertEqual(self.store.migrate_flat(), 1)
        self.assertEqual(self.store.get("T-0002")["project"], "beta")


class Paging(unittest.TestCase):
    msgs = [{"role": "user", "text": str(i)} for i in range(10)]

    def test_last_page(self):
        p = transcripts.page(self.msgs, base=100, limit=4)
        self.assertEqual((p["first"], p["total"], p["has_more"]), (106, 110, True))
        self.assertEqual([m["text"] for m in p["messages"]], ["6", "7", "8", "9"])

    def test_since_and_before(self):
        self.assertEqual(transcripts.page(self.msgs, base=100, since=110)["messages"], [])
        p = transcripts.page(self.msgs, base=100, since=108)
        self.assertEqual((p["first"], len(p["messages"])), (108, 2))
        p = transcripts.page(self.msgs, base=100, before=103, limit=5)
        self.assertEqual((p["first"], len(p["messages"]), p["has_more"]), (100, 3, False))

    def test_since_out_of_window_resets(self):
        p = transcripts.page(self.msgs, base=100, since=50, limit=3)  # client is too far behind
        self.assertEqual(p["first"], 107)                              # -> fresh last page; client replaces


class TranscriptParsing(unittest.TestCase):
    def test_claude_records(self):
        recs = [
            {"type": "user", "message": {"content": '<pasted_content id="a1">\nhello\n</pasted_content id="a1">'}},
            {"type": "user", "isMeta": True, "message": {"content": "meta"}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "hi"},
                                                          {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]}},
        ]
        out = [m for r in recs for m in transcripts.parse_claude_record(r)]
        self.assertEqual([(m["role"], m["text"]) for m in out], [("user", "hello"), ("assistant", "hi"), ("tool", "Bash: ls")])

    def test_incremental_file(self):
        f = Path(tempfile.mkdtemp()) / "s.jsonl"
        f.write_text(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "a"}]}}) + "\n")
        tr = transcripts.Transcript(f, "claude")
        self.assertEqual(len(tr.refresh()), 1)
        with open(f, "a") as fh:
            fh.write(json.dumps({"type": "ai-title", "aiTitle": "T"}) + "\n")
        tr.refresh()
        self.assertEqual(tr.title, "T")


class McpPolicy(unittest.TestCase):
    def test_permissions(self):
        p = Policy.from_cfg("ro", {"allow": ["read", "tasks"], "nodes": ["vps"]})
        p.check("read_session", {"node": "vps"})
        with self.assertRaises(Refused):
            p.check("send_to_session", {"node": "vps"})
        with self.assertRaises(Refused):
            p.check("read_session", {"node": "mac"})
        self.assertFalse(p.tool_ok("ask_agent", {"preset": "claude"}))   # starting agents needs "start"


if __name__ == "__main__":
    unittest.main()
