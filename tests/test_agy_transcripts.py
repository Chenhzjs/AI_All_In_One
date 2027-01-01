"""Antigravity CLI transcript fixtures. No connection to a real agent or an account."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from uuid import uuid4

from aihub import antigravity, collaboration, transcripts
from aihub.calls import Calls


def request(text="问题"):
    return {"source": "USER_EXPLICIT", "type": "USER_INPUT", "step_index": 0, "status": "DONE",
            "created_at": "2026-07-01T00:00:00Z",
            "content": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>internal</ADDITIONAL_METADATA>"
                       "\n<USER_SETTINGS_CHANGE>private</USER_SETTINGS_CHANGE>"}


def reply(text="answer", status="DONE"):
    return {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "status": status,
            "created_at": "2026-07-01T00:00:01Z", "content": text, "thinking": "hidden",
            "tool_calls": [{"text": "employee data"}]}


def write(path, *records):
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")


class AntigravityTranscripts(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.base = Path(d.name).resolve()
        self.enterContext(mock.patch.object(Path, "home", return_value=self.base))
        self.enterContext(mock.patch.object(transcripts, "claude_home", return_value=self.base / "claude"))
        self.enterContext(mock.patch.object(transcripts, "codex_home", return_value=self.base / "codex"))
        self.cli = antigravity.home()
        self.cli.mkdir(parents=True)
        self.cwd = self.base / "shared folder 项目"
        self.cwd.mkdir()
        self.db = sqlite3.connect(self.cli / "conversation_summaries.db")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("""CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY, workspace_uris TEXT, title TEXT, status TEXT, not_fully_idle INTEGER,
            app_data_dir TEXT, source TEXT, parent_conversation_id TEXT, nesting_depth INTEGER)""")

    def seed(self, *, app="antigravity-cli", source="", parent="", prompt="问题"):
        tid = str(uuid4())
        with self.db:
            self.db.execute("INSERT INTO conversation_summaries VALUES (?,?,?,'IDLE',0,?,?,?,0)",
                            (tid, json.dumps([self.cwd.as_uri()]), "Chat", app, source, parent))
        path = self.cli / "brain" / tid / ".system_generated" / "logs" / "transcript_full.jsonl"
        path.parent.mkdir(parents=True)
        write(path, request(prompt), reply())
        return tid, path

    def test_native_index_exact_binding_and_history(self):
        a, path = self.seed()
        b, other = self.seed(prompt="another")
        self.seed(parent=a)
        self.seed(app="antigravity")
        self.seed(source="external")
        fallback = path.with_name("transcript.jsonl")
        write(fallback, request("fallback"))
        self.assertEqual(set(antigravity.catalog()), {a, b})
        self.assertEqual(transcripts.kind_of(str(path)), "agy")
        self.assertIsNone(transcripts.kind_of(str(fallback)))
        meta = transcripts.resolve_conversation(f"agy:{a}")
        self.assertEqual(meta, transcripts.conversation_from_path(str(path)))
        self.assertEqual((meta["path"], meta["cwd"], meta["prompt"]), (str(path), str(self.cwd), "问题"))
        self.assertEqual(transcripts.conversation_from_path(str(other))["conversation"], f"agy:{b}")
        self.assertEqual({h["id"] for h in transcripts.history()}, {a, b})
        with self.db:
            self.db.execute("UPDATE conversation_summaries SET title='renamed' WHERE conversation_id=?", (a,))
        self.assertEqual(transcripts.resolve_conversation(f"agy:{a}")["title"], "renamed")
        path.unlink()
        self.assertEqual(transcripts.resolve_conversation(f"agy:{a}")["path"], str(fallback))

    def test_message_filtering(self):
        _, path = self.seed()
        write(path, request("hello\nworld"), reply(), dict(reply(), source="SYSTEM", step_index=2),
              dict(request(), type="SYSTEM_MESSAGE", step_index=3), dict(reply(""), step_index=4),
              dict(request(), content="<USER_REQUEST>\nincomplete", step_index=5),
              dict(reply("unreviewed", "CANCELLED"), step_index=6), None)
        tr = transcripts.read(path, "agy")
        self.assertEqual([(m["role"], m["text"]) for m in tr.messages],
                         [("user", "hello\nworld"), ("assistant", "answer")])
        self.assertEqual(tr.page(since=1)["messages"], tr.messages[-1:])
        self.assertEqual(tr.draft, "")
        self.assertNotIn("hidden", json.dumps(tr.messages))

    def test_draft_rewrite_truncation_and_incomplete_tail(self):
        _, path = self.seed()
        write(path, request(), reply("par", "IN_PROGRESS"))
        tr = transcripts.read(path, "agy")
        revision = tr.page()["messages_revision"]
        self.assertEqual((tr.draft, len(tr.messages)), ("par", 1))
        write(path, request(), reply("foo", "IN_PROGRESS"))
        self.assertEqual(transcripts.read(path, "agy").draft, "foo")
        with path.open("a") as out:
            out.write(json.dumps(reply()))
        self.assertEqual(len(transcripts.read(path, "agy").messages), 1)
        with path.open("a") as out:
            out.write("\n" + json.dumps(reply()) + "\n")
        tr.refresh()
        self.assertEqual((tr.draft, len(tr.messages), tr.messages[-1]["text"]), ("", 2, "answer"))
        self.assertEqual(tr.page()["messages_revision"], revision)
        write(path, request(), reply("edited"))
        tr.refresh()
        self.assertNotEqual(tr.page()["messages_revision"], revision)
        write(path, request("new"))
        self.assertEqual([m["text"] for m in tr.refresh()], ["new"])
        replacement = self.cli / "replacement.jsonl"
        write(replacement, request("different"), reply())
        replacement.replace(path)
        self.assertEqual(tr.refresh()[0]["text"], "different")

    def test_only_public_draft_and_current_turn_tool_labels_are_live(self):
        _, path = self.seed()
        tool = dict(reply(""), tool_calls=[dict(name="run_command", args="do not publish")])
        pending = dict(reply("公开片段", "STREAMING"), step_index=2, tool_calls=[
            dict(name="read_file", args={"path": "private/path"}), dict(name="read_file"),
            dict(name="custom-name/private")])
        raw = dict(type="GENERIC", source="MODEL", status="RUNNING", content="private output", step_index=3)
        write(path, request(), tool, tool, pending, raw)
        tr = transcripts.read(path, "agy")
        self.assertEqual(tr.draft, "公开片段")
        self.assertEqual(tr.activity, "4 tool calls · Run command → Read file ×2 → Tool")
        self.assertEqual(len(tr.messages), 1)
        self.assertNotIn("private", str(tr.page()))
        self.assertNotIn("公开片段", str(tr.page()))
        self.assertNotIn("activity", tr.page())
        write(path, request(), tool, dict(pending, status="DONE", content="完成"), raw)
        tr.refresh()
        self.assertEqual(tr.draft, "")
        self.assertEqual([m["text"] for m in tr.messages], ["问题", "完成"])
        write(path, request(), tool, dict(request("下一轮"), step_index=4))
        tr.refresh()
        self.assertEqual((tr.draft, tr.activity), ("", ""))

    def test_tool_progress_is_visible_but_not_a_relay_answer(self):
        _, path = self.seed()
        marker = "[AIHub question example]"
        prompt = request(marker + "\n检查菜单")
        progress = dict(reply("正在检查菜单"), tool_calls=[{"name": "read_file"}])
        write(path, prompt, progress)
        tr = transcripts.read(path, "agy")
        page = dict(tr.page(), session={"agent": "agy"}, state="idle")
        message = page["messages"][-1]
        self.assertEqual((message["role"], message["text"], message["phase"]),
                         ("assistant", "正在检查菜单", "commentary"))
        self.assertEqual(page["gemini_work"][0]["count"], 1)
        self.assertNotIn("hidden", str(page))
        result = Calls._reply_after(page, marker)
        self.assertEqual((result["status"], result["reply"]), ("pending", ""))
        self.assertEqual(collaboration._exchange_turn(page, marker, "agy"), ("检查菜单", "", False))
        interrupted = dict(page, messages=page["messages"] + [{"role": "user", "text": "另一个问题"}])
        self.assertEqual(collaboration._exchange_turn(interrupted, marker, "agy"), ("检查菜单", "", True))

        write(path, prompt, progress, dict(reply("菜单正常"), step_index=3, tool_calls=[]))
        tr.refresh()
        page.update(tr.page())
        result = Calls._reply_after(page, marker)
        self.assertEqual((result["status"], result["reply"]), ("done", "菜单正常"))
        self.assertEqual(collaboration._exchange_turn(page, marker, "agy"), ("检查菜单", "菜单正常", False))
        self.assertEqual(Calls._reply_after(dict(page, state="busy"), marker)["status"], "pending")
        for agent in ("claude", "codex"):
            other = dict(page, session={"agent": agent})
            self.assertEqual(Calls._reply_after(other, marker)["reply"], "正在检查菜单\n\n菜单正常")

    def test_display_groups_bind_to_the_user_and_never_advance_message_cursors(self):
        _, path = self.seed()
        calls = [
            dict(name="update_steps", args={"steps": [
                {"title": "核对手机界面", "status": "done"},
                {"title": "检查页面卡片", "status": "in_progress"},
                {"title": "运行测试", "status": "pending"}]}),
            dict(name="read_file", args={"Path": "/Users/example/web/page.js"}),
            dict(name="run_command", args={"CommandLine": "bash /repo/demo-env.sh restart"}),
        ]
        batch = dict(reply(""), tool_calls=calls)
        output = dict(type="GENERIC", source="MODEL", status="DONE", content="private output")
        rows = [request(), batch, batch, dict(output, step_index=2), dict(output, step_index=3),
                dict(output, step_index=4, status="RUNNING", created_at="2026-07-01T00:01:14Z")]
        write(path, *rows)
        tr = transcripts.read(path, "agy")
        page = tr.page(since=1)
        work, = page["gemini_work"]
        self.assertEqual((work["at"], work["count"], work["failed"], work["elapsed_s"]), (0, 3, 0, 74))
        self.assertEqual([a["detail"] for a in work["actions"]], ["", "page.js", "bash demo-env.sh restart"])
        self.assertEqual(work["actions"][-1]["status"], "running")
        self.assertEqual(work["steps"], calls[0]["args"]["steps"])
        self.assertEqual(page["messages"], [])
        self.assertEqual(page["total"], 1)
        write(path, *rows, dict(rows[-1], status="DONE", exit_code=1))
        tr.refresh()
        poll = tr.page(since=1)
        corrected, = poll["gemini_work"]
        self.assertEqual((corrected["id"], corrected["count"], corrected["failed"]), (work["id"], 3, 1))
        self.assertEqual(corrected["actions"][-1]["status"], "failed")
        self.assertEqual(corrected["actions"][-1]["exit_code"], 1)
        self.assertEqual(poll["messages_revision"], page["messages_revision"])
        self.assertEqual(len(tr.messages), 1)
        self.assertNotIn("page.js", str(tr.messages))
        write(path, request(), dict(batch, status="CANCELLED"))
        tr.refresh()
        cleared = tr.page(since=1)
        self.assertEqual((cleared["gemini_work_from"], cleared["gemini_work"]), (0, []))
        self.assertEqual(cleared["messages_revision"], page["messages_revision"])

    def test_progress_history_and_new_turn_are_separate_after_reload(self):
        _, path = self.seed()
        plan = dict(reply(""), tool_calls=[dict(name="update_steps", args={"steps": [
            {"title": "First", "status": "done"}]})])
        new = dict(request("Next"), step_index=5)
        rows = [request(), plan, dict(reply("Completed"), step_index=4), new]
        write(path, *rows)
        tr = transcripts.read(path, "agy")
        first, = tr.page(before=2)["gemini_work"]
        self.assertEqual(tr.page(since=3)["gemini_work"], [])
        self.assertEqual(tr.activity, "")
        write(path, *rows, dict(reply(""), step_index=6, tool_calls=[
            dict(name="run_command", args={"CommandLine": ".venv/bin/python demo/check_sample.py"})]))
        tr.refresh()
        second, = tr.page(since=3)["gemini_work"]
        self.assertEqual((second["at"], second["steps"]), (2, []))
        self.assertEqual(second["actions"][0]["detail"], "python check_sample.py")
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(tr.page(since=1)["gemini_work"], [first, second])
        self.assertEqual(tr.page(limit=1)["gemini_work"], [second])
        self.assertEqual(tr.page(before=2)["gemini_work"], [first])
        restored = transcripts.AntigravityTranscript(path)
        restored.refresh()
        self.assertEqual(restored.page()["gemini_work"], [first, second])
        write(path, request("Later"))
        restored.refresh()
        self.assertEqual(restored.page()["gemini_work"], [])

    def test_no_tool_outputs_commands_credentials_or_hidden_fields_in_display(self):
        _, path = self.seed()
        synthetic = "private"
        assignment = "=".join(("API_KEY", synthetic))
        cmd = f"cd /private/project && .venv/bin/lint-imports && python -m pytest --password {synthetic}"
        calls = [
            dict(name="run_command", args={"CommandLine": cmd, "toolSummary": "private"}),
            dict(name="run_command", args={"CommandLine": f"curl 'https://hidden.example/?key={synthetic}'"}),
            dict(name="read_file", args={"Path": "/private/project/.env.local"}),
            dict(name="edit_file", args={"Path": "/private/project/概览.css", "Edits": ["private"]}),
            dict(name="call_mcp_tool", args={"ServerName": "aihub", "ToolName": "ask_agent",
                                              "Arguments": {"text": "private"}}),
            dict(name="update_steps", args={"steps": [
                {"title": f"Review {assignment}", "status": "pending"},
                {"title": "Open /Users/private/document", "status": "in_progress"}]}),
            dict(name="custom/private", args={"message": "hidden"}),
        ]
        write(path, request(), dict(reply(""), tool_calls=calls, thought="hidden"),
              dict(type="GENERIC", step_index=2, source="MODEL", status="ERROR",
                   content="private output", error="hidden"))
        page = transcripts.read(path, "agy").page()
        work, = page["gemini_work"]
        self.assertEqual(work["failed"], 1)
        self.assertEqual([action["detail"] for action in work["actions"]],
                         ["cd → lint-imports → python -m pytest", "curl", "", "概览.css", "aihub · ask_agent", "", ""])
        for value in ("private", "hidden", ".env", "API_KEY", "toolSummary", "Arguments", "Edits", "thought"):
            self.assertNotIn(value, str(page))

    def test_sparse_malformed_and_interrupted_batches_cannot_borrow_results(self):
        _, path = self.seed()
        calls = [None, {"name": "read_file", "args": []}, {"name": "run_command", "args": {"CommandLine": "'" }}]
        write(path, request(), dict(reply(""), tool_calls=calls),
              dict(type="GENERIC", step_index=4, source="MODEL", status="ERROR", exit_code=1),
              dict(request(""), step_index=5), dict(reply(""), step_index=6, tool_calls=calls),
              dict(reply(""), step_index=7, source="SYSTEM", tool_calls=calls))
        tr = transcripts.read(path, "agy")
        work, = tr.page()["gemini_work"]
        self.assertEqual(work["count"], 2)
        self.assertEqual(work["failed"], 0)
        self.assertEqual({a["status"] for a in work["actions"]}, {"unknown"})
        self.assertEqual(tr.activity, "")

    def test_long_turn_bounds_detail_but_retains_counts_and_failed_updates_do_not_replace_plan(self):
        _, path = self.seed()
        def plan(title):
            return dict(name="update_steps", args={"steps": [dict(title=title, status="done")]})
        batch = dict(reply(""), tool_calls=[plan("Verified"), plan("Rejected")] + [{"name": "read_file"}] * 90)
        write(path, request(), batch,
              dict(type="GENERIC", source="MODEL", status="DONE", step_index=2),
              dict(type="GENERIC", source="MODEL", status="ERROR", step_index=3))
        tr = transcripts.read(path, "agy")
        work, = tr.page()["gemini_work"]
        self.assertEqual(work["steps"], [dict(title="Verified", status="done")])
        self.assertEqual((work["count"], work["failed"], len(work["actions"])), (92, 1, 80))

    def test_reject_unknown_uuids_links_and_unindexed_paths(self):
        tid, path = self.seed()
        for bogus in [f"agy:../{tid}", f"agy:{uuid4()}", f"agy:{tid.upper()}", f"other:{tid}"]:
            with self.assertRaises(ValueError):
                transcripts.resolve_conversation(bogus)
        external = self.base / "external.jsonl"
        path.replace(external)
        path.symlink_to(external)
        self.assertIsNone(transcripts.kind_of(str(path)))
        self.assertIsNone(antigravity.lookup(tid))
        with self.assertRaises(ValueError):
            transcripts.read(path, "agy")
        path.unlink()
        external.replace(path)
        with self.db:
            self.db.execute("DELETE FROM conversation_summaries")
        self.assertIsNone(transcripts.kind_of(str(path)))
        self.assertEqual(transcripts.history(), [])


if __name__ == "__main__":
    unittest.main()
