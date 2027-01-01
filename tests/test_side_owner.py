"""Only attached Codex /side children can disambiguate an existing tmux pin."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from aihub import tmux, transcripts


class SideOwner(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(transcripts, "codex_home", return_value=self.home))
        self.folder = self.home / "sessions/2026/01/01"
        self.folder.mkdir(parents=True)
        self.parent = str(uuid4())
        self.pin = self.rollout(self.parent, thread_source="user")
        self.child = self.side()

    def rollout(self, ident, **changes):
        payload = dict(id=ident, source="cli", originator="codex-tui", cwd=str(self.home))
        payload.update(changes)
        path = self.folder / f"rollout-2026-01-01T11-00-00-{ident}.jsonl"
        path.write_text(json.dumps(dict(type="session_meta", payload=payload)) + "\n")
        return str(path)

    def side(self, **changes):
        opts = dict(thread_source="tui_side_chat", attached_thread=True,
                    forked_from_id=self.parent, history_base={"thread_id": self.parent})
        return self.rollout(str(uuid4()), **(opts | changes))

    def files(self, *extra):
        return {42: {("codex", path) for path in (self.pin, self.child, *extra)}}

    async def test_verified_pin_survives_switch_and_return(self):
        self.enterContext(patch.object(tmux.sys, "platform", "darwin"))
        self.enterContext(patch.object(tmux, "available", return_value=True))
        self.enterContext(patch.object(tmux, "_process_table", return_value={42: (1, "codex")}))
        self.enterContext(patch.object(tmux, "_open_chats", return_value=self.files(self.side())))
        row = f"%3\tcodex\t0\t0\t42\t{self.home}\tcodex\t0\t0\tcodex\t{self.pin}\t0\t\t1"
        self.enterContext(patch.object(tmux, "run", return_value=row))
        capture = self.enterContext(patch.object(tmux, "capture"))
        for footer in ("Side 1/2 from main · ⌃c to stop & leave", "⌃/ for side"):
            capture.return_value = f"────\n› Ask Codex to do anything\n────\n? for shortcuts · {footer}"
            pane, = await tmux.list_panes(verify_conversations=True)
            self.assertTrue(pane["conversation_alive"])
            self.assertFalse(pane.get("pin_only"))
            self.assertEqual(pane["conversation"], "codex:" + self.parent)
            self.assertEqual(pane["transcript"], self.pin)

    def test_no_guessing_by_path_or_process(self):
        for pin in (None, self.child, self.side()):
            self.assertIsNone(tmux._owned_chat("codex", self.home, [42], self.files(), pinned=pin))
        split = {42: {("codex", self.pin)}, 43: {("codex", self.child)}}
        self.assertIsNone(tmux._owned_chat("codex", self.home, [42, 43], split, pinned=self.pin))

    def test_generic_forks_mismatched_metadata_and_unrelated_writers_block_binding(self):
        for change in (dict(thread_source="user"), dict(attached_thread=False), dict(forked_from_id=str(uuid4())),
                       dict(history_base=None), dict(history_base={"thread_id": str(uuid4())}),
                       dict(cwd=str(self.folder)), dict(source="vscode")):
            with self.subTest(change=change):
                files = self.files(self.side(**change))
                self.assertIsNone(tmux._owned_chat("codex", self.home, [42], files, pinned=self.pin))
        extra = self.rollout(str(uuid4()), thread_source="user")
        self.assertIsNone(tmux._owned_chat("codex", self.home, [42], self.files(extra), pinned=self.pin))
