"""Native Codex Desktop continuation files, using only synthetic logs and a temporary state index."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID

from aihub import codex_history as history, transcripts

CHAT, NEXT, THIRD, OTHER = (str(UUID(int=i)) for i in range(1, 5))


def line(record):
    return (json.dumps(record, ensure_ascii=False) + "\n").encode()


def message(role, text, **fields):
    kind = "input_text" if role == "user" else "output_text"
    return line(dict(type="response_item", payload=dict(
        type="message", role=role, content=[dict(type=kind, text=text)], **fields)))


def cutoff(parent, count, previous=0):
    """Offsets are local UTF-8 byte positions. Ordinals include earlier segments and session headers."""
    lines = parent.read_bytes().splitlines(keepends=True)
    return dict(thread_id=parent.stem[-36:], end_ordinal_exclusive=previous + count,
                end_byte_offset=len(b"".join(lines[:count])))


def texts(page):
    return [m["text"] for m in page["messages"]]


class Continuations(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(transcripts, "codex_home", return_value=self.home))
        (self.home / "session_index.jsonl").write_bytes(line(dict(id=CHAT, thread_name="页面计划")))
        self.root = self.rollout(16, [
            message("user", "初稿"), message("assistant", "第一版", phase="final_answer"),
            message("user", "Discarded request"), message("assistant", "Discarded answer")])
        self.base = cutoff(self.root, 3)

    def rollout(self, day, rows, *, uid=CHAT, suffix="", base=None, **fields):
        folder = self.home / f"sessions/2026/12/{day}"
        folder.mkdir(parents=True, exist_ok=True)
        ident = f"{uid}_{suffix}" if suffix else uid
        path = folder / f"rollout-2026-12-{day}T12-00-00-{ident}.jsonl"
        meta = dict(id=uid, session_id=uid, history_mode="paginated", source="vscode",
                    originator="Codex Desktop", thread_source="user")
        if base is not None:
            meta["history_base"] = base
        path.write_bytes(line(dict(type="session_meta", payload={**meta, **fields})) + b"".join(rows))
        os.utime(path, (day, day))
        return path

    def select(self, path):
        with closing(sqlite3.connect(self.home / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS threads (id TEXT PRIMARY KEY, rollout_path TEXT)")
            db.execute("INSERT OR REPLACE INTO threads VALUES (?, ?)", (CHAT, str(path)))

    def test_single_link_follows_the_continuation_and_append(self):
        original = history.read(CHAT)
        tail = self.rollout(17, [message("user", "新问题"), message("assistant", "hidden", phase="commentary"),
                                 message("assistant", "新版答案", phase="final_answer")], suffix=NEXT, base=self.base)
        with patch.object(history, "_messages", return_value=None):
            item, = history.browse()
            self.assertEqual(item, dict(id=CHAT, source="desktop", title="页面计划", mtime=17))
            self.assertEqual(history.describe(CHAT), item)
            self.assertEqual(history.search("页面"), [item])
            self.assertEqual(history.search(NEXT), [])
            self.assertEqual(history.search("新版答案"), [])
            metadata = history.live_metadata([CHAT, NEXT])
            self.assertEqual(set(metadata), {CHAT})
            self.assertEqual(metadata[CHAT]["updated"], 17)
        with self.assertRaises(ValueError):
            history.read(NEXT)
        page = history.read(CHAT, limit=3)
        self.assertEqual((page["first"], page["total"], page["has_more"]), (1, 4, True))
        self.assertEqual(texts(page), ["第一版", "新问题", "新版答案"])
        self.assertEqual(texts(history.read(CHAT, before=page["first"])), ["初稿"])
        self.assertEqual(history.search("新版答案", content=True)[0]["id"], CHAT)
        for query in ("Discarded", "hidden"):
            self.assertEqual(history.search(query, content=True), [])
        self.assertNotEqual(original["lineage"], page["lineage"])
        self.assertEqual(metadata[CHAT]["lineage"], page["lineage"])
        self.assertEqual(metadata[CHAT]["revision"], page["revision"])
        with tail.open("ab") as stream:
            stream.write(message("user", "继续更新"))
        os.utime(tail, (17, 17))
        newest = history.read(CHAT, limit=1)
        self.assertEqual(texts(newest), ["继续更新"])
        self.assertEqual(newest["lineage"], page["lineage"])
        self.assertNotEqual(newest["revision"], page["revision"])
        self.assertEqual(history.live_metadata([CHAT])[CHAT]["revision"], newest["revision"])

    def test_third_segment_follows_the_second_by_suffix_and_cumulative_ordinal(self):
        second = self.rollout(17, [message("user", "第二问"), message("assistant", "Dropped")],
                              suffix=NEXT, base=self.base)
        base = cutoff(second, 2, previous=self.base["end_ordinal_exclusive"])
        self.rollout(18, [message("assistant", "新结果")], suffix=THIRD, base=base)
        self.assertEqual([item["id"] for item in history.browse()], [CHAT])
        self.assertEqual(texts(history.read(CHAT)), ["初稿", "第一版", "第二问", "新结果"])
        self.assertEqual(history.search("Dropped", content=True), [])

    def test_two_tips_require_the_native_selection_even_when_the_other_one_is_newer(self):
        chosen = self.rollout(17, [message("user", "Chosen")], suffix=NEXT, base=self.base)
        other = self.rollout(18, [message("user", "Other branch")], suffix=THIRD, base=self.base)
        with self.assertRaises(ValueError):
            history.read(CHAT)
        self.select(self.rollout(15, [message("user", "Unrelated")], uid=OTHER))
        with self.assertRaises(ValueError):
            history.read(CHAT)
        self.select(chosen)
        first = history.read(CHAT)
        self.assertEqual(texts(first), ["初稿", "第一版", "Chosen"])
        self.assertEqual(history.browse()[0]["mtime"], 17)
        self.assertEqual(history.search("Other branch", content=True), [])
        self.select(other)
        second = history.read(CHAT)
        self.assertNotEqual(first["lineage"], second["lineage"])
        self.assertEqual(texts(second), ["初稿", "第一版", "Other branch"])

    def test_another_conversations_data_cannot_be_joined_by_filename_or_index(self):
        other = self.rollout(15, [message("user", "Unrelated")], uid=OTHER)
        for fields in (dict(base=cutoff(other, 2)), dict(base=self.base, id=OTHER),
                       dict(base=self.base, session_id=OTHER)):
            with self.subTest(fields=fields):
                self.select(self.rollout(17, [message("user", "Wrong chat")], suffix=NEXT, **fields))
                with self.assertRaises(ValueError):
                    history.read(CHAT)

    def test_selected_continuation_must_not_be_a_symlink(self):
        child = self.rollout(17, [message("user", "Content")], suffix=NEXT, base=self.base)
        outside = child.rename(self.home / "outside.jsonl")
        child.symlink_to(outside)
        self.select(child)
        with self.assertRaises(ValueError):
            history.read(CHAT)

    def test_ambiguous_parent_is_rejected(self):
        self.rollout(15, [message("user", "Wrong root")])
        self.select(self.rollout(17, [message("user", "Continuation")], suffix=NEXT, base=self.base))
        with self.assertRaises(ValueError):
            history.read(CHAT)

    def test_attachment_envelope_stays_private_in_continuation(self):
        parts = [dict(type="input_text", text="请看看"),
                 dict(type="input_text", text='<image name="photo" path="/private/attachment.png">'),
                 dict(type="input_image", image_url="data:image/png;base64,not-visible"),
                 dict(type="input_text", text="</image>")]
        self.rollout(17, [line(dict(type="response_item", payload=dict(type="message", role="user", content=parts)))],
                     suffix=NEXT, base=self.base)
        self.assertEqual(texts(history.read(CHAT, limit=1)), ["请看看"])
        self.assertEqual(history.search("attachment.png", content=True), [])

    def test_reject_invalid_byte_or_record_cutoffs(self):
        for change in (dict(end_byte_offset=-1), dict(end_byte_offset=self.root.stat().st_size + 1),
                       dict(end_byte_offset=self.base["end_byte_offset"] - 1),
                       dict(end_ordinal_exclusive=2), dict(end_ordinal_exclusive=True)):
            with self.subTest(change=change):
                self.select(self.rollout(17, [message("user", "New")], suffix=NEXT, base={**self.base, **change}))
                with self.assertRaises(ValueError):
                    history.read(CHAT)
