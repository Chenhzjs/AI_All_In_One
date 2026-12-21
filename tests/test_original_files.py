"""Mac file references through actual upload, delivery and follow-up handlers. No user files or windows."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from aihub import followups, mac_picker, tmux
from aihub.local_mac import MacHub, MacNode, local_mcp

SID = "tmux:%1"
THREAD = "abcde123-4567-89ab-cdef-0123456789ab"


class OriginalFilesTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        data = self.tmp / "service"
        data.mkdir()
        cfg = dict(workspace=str(data / "workspace"), token="web", mcp=local_mcp("agent", {}))
        self.hub = MacHub(cfg, data)
        self.app = self.hub.app()
        folder = self.tmp / 'Project "原件"'
        folder.mkdir()
        self.doc, self.pic = folder / "报告 v1.pdf", folder / "示例.png"
        self.doc.write_bytes(b"%PDF-test private bytes")
        self.pic.write_bytes(b"\x89PNG\r\n\x1a\npixels")
        self.pane = dict(id=SID, kind="tmux", agent="codex", is_agent=True, cwd=str(folder),
                         transcript="/mock/rollout-123-" + THREAD + ".jsonl", state="idle")
        self.node = MacNode.__new__(MacNode)
        self.node.cfg = cfg
        self.node.inbox = data / "inbox"
        self.node.original_files = self.hub.original_files
        self.node._conversation_open = asyncio.Lock()
        self.node.rpc_list_sessions = AsyncMock(side_effect=lambda: [dict(self.pane)])
        self.info = dict(cli_followups=True, claude_followups=True, file_followups=True,
                         image_followups=True, original_files=True, tmux=True)
        self.hub.nodes["mac"] = SimpleNamespace(info=self.info, ws=SimpleNamespace(closed=False), call=self.rpc)
        self.pick = self.enterContext(patch.object(mac_picker, "choose_originals",
                                                   return_value=[str(self.doc), str(self.pic)]))
        self.run = self.enterContext(patch.object(tmux, "run", return_value="codex"))
        self.enterContext(patch.object(tmux, "capture", return_value=""))
        self.enterContext(patch.object(tmux, "conversation_terminal_state", return_value="idle"))
        self.send = self.enterContext(patch.object(tmux, "send"))
        self.paste = self.enterContext(patch.object(tmux, "paste"))

    async def rpc(self, method, timeout=None, **kw):
        return await getattr(self.node, "rpc_" + method)(**kw)

    async def request(self, path, body, token="web"):
        req = make_mocked_request("POST", path, app=self.app, headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + token})
        req._read_bytes = json.dumps(body).encode()
        req._match_info = await self.app.router.resolve(req)
        response = await self.hub.auth_mw(req, req.match_info.handler)
        return json.loads(response.body)

    async def choose(self):
        result = await self.request("/api/local-files/pick", dict(session=SID))
        return result["files"]

    async def attach(self, ids, **kwargs):
        req = SimpleNamespace(match_info=dict(node="mac", session=SID), query={}, content_type="application/json",
                              json=AsyncMock(return_value=dict(upload_ids=ids, **kwargs)))
        return json.loads((await self.hub.r_send(req)).body)

    async def test_native_original_files_in_normal_chat_do_not_make_copies(self):
        chosen = await self.choose()
        self.assertEqual([row["path"] for row in chosen], [str(self.doc), str(self.pic)])
        for f in chosen:
            self.assertRegex(f["id"], "^local-[a-f0-9]{32}$")
        result = await self.attach([row["id"] for row in chosen])
        self.assertTrue(result["ok"])
        prompt = self.send.await_args.args[1]
        self.assertEqual([json.loads(line) for line in prompt.splitlines()[-2:]], [str(self.doc), str(self.pic)])
        self.assertNotIn("private bytes", prompt)
        self.assertEqual(list((self.hub.root / "inbox").rglob("*")), [])
        self.assertFalse(self.hub.chat_uploads.directory.exists())

    async def test_both_kinds_share_one_message_in_attachment_order_for_busy_and_idle(self):
        a, b = await self.choose()
        uid = uuid4().hex
        self.hub.chat_uploads.start(uid, "pasted.png", self.pic.stat().st_size)
        self.hub.chat_uploads.append(uid, 0, self.pic.read_bytes())
        copy = self.hub.root / self.hub.chat_uploads.reference(uid)["rel"]
        ids = [a["id"], uid, b["id"]]
        expected = [str(self.doc), str(copy), str(self.pic)]
        self.assertEqual((await self.attach(ids, text="Review"))["files"], expected)
        self.pane["state"] = "busy"
        for agent, mode in (("codex", "steer"), ("agy", "queue"), ("claude", "steer")):
            self.pane["agent"] = agent
            a, b = await self.choose()
            with (patch.object(followups, "submit_key", return_value="Enter"),
                  patch.object(followups.transcripts, "resolve_conversation",
                               return_value=dict(agent=agent, cwd=str(self.tmp))),
                  patch.object(followups, "_gemini_receipt", return_value="recorded") as receipt,
                  patch.object(followups, "_ready", return_value=("%1", None)) as ready):
                res = await self.attach([a["id"], uid, b["id"]], followup=mode, expected_chat=agent + ":" + THREAD)
                self.assertTrue(res["ok"])
                if agent == "agy":
                    self.assertEqual(res["delivery"], "recorded")
                    self.assertEqual(receipt.await_args.args[-1], self.paste.await_args.args[1])
                self.assertEqual(ready.await_count, 2)
            prompt = self.paste.await_args.args[1]
            self.assertEqual([json.loads(line) for line in prompt.splitlines()[-3:]], expected)
        self.assertEqual(list((self.hub.root / "inbox").rglob("*.png")), [copy])

    async def test_browser_hints_require_name_size_timestamp_and_path(self):
        hint = dict(path=str(self.pic), name=self.pic.name, size=self.pic.stat().st_size,
                    lastModified=self.pic.stat().st_mtime_ns // 1_000_000)
        rows = [hint, dict(hint, name=self.doc.name), dict(hint, size=5), dict(hint, lastModified=0),
                dict(hint, path=self.pic.name), dict(hint, path="https://example.com/pic.png"), {}]
        res = await self.request("/api/local-files/match", dict(session=SID, files=rows))
        self.assertEqual(res["files"][0]["path"], str(self.pic))
        self.assertEqual(res["files"][1:], [None] * 6)
        self.pick.assert_not_awaited()

    async def test_cancel_authentication_and_target_change(self):
        self.pick.return_value = []
        self.assertEqual(await self.choose(), [])
        for token in ("agent", "invalid"):
            with self.assertRaises(web.HTTPUnauthorized):
                await self.request("/api/local-files/pick", dict(session=SID), token)
        self.pick.assert_awaited_once()
        self.node.rpc_list_sessions.side_effect = [[dict(self.pane)], [dict(self.pane, transcript="/changed")]]
        self.pick.return_value = [str(self.pic)]
        with self.assertRaisesRegex(ValueError, "chat changed"):
            await self.choose()
        self.assertFalse(self.node.original_files.refs)

    async def test_changed_expired_and_wrong_recipient_fail_before_delivery(self):
        a, b = await self.choose()
        ids = [a["id"], b["id"]]
        for dest in (("other", SID), ("mac", "tmux:%7"), ("mac", "gui:test")):
            with self.assertRaises(ValueError):
                await self.hub._device_files(ids, node=dest[0], session=dest[1])
        for bad in ([str(self.doc)], ["local-" + "0" * 32], [a["id"], a["id"]]):
            with self.assertRaises(ValueError):
                await self.attach(bad)
        self.pane["transcript"] += "-new"
        with self.assertRaises(ValueError):
            await self.attach(ids)
        self.pane["transcript"] = self.pane["transcript"].removesuffix("-new")
        self.doc.write_bytes(b"updated")
        with self.assertRaises(ValueError):
            await self.attach(ids)
        self.pic.rename(self.pic.with_suffix(".old"))
        with self.assertRaises(ValueError):
            await self.attach([b["id"]])
        with patch("aihub.original_files._LIFETIME", 0), self.assertRaisesRegex(ValueError, "expired"):
            await self.attach(ids)
        self.send.assert_not_awaited()
        self.paste.assert_not_awaited()

    async def test_no_originals_in_isolated_or_private_paths(self):
        a, _ = await self.choose()
        for unsafe in (self.doc.parent, self.tmp / "bad\nname", self.tmp / "service" / "access-token",
                       self.tmp / "symlink"):
            if unsafe.name == "symlink":
                unsafe.symlink_to(self.doc)
            elif not unsafe.is_dir():
                unsafe.touch()
            self.pick.return_value = [str(unsafe)]
            with self.assertRaises(ValueError):
                await self.choose()
        self.pane.update(agent="claude", cwd=str(self.hub.isolation.base / "agent" / "cli"))
        with self.assertRaises(ValueError):
            await self.choose()
        with self.assertRaises(ValueError):
            await self.attach([a["id"]])
        self.send.assert_not_awaited()
        self.paste.assert_not_awaited()
