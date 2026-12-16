import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from aihub import tasks as T
from aihub.history_store import HistoryStore
from aihub.hub import Hub


def fake_hub(root: Path):
    hub = Hub.__new__(Hub)  # only what _history_place / _task_links use
    hub.root = root
    hub.tasks = T.Store(root)
    hub.nodes = {"pc": SimpleNamespace(info={"workspace": "/home/me/aihub-spaces/workspace", "os": "linux"})}
    return hub


class HistoryPlace(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.hub = fake_hub(self.root)

    def test_project_folder_task_link_or_nothing(self):
        t = self.hub.tasks.create({"title": "x", "project": ""})
        self.hub.tasks.update(t["id"], {}, task_chats=[{"id": "m1", "node": "pc", "binding": "codex:abc",
                                                        "previous": [{"node": "pc", "binding": "codex:old"}]}])
        links = self.hub._task_links()
        place = lambda row: self.hub._history_place("pc", row, links)
        self.assertEqual(place({"cwd": "/home/me/aihub-spaces/workspace/projects/web/src"}), {"project": "web", "task": ""})
        self.assertEqual(place({"cwd": "/home/me", "conversation": "codex:abc"}), {"project": "", "task": t["id"]})
        self.assertEqual(place({"cwd": "/home/me", "conversation": "codex:old"}), {"project": "", "task": t["id"]})
        self.assertIsNone(place({"cwd": "/home/me/code"}))  # personal chat: not AIHub's
        self.assertIsNone(place({"cwd": "/home/me/aihub-spaces/workspace"}))  # workspace root, no project

    def test_prune_keeps_only_project_chats(self):
        store = HistoryStore(self.root)
        page = {"messages": [{"role": "user", "text": "hi"}], "cursor": {"offset": 1}, "reset": False, "done": True}
        store.append("pc", {"path": "/a.jsonl", "agent": "codex", "cwd": "/home/me/code", "mtime": 1}, page)
        store.append("pc", {"path": "/b.jsonl", "agent": "codex", "cwd": "/x", "mtime": 2, "project": "web"}, page)
        store.append("vps", {"path": "/c.jsonl", "agent": "claude", "cwd": "/y", "mtime": 3}, page)
        removed = store.prune(lambda n, meta: n != "pc" or meta.get("project") is not None)
        self.assertEqual(removed, 1)
        self.assertEqual(sorted(r["path"] for r in store.list()), ["/b.jsonl", "/c.jsonl"])
        self.assertEqual(len(list((self.root / "history").glob("*.jsonl"))), 2)
        self.assertEqual(len(HistoryStore(self.root).list()), 2)  # gone from disk too


if __name__ == "__main__":
    unittest.main()


class PrivateCopies(unittest.TestCase):
    def test_copies_move_out_of_the_workspace(self):
        root, private = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp()) / "hub.history"
        old = HistoryStore(root)  # where earlier versions kept them
        page = {"messages": [{"role": "user", "text": "hi"}], "cursor": {"offset": 1}, "reset": False, "done": True}
        old.append("pc", {"path": "/a.jsonl", "agent": "codex", "cwd": "/x", "mtime": 1, "project": "web"}, page)
        (root / "history" / "notes.txt").write_text("someone's file")
        moved = HistoryStore(root, private)
        self.assertEqual([r["path"] for r in moved.list()], ["/a.jsonl"])
        self.assertEqual(sorted(p.name for p in (root / "history").iterdir()), ["notes.txt"])  # only ours moved
        self.assertTrue(moved.get("pc", "/a.jsonl")["messages"])


class Scope(unittest.TestCase):
    def test_brief_names_the_project_folder(self):
        from aihub.task_chats import TaskChats
        hub = SimpleNamespace(from_rel=lambda node, rel: f"/mnt/ws/{rel}")
        chats = TaskChats(hub)
        row = {"node": "pc"}
        text = chats.work_scope({"rel": "projects/web/tasks/T-0001.md"}, row)
        self.assertIn("this project's folder (/mnt/ws/projects/web)", text)
        self.assertIn("Do not search or read other projects", text)
        self.assertIn("the folder you were started in", chats.work_scope({"rel": "tasks/T-0002.md"}, row))


class Attachments(unittest.TestCase):
    def test_uses_the_workspace_copy_when_present(self):
        from aihub.node import Node
        ws = Path(tempfile.mkdtemp())
        (ws / "inbox" / "d").mkdir(parents=True)
        (ws / "inbox" / "d" / "a.zip").write_bytes(b"12345")
        node = Node.__new__(Node)
        node.cfg = {"workspace": str(ws)}
        self.assertEqual(node._in_workspace({"rel": "inbox/d/a.zip", "size": 5}), str(ws / "inbox/d/a.zip"))
        self.assertEqual(node._in_workspace({"rel": "inbox/d/a.zip", "size": 9}), "")  # copy not complete yet
        self.assertEqual(node._in_workspace({"rel": "inbox/d/missing.zip"}), "")
        self.assertEqual(node._in_workspace({"rel": "../etc/passwd"}), "")
        node.cfg = {}
        self.assertEqual(node._in_workspace({"rel": "inbox/d/a.zip", "size": 5}), "")
