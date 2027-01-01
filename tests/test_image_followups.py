"""Completed synthetic uploads and simulated native terminals. No real CLI or network calls."""
import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from aihub import followups, tmux
from aihub.calls import Call
from aihub.hub import Hub
from aihub.isolation import check_message
from aihub.local_mac import MacNode
from aihub.node import Node
from aihub.task_chats import TaskChatConflict

UID = "abcdef01-2345-6789-abcd-ef0123456789"
SID = "tmux:%12"
PNG = b"\x89PNG\r\n\x1a\nfixture"


class ImageFollowups(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.hub = Hub(dict(workspace=str(self.home / "test workspace"), token="test"))
        self.rpc = AsyncMock(return_value={"ok": True})
        self.info = dict(cli_followups=True, claude_followups=True, image_followups=True)
        self.hub.nodes["mac"] = SimpleNamespace(info=self.info, ws=SimpleNamespace(closed=False), call=self.rpc)
        self.tid = self.hub.tasks.create(dict(title="test"))["id"]
        self.row = dict(id=uuid4().hex, node="mac", kind="tmux", agent="codex", session=SID,
                        binding="codex:" + UID, label="codex")
        self.hub.tasks.update(self.tid, {}, task_chats=[self.row])
        self.uid = self.upload()

    def upload(self, name="image.png", data=PNG):
        uid = uuid4().hex
        self.hub.chat_uploads.start(uid, name, len(data))
        for offset in range(0, len(data), 1024 * 1024):
            self.hub.chat_uploads.append(uid, offset, data[offset:offset + 1024 * 1024])
        return uid

    async def send(self, route="direct", **extra):
        payload = dict(text="", followup="steer", upload_ids=[self.uid])
        req = SimpleNamespace(match_info=dict(node="mac", session=SID, tid=self.tid), query={},
                              json=AsyncMock(return_value=payload), content_type="application/json")
        if route == "quick":
            payload["participant"] = self.row["id"]
        elif route == "task":
            req.query = dict(task_id=self.tid, participant=self.row["id"])
        else:
            payload["expected_chat"] = self.row["binding"]
        payload.update(extra)
        handler = self.hub.r_task_chat_message if route == "quick" else self.hub.r_send
        return json.loads((await handler(req)).body)

    async def test_empty_message_or_caption_with_distinct_uploaded_images(self):
        ids = [self.uid, self.upload("a.jpg", b"\xff\xd8\xff"), self.upload("b.JPEG", b"\xff\xd8\xff"),
               self.upload("c.WeBp", b"RIFF....WEBP"), self.upload("d.GIF", b"GIF89a")]
        for route, text, mode in (("quick", "", "steer"), ("direct", "review", "queue"), ("task", "", "queue")):
            self.assertEqual(await self.send(route, upload_ids=ids, text=text, followup=mode),
                             {"ok": True, "followup": mode})
            sent = self.rpc.call_args.kwargs
            self.assertEqual(sent["text"], text)
            self.assertEqual(sent["conversation"], self.row["binding"])
            self.assertEqual(sent["files"], [self.hub.chat_uploads.reference(uid) for uid in ids])

    async def test_file_capability_accepts_ordinary_uploads_in_all_composers(self):
        self.info["file_followups"] = True
        ids = [self.upload("研究 报告.pdf", b"%PDF-1.7"), self.upload(".gitignore", b""),
               self.upload("my archive.zip", b"PK\x03\x04"), self.upload("模型.数据", b"data"),
               self.upload("review.py", b"print(42)"), self.uid]
        for route, picks, text in [("quick", ids, ""), ("direct", ids[:1], ""), ("task", ids, "Read this")]:
            self.assertTrue((await self.send(route, upload_ids=picks, text=text))["ok"])
            self.assertEqual(self.rpc.call_args.kwargs["files"], [self.hub.chat_uploads.reference(i) for i in picks])
            self.assertEqual(self.rpc.call_args.kwargs["text"], text)

    async def test_invalid_batches_do_not_send_valid_files_or_the_caption(self):
        self.info["file_followups"] = True
        uid = self.upload("guide.md", b"content")
        for invalid in ([uid, uid], [uid, self.upload("photo.png", b"no image")], [uid, "missing"]):
            with self.assertRaises(ValueError):
                await self.send("task", text="partial", upload_ids=invalid)
        for extra in (dict(workspace_files=["note.txt"]), dict(references=["other"]), dict(text="/exit")):
            with self.assertRaises(ValueError):
                await self.send("direct", upload_ids=[uid], **extra)
        path = self.hub.root / self.hub.chat_uploads.reference(uid)["rel"]
        path.write_bytes(b"changed size")
        with self.assertRaises(ValueError):
            await self.send("quick", upload_ids=[uid])
        self.rpc.assert_not_awaited()

    async def test_non_images_or_incompatible_routes_never_reach_the_node(self):
        unfinished = uuid4().hex
        self.hub.chat_uploads.start(unfinished, "waiting.png", 20)
        for bad in (dict(upload_ids=[self.upload("wrong.jpg")]), dict(upload_ids=[self.upload("text.png", b"abc")]),
                    dict(upload_ids=[self.upload("note.txt")]), dict(upload_ids=[self.uid, self.uid]),
                    dict(upload_ids=[unfinished]), dict(upload_ids=["other"]), dict(upload_ids=[]),
                    dict(workspace_files=["other.png"]), dict(uploads=["x"]), dict(files=[{"path": "other"}]),
                    dict(references=[{"id": 1}]), dict(text="/quit"), dict(text="!interrupt")):
            for route in ("quick", "direct", "task"):
                with self.subTest(route=route, bad=bad), self.assertRaises(ValueError):
                    await self.send(route, **bad)
        self.info.pop("image_followups")
        with self.assertRaisesRegex(TaskChatConflict, "update the node"):
            await self.send()
        self.rpc.assert_not_awaited()
        self.assertTrue((await self.send(text="plain", upload_ids=[]))["ok"])
        self.assertNotIn("files", self.rpc.call_args.kwargs)

    async def test_original_anchor_and_guidance_marker_are_preserved(self):
        target = ("mac", SID)
        self.hub.tasks.update(self.tid, dict(assignee_node="mac", assignee_session=SID))
        self.hub.runner.phase[self.tid] = "running"
        run = Call("c1-aa00", 1, None, target, [target], "test", internal=True, task_id=self.tid)
        self.hub.calls.active[run.id] = run
        self.assertTrue((await self.send("quick", text="review the figure"))["ok"])
        sent = self.rpc.call_args.kwargs
        self.assertEqual(sent["anchor"], "[AIHub call c1-aa00 ")
        self.assertTrue(run.guidance.startswith("[AIHub guidance "))
        self.assertTrue(sent["text"].startswith(run.guidance))
        self.assertTrue(sent["text"].endswith("review the figure"))
        self.assertEqual(len(sent["files"]), 1)
        self.assertFalse(run.guiding)

    async def test_isolated_claude_only_receives_mapped_text_and_private_note(self):
        sid = uuid4().hex
        self.row.update(agent="claude", isolation_id=sid, binding="claude:" + UID)
        self.hub.tasks.update(self.tid, {}, task_chats=[self.row])
        record = dict(id=sid, binding=self.row["binding"], task=self.tid)
        calls = []
        iso = self.hub.isolation = SimpleNamespace(
            identify=lambda n, s: record, check_message=check_message,
            outgoing=Mock(side_effect=lambda n, s, t, **kw: calls.append("mapped") or t.replace("SiteA", "alias")),
            image_note=Mock(side_effect=lambda *a, **kw: calls.append("private") or "View image #1"))
        for route, text in (("direct", ""), ("task", "SiteA"), ("quick", "SiteA")):
            self.assertTrue((await self.send(route, text=text))["ok"])
            sent = self.rpc.call_args.kwargs
            self.assertNotIn("files", sent)
            self.assertNotIn(self.uid, json.dumps(sent))
            self.assertNotIn("image.png", json.dumps(sent))
            self.assertEqual(sent["text"], ("alias\n\n" if text else "") + "View image #1")
            iso.image_note.assert_called_with("mac", SID, [self.hub.chat_uploads.reference(self.uid)],
                                              binding=self.row["binding"])
        self.assertEqual(calls, ["mapped", "private"] * 3)
        self.info["file_followups"] = True
        for bad in (dict(text="def test(): pass"), dict(references=["other"]),
                    dict(upload_ids=[self.uid, self.upload("source.py", b"secret")]),
                    dict(upload_ids=[self.upload(data=PNG + bytes(4 * 1024 * 1024))])):
            with self.assertRaises(ValueError):
                await self.send("task", **bad)
        self.assertEqual(iso.image_note.call_count, 3)
        self.assertEqual(self.rpc.await_count, 3)

    def terminal(self, node_type=Node):
        node = node_type.__new__(node_type)
        node.cfg, node.inbox = dict(workspace=str(self.hub.root)), self.home / "inbox"
        node._conversation_open = asyncio.Lock()
        for module, func in ((followups.transcripts, "codex_home"), (followups.transcripts, "claude_home"),
                              (followups.antigravity, "home")):
            self.enterContext(patch.object(module, func, return_value=self.home))
        self.enterContext(patch.object(followups.transcripts, "resolve_conversation",
                                       side_effect=lambda c: dict(agent=c.partition(":")[0], cwd="/fixture")))
        self.ready = self.enterContext(patch.object(followups, "_ready", return_value=("%12", None)))
        self.enterContext(patch.object(followups, "_gemini_receipt", return_value="recorded"))
        self.paste = self.enterContext(patch.object(tmux, "paste"))
        self.keys = self.enterContext(patch.object(tmux, "run"))
        return node

    async def test_native_composer_receives_readable_absolute_path_and_two_busy_checks(self):
        node = self.terminal()
        files = [self.hub.chat_uploads.reference(self.uid)]
        path = self.hub.root / files[0]["rel"]
        for agent, mode, key in (("claude", "steer", "Enter"), ("codex", "queue", "Tab"), ("agy", "steer", "M-m")):
            self.ready.reset_mock()
            result = await node.rpc_followup(SID, agent + ":" + UID, "", mode, files=files)
            self.assertTrue(result["ok"])
            self.assertEqual(self.ready.await_count, 2)
            prompt = self.paste.await_args.args[1]
            self.assertIn("image", prompt)
            if mode == "steer":
                self.assertEqual(result["steer_digest"], hashlib.sha256(prompt.encode()).hexdigest())
            else:
                self.assertNotIn("steer_digest", result)
            self.assertEqual(Path(json.loads(prompt.splitlines()[-1])), path)
            self.assertEqual(self.ready.await_args.args[4], prompt)
            self.keys.assert_awaited_with("send-keys", "-t", "%12", key)
        self.keys.reset_mock()
        self.ready.side_effect = [("%12", None), followups.NotReady("turn changed")]
        result = await node.rpc_followup(SID, "codex:" + UID, "read", "steer", files=files)
        self.assertEqual(result["delivery"], "unknown")
        self.keys.assert_not_awaited()

    async def test_mac_accepts_files_and_images_but_never_pastes_the_contents(self):
        node = self.terminal(MacNode)
        ids = [self.upload("我的 报告.pdf", b"%PDF-1.7"), self.uid, self.upload("source.py", b"do_not_run()")]
        files = [self.hub.chat_uploads.reference(uid) for uid in ids]
        for agent, mode, key in (("codex", "steer", "Enter"), ("claude", "steer", "Enter"), ("agy", "queue", "Enter")):
            self.ready.reset_mock()
            result = await node.rpc_followup(SID, agent + ":" + UID, "", mode, files=files)
            self.assertTrue(result["ok"], result)
            self.assertEqual(self.ready.await_count, 2)
            prompt = self.paste.await_args.args[1]
            self.assertIn("attached files", prompt)
            self.assertNotIn("do_not_run", prompt)
            self.assertEqual([Path(json.loads(line)) for line in prompt.splitlines()[-len(ids):]],
                             [self.hub.root / item["rel"] for item in files])
            self.keys.assert_awaited_with("send-keys", "-t", "%12", key)

    async def test_file_path_checks_apply_to_private_changed_and_legacy_nodes(self):
        node = self.terminal()
        item = self.hub.chat_uploads.reference(self.upload("archive.zip", b"PK"))
        async def reject(record):
            result = await node.rpc_followup(SID, "claude:" + UID, "", "steer", files=[record])
            self.assertEqual(result["delivery"], "not_attempted")
        await reject(item)
        node.file_followups = True
        node._private_cwd = lambda cwd: True
        await reject(item)
        del node._private_cwd
        await reject(dict(item, name="other.zip"))
        await reject(dict(item, rel="projects/test/other.zip", url="/fs/projects/test/other.zip"))
        path = self.hub.root / item["rel"]
        moved = path.with_name("moved.zip")
        path.rename(moved)
        await reject(item)
        path.hardlink_to(moved)
        await reject(item)
        path.unlink()
        path.symlink_to(moved)
        await reject(item)
        self.paste.assert_not_awaited()
        self.keys.assert_not_awaited()

    async def test_changed_or_private_path_never_pasted(self):
        node = self.terminal()
        files = [self.hub.chat_uploads.reference(self.uid)]
        path = self.hub.root / files[0]["rel"]
        node._private_cwd = lambda cwd: True
        self.assertEqual((await node.rpc_followup(SID, "claude:" + UID, "read", "steer",
                                                  files=files))["delivery"], "not_attempted")
        del node._private_cwd
        forged = [dict(files[0], rel="projects/other/image.png", url="/fs/projects/other/image.png")]
        self.assertEqual((await node.rpc_followup(SID, "codex:" + UID, "read", "queue",
                                                  files=forged))["delivery"], "not_attempted")
        with patch.object(node, "fetch_files", side_effect=OSError("network unavailable")):
            self.assertEqual((await node.rpc_followup(SID, "codex:" + UID, "read", "queue",
                                                      files=files))["delivery"], "not_attempted")
        path.write_bytes(bytes(len(PNG)))
        self.assertEqual((await node.rpc_followup(SID, "codex:" + UID, "read", "queue",
                                                  files=files))["delivery"], "not_attempted")
        moved = path.with_name("other.png")
        path.rename(moved)
        moved.write_bytes(PNG)
        path.symlink_to(moved)
        with self.assertRaises(ValueError):
            await self.send()
        self.paste.assert_not_awaited()
