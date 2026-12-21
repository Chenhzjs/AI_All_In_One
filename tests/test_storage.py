"""Unit tests for workspace storage helpers and reply detection (no hub or node needed)."""
import asyncio
import tempfile
import unittest
from pathlib import Path

from aihub.calls import Calls
from aihub.chat_context import ChatContext, task_context_hint
from aihub.chat_uploads import ChatUploads, UploadConflict
from aihub.history_store import HistoryStore
from aihub.setup_probe import probe_workspace


class History(unittest.TestCase):
    META = {"path": "/x/a.jsonl", "agent": "claude", "conversation": "claude:1", "title": "t", "mtime": 1}

    def page(self, texts, offset, reset=False, done=True):
        return {"messages": [{"role": "user", "text": t} for t in texts], "cursor": {"offset": offset},
                "reset": reset, "done": done}

    def test_append_reload_and_page(self):
        root = Path(tempfile.mkdtemp())
        store = HistoryStore(root)
        store.append("n", self.META, self.page(["0", "1", "2"], 3))
        store.append("n", self.META, self.page(["3"], 4), prior=store.position("n", self.META))
        reloaded = HistoryStore(root)
        page = reloaded.find("n", "claude:1", limit=2)
        self.assertEqual((page["total"], page["first"]), (4, 2))
        self.assertEqual([m["text"] for m in page["messages"]], ["2", "3"])
        self.assertEqual(reloaded.get("n", "/x/a.jsonl", before=2, limit=5)["messages"][0]["text"], "0")

    def test_stale_cursor_and_reset(self):
        store = HistoryStore(Path(tempfile.mkdtemp()))
        store.append("n", self.META, self.page(["a", "b"], 2))
        revision = store.find("n", "claude:1")["revision"]
        with self.assertRaises(ValueError):
            store.append("n", self.META, self.page(["c"], 3), prior={"offset": 99})
        store.append("n", self.META, self.page(["z"], 1, reset=True), prior={"offset": 2})
        page = store.find("n", "claude:1")
        self.assertEqual([m["text"] for m in page["messages"]], ["z"])
        self.assertNotEqual(page["revision"], revision)


class Uploads(unittest.TestCase):
    def test_resumable_upload(self):
        root = Path(tempfile.mkdtemp())
        uploads, uid = ChatUploads(root), "a" * 32
        self.assertEqual(uploads.start(uid, "f.txt", 4)["offset"], 0)
        uploads.append(uid, 0, b"ab")
        with self.assertRaises(UploadConflict):
            uploads.append(uid, 0, b"ab")  # stale offset
        self.assertEqual(uploads.status(uid)["offset"], 2)
        with self.assertRaises(UploadConflict):
            uploads.reference(uid)
        self.assertTrue(uploads.append(uid, 2, b"cd")["complete"])
        ref = uploads.reference(uid)
        self.assertEqual((root / ref["rel"]).read_bytes(), b"abcd")
        with self.assertRaises(UploadConflict):
            uploads.start(uid, "other.txt", 4)

    def test_rejects_bad_names(self):
        with self.assertRaises(ValueError):
            ChatUploads(Path(tempfile.mkdtemp())).start("b" * 32, "../x", 1)


class Probe(unittest.TestCase):
    def test_challenge_roundtrip(self):
        root, pid, value = Path(tempfile.mkdtemp()), "c" * 32, "d" * 32
        probe_workspace(root, pid, "create", value)
        probe_workspace(root, pid, "respond")
        self.assertEqual(probe_workspace(root, pid, "check")["value"], value)
        probe_workspace(root, pid, "remove")
        self.assertEqual(list((root / ".aihub-setup").iterdir()), [])


class ReplyDetection(unittest.TestCase):
    def msgs(self, *pairs):
        return [{"role": r, "text": t} for r, t in pairs]

    def test_reply_after_marker(self):
        marker = Calls._marker("c1-abcd")
        snap = {"state": "idle", "messages": self.msgs(("user", "old"), ("assistant", "x"),
                                                         ("user", r"\[AIHub call c1-abcd from a] do it"),
                                                         ("tool", "ls"), ("assistant", "done!"))}
        r = Calls._reply_after(snap, marker)
        self.assertEqual((r["status"], r["reply"], r["tool_calls"]), ("done", "done!", 1))
        self.assertEqual(Calls._reply_after({**snap, "state": "busy"}, marker)["status"], "pending")
        self.assertTrue(Calls._reply_after({**snap, "state": "attention"}, marker)["waiting_on_prompt"])
        self.assertEqual(Calls._reply_after(snap, Calls._marker("c9-0000"))["status"], "missing")

    def test_screen_only_prompt_is_answerable(self):
        r = Calls._reply_after({"state": "attention", "messages": None, "screen": "Trust this folder?"}, "x")
        self.assertEqual(r["status"], "needs_input")
        self.assertTrue(r["waiting_on_prompt"])
        empty = Calls._reply_after({"state": "attention", "messages": [], "screen": "Trust this folder?"}, "x")
        self.assertEqual(empty, r)


class ChatSearch(unittest.TestCase):
    class Chats:
        async def participants(self, tid, node_allowed=None):
            return [{"id": "p1", "node": "n", "session": "tmux:%1", "kind": "tmux", "label": "Claude"}]

        async def read_for_search(self, tid, participant, *, limit, node_allowed=None):
            hint = task_context_hint(tid)
            return {"first": 0, "verified_idle": True, "messages": [
                {"role": "user", "text": f"fix the parser\n\n{hint}"},
                {"role": "assistant", "text": "looking"}, {"role": "assistant", "text": "The parser bug is fixed."},
                {"role": "user", "text": "thanks"}]}

    def test_search_and_quote(self):
        ctx = ChatContext(self.Chats())
        found = asyncio.run(ctx.search("T-1", "parser"))["results"]
        self.assertEqual([r["excerpt"] for r in found], ["The parser bug is fixed."])
        requests = asyncio.run(ctx.search("T-1", "", role="user"))["results"]
        self.assertNotIn("AIHub task context", " ".join(r["excerpt"] for r in requests))
        quoted = asyncio.run(ctx.resolve("T-1", [found[0]["ref"]]))
        self.assertIn("> The parser bug is fixed.", quoted)
        with self.assertRaises(ValueError):
            asyncio.run(ctx.resolve("T-1", [found[0]["ref"]], exclude_participant="p1"))


if __name__ == "__main__":
    unittest.main()
