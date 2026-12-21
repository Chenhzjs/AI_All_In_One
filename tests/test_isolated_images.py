"""Image follow-ups using a disposable MCP client and an in-memory tmux stand-in."""
import base64
import re
import unittest
from uuid import uuid4

from aihub.isolation import Isolation

if __package__:
    from . import test_isolation as fixtures
else:
    import test_isolation as fixtures


_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aYhsAAAAASUVORK5CYII=")


class IsolatedImages(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.IsolationTest.setUp
    http = fixtures.IsolationTest.http
    start = fixtures.IsolationTest.start
    tool = fixtures.IsolationTest.tool
    token = fixtures.IsolationTest.token

    async def rpc(self, method, **kw):
        if method == "followup":
            self.sent.append(kw)
            return dict(ok=True)
        return await fixtures.IsolationTest.rpc(self, method, **kw)

    async def asyncSetUp(self):
        await self.start()
        self.node.info.update(cli_followups=True, claude_followups=True, image_followups=True)
        self.live[0]["state"] = "busy"
        uid = uuid4().hex
        self.hub.chat_uploads.start(uid, "PrivateCustomer.png", len(_PNG))
        self.hub.chat_uploads.append(uid, 0, _PNG)
        self.files = await self.hub._followup_files(dict(upload_ids=[uid]))
        self.source = self.hub.root / self.files[0]["rel"]
        self.session = self.member["session"]
        self.binding = self.member["binding"]

    async def send(self, text=""):
        res = await self.hub.task_chats.followup(
            self.tid, self.member["id"], "mac", self.session, text, "steer", files=self.files)
        self.assertTrue(res["ok"])
        delivered = self.sent[-1]
        for private in ("PrivateCustomer", "inbox/", str(self.hub.root), "files", "upload_ids"):
            self.assertNotIn(private, str(delivered))
        return re.search(r"image:[0-9a-f]{32}", delivered["text"])[0]

    async def test_image_only_survives_restart_and_cannot_enter_code(self):
        ref = await self.send()
        self.hub.isolation = self.iso = Isolation(self.hub, self.data, self.iso.url)
        self.app = self.hub.app()
        params = dict(name="read_file", arguments=dict(path=ref))
        result = await self.http(self.mcp, dict(id=1, method="tools/call", params=params), self.secret)
        block, = result["result"]["content"]
        self.assertEqual((block["type"], block["mimeType"]), ("image", "image/png"))
        self.assertEqual(base64.b64decode(block["data"]), _PNG)
        self.assertNotIn(ref, str(await self.tool("list_files")))
        self.assertEqual({}, self.iso._files(self.iso.sessions[self.sid]).snapshot())
        await self.tool("write_file", True, path=ref, content="test")
        await self.tool("request_files", True, paths=[ref])
        await self.tool("read_file", True, path=ref + "/../../sample.py")

    async def test_other_agent_cannot_read_image_or_replace_it(self):
        ref = await self.send("Please compare PrivateCustomer")
        self.assertIn("AihX", self.sent[-1]["text"])
        self.source.write_bytes(_PNG[:-1] + b"A")
        await self.tool("read_file", True, path=ref)
        self.source.write_bytes(_PNG)
        await self.start(standalone=True)
        await self.tool("read_file", True, path=ref)

    async def test_grant_checks_session_size_header_and_links(self):
        def grant(files=self.files, binding=self.binding):
            return self.iso.image_note("mac", self.session, files, binding=binding)

        with self.assertRaises(ValueError):
            grant(binding="claude:" + str(uuid4()))
        for invalid in ({"rel": "projects/demo/sample.py"}, {"size": 4194305}):
            with self.assertRaises(ValueError):
                grant([{**self.files[0], **invalid}])
        self.source.write_bytes(b"x" * len(_PNG))
        with self.assertRaises(ValueError):
            grant()
        other = self.source.with_name("other.png")
        other.write_bytes(_PNG)
        self.source.unlink()
        self.source.symlink_to(other)
        with self.assertRaises(ValueError):
            grant()
        self.iso.revoke(self.sid)
        with self.assertRaises(ValueError):
            grant()
