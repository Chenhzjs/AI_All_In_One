"""Synthetic history only. A query must opt into searching message bodies."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID

from aihub import codex_history as history, transcripts

ID, OTHER = (str(UUID(int=i)) for i in (1, 2))


def message(role, text, **fields):
    kind = "input_text" if role == "user" else "output_text"
    return {"type": "response_item", "payload": dict(type="message", role=role, content=[dict(type=kind, text=text)],
                                                        **fields)}


class LocalHistory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.enterContext(patch.object(transcripts, "codex_home", return_value=self.home))
        self.folder = self.home / "sessions/2026/12/16"
        self.folder.mkdir(parents=True)
        self.archive = self.home / "archived_sessions"
        self.archive.mkdir()

    def rollout(self, uid=ID, rows=(), *, title="样例 Demo UI", folder=None, **fields):
        path = (folder or self.folder) / f"rollout-2026-12-16T10-00-00-{uid}.jsonl"
        meta = dict(id=uid, thread_source="user", source="vscode", originator="Codex Desktop", cwd="/not-exported")
        head = dict(type="session_meta", payload={**meta, **fields})
        path.write_text("".join(json.dumps(d) + "\n" for d in (head, *rows)))
        if title:
            with (self.home / "session_index.jsonl").open("a") as f:
                f.write(json.dumps(dict(id=uid, thread_name=title)) + "\n")
        return path

    def test_browse_all_is_newest_first_without_reading_messages(self):
        ids = [str(UUID(int=i)) for i in range(1, 36)]
        for i, uid in enumerate(ids):
            path = self.rollout(uid, title=None if i == 0 else f"Chat {i}",
                                folder=self.archive if i == 0 else self.folder,
                                rows=[message("user", "not for display")])
            os.utime(path, (100 + i, 100 + i))
        self.rollout(str(UUID(int=40)), thread_source="auto_review")
        self.rollout(str(UUID(int=41)), source={"subagent": {}})
        # Iterating this sentinel would fail even if the public text were omitted from the response.
        with patch.object(history, "_messages", return_value=None):
            items = history.browse()
        self.assertEqual([item["id"] for item in items], ids[::-1])
        self.assertTrue(all(set(item) == {"id", "title", "source", "mtime"} for item in items))
        self.assertIn("Untitled", items[-1]["title"])

    def test_title_or_id_lookup_does_not_scan_messages(self):
        self.rollout(rows=[message("user", "hidden discussion")])
        self.rollout(OTHER, title="Sample Demo UI data", source="cli", originator="codex-tui")
        with patch.object(history, "_messages", return_value=None):
            entry, = history.search("样例   DEMO ui")
            self.assertEqual(entry, history.describe(ID))
            self.assertEqual(set(entry), {"id", "title", "source", "mtime"})
            self.assertEqual(entry["source"], "desktop")
            self.assertEqual(history.search(OTHER)[0]["source"], "cli")
            self.assertEqual(history.search("hidden discussion"), [])
            self.assertEqual(len(history.search("ui", limit=1)), 1)

    def test_appended_cli_turn_updates_latest_page_and_preserves_older_cursor(self):
        path = self.rollout(source="cli", originator="codex-tui", rows=[
            message("user", "Earlier"), message("assistant", "Answer", phase="final_answer")])
        start = history.read(ID, limit=1)
        with patch.object(history, "_messages", return_value=None):
            self.assertEqual(history.live_metadata([ID])[ID]["revision"], start["revision"])
        with path.open("a") as f:
            for row in [
                message("user", "<environment_context>private</environment_context>"),
                message("user", "Latest request"),
                dict(type="event_msg", payload=dict(type="user_message", message="Latest request")),
                message("assistant", "private", phase="commentary"),
                message("assistant", "private", channel="analysis"),
                dict(type="response_item", payload=dict(type="function_call_output", output="private")),
                dict(message("assistant", "Latest answer", phase="final_answer"), timestamp="2026-12-17T01:22:33Z"),
                dict(type="event_msg", payload=dict(type="agent_message", message="Latest answer")),
            ]:
                f.write(json.dumps(row) + "\n")
        os.utime(path, (start["mtime"], start["mtime"]))
        page = history.read(ID, limit=2)
        self.assertNotEqual(page["revision"], start["revision"])
        self.assertEqual(history.live_metadata([ID])[ID]["revision"], page["revision"])
        self.assertEqual((page["total"], page["first"], page["has_more"]), (4, 2, True))
        self.assertEqual([m["text"] for m in page["messages"]], ["Latest request", "Latest answer"])
        self.assertEqual(page["messages"][1]["ts"], "2026-12-17T01:22:33Z")
        self.assertEqual([m["text"] for m in history.read(ID, before=page["first"])["messages"]],
                         ["Earlier", "Answer"])
        self.assertEqual([m["text"] for m in history.read(ID, before=start["first"])["messages"]], ["Earlier"])

    def test_live_metadata_uses_only_exact_unique_authorized_ids(self):
        self.rollout()
        self.rollout(OTHER)
        self.assertEqual(set(history.live_metadata([OTHER, "*", ""])), {OTHER})
        self.assertEqual(set(history.live_metadata([ID, OTHER])), {ID, OTHER})
        self.rollout(folder=self.archive)
        self.assertEqual(history.live_metadata([ID]), {})
        self.assertEqual(set(history.live_metadata([ID, OTHER])), {OTHER})
        self.rollout(OTHER, source={"subagent": {}})
        self.assertEqual(history.live_metadata([OTHER]), {})

    def test_only_public_text_is_searchable(self):
        self.rollout(rows=[
            message("developer", "private"), message("system", "private"),
            message("user", "# AGENTS.md instructions for /private"),
            message("user", "<environment_context>private</environment_context>"),
            message("user", "<app-context>private</app-context>"),
            message("user", "Question\n[AIHub task status] private"),
            message("assistant", "private", phase="commentary"),
            message("assistant", "private", channel="analysis"),
            message("assistant", "private", recipient="tool"),
            dict(type="response_item", payload=dict(type="reasoning", text="private")),
            dict(type="response_item", payload=dict(type="function_call", name="private")),
            dict(type="event_msg", payload=dict(type="agent_message", message="private")),
            message("assistant", "Public answer", phase="final_answer")])
        self.assertEqual(history.search("private", content=True), [])
        self.assertEqual(history.search("public", content=True)[0]["snippet"], "Public answer")
        result = history.read(ID)
        self.assertEqual([m["text"] for m in result["messages"]], ["Question", "Public answer"])
        self.assertNotIn("private", json.dumps(result))

    def test_task_brief_and_scope_are_not_user_messages(self):
        prefix = "[AIHub task T-0002] private\n\nTask file: /private\nScope: private\n\n"
        footer = "\n[AIHub task context: T-0002] private\nprivate"
        self.rollout(source="cli", originator="codex-tui", rows=[
            message("user", prefix + "Don't start on the task yet. Reply only with Ready" + footer),
            message("user", prefix + "User request" + footer)])
        self.assertEqual([m["text"] for m in history.read(ID)["messages"]], ["User request"])
        self.assertFalse(history.search("private", content=True))

    def test_untitled_and_archived_legacy_cli(self):
        event = dict(type="event_msg", payload=dict(type="user_message", message="Legacy CLI question"))
        self.rollout(rows=[event], folder=self.archive, title=None, source="cli", originator="codex_cli_rs")
        self.assertIn("Untitled", history.describe(ID)["title"])
        self.assertFalse(history.search("Legacy"))
        self.assertEqual(history.search("Legacy", content=True)[0]["id"], ID)
        self.assertEqual(history.read(ID)["messages"][0]["text"], "Legacy CLI question")

    def test_redacts_titles_messages_and_snippets(self):
        token = "-".join(("sk", "proj", "x" * 28))
        bearer, api_key, password = ("sample" + c * 8 for c in "abc")
        env = "=".join(("OPENAI_API_KEY", api_key))
        self.rollout(title=f"Access {token}", rows=[
            message("user", f"Bearer {bearer} {env}"),
            message("assistant", f"Safe content {token} password: {password}")])
        output = json.dumps([history.search("Safe", content=True), history.read(ID)])
        for secret in (bearer, api_key, password, token):
            self.assertNotIn(secret, output)
        self.assertIn("[redacted]", output)
        self.assertFalse(history.search(token))

    def test_exclude_nonuser_and_ambiguous_sources(self):
        for fields in [dict(source={"subagent": {}}), dict(thread_source="auto_review"), dict(model="codex-auto-review"),
                       dict(originator="unknown"), dict(id=OTHER)]:
            self.rollout(**fields)
            with self.assertRaises(ValueError):
                history.read(ID)
            self.assertEqual(history.search("Demo"), [])
        self.rollout()
        self.rollout(folder=self.archive)
        self.assertFalse(history.search(ID))
        with self.assertRaises(ValueError):
            history.describe(ID)

    def test_path_validation(self):
        path = self.rollout()
        outside = path.rename(self.home / "wrong.jsonl")
        path.symlink_to(outside)
        self.assertFalse(history.search("UI"))
        for bad in (str(path), "../escape", "*", None, ID):
            with self.assertRaises(ValueError):
                history.read(bad)
        path.unlink()
        self.folder.rmdir()
        self.folder.symlink_to(self.home)
        outside.rename(self.home / path.name)
        with self.assertRaises(ValueError):
            history.describe(ID)

    def test_bounded_paging_skips_large_and_incomplete_records(self):
        rows = [message("user", str(i)) for i in range(10)]
        rows.insert(2, message("assistant", "x" * 4096))
        file = self.rollout(rows=rows)
        with file.open("a") as f:
            f.write("{broken}\n" + json.dumps(message("user", "partial")))
        with patch.object(history, "_LINE_BYTES", 512), patch.object(history, "_PAGE_CHARS", 3):
            page = history.read(ID)
            self.assertEqual((page["total"], page["first"], page["has_more"]), (10, 7, True))
            prior = history.read(ID, before=page["first"], limit=2)
            self.assertEqual([m["text"] for m in prior["messages"]], ["5", "6"])
            self.assertFalse(history.read(ID, before=0)["messages"])

    def test_validation(self):
        for bad in ("", " ", "x" * 241, None):
            with self.assertRaises(ValueError):
                history.search(bad)
        with self.assertRaises(ValueError):
            history.search("test", content="false")
        with self.assertRaises(ValueError):
            history.read(ID, before=-1)
        with self.assertRaises(ValueError):
            history.read(ID, limit=0)
