"""Exercise discussion uploads through synthetic native CLIs and their real receipt checks."""
import unittest
from unittest.mock import AsyncMock

from aihub import followups
from aihub.chat_uploads import ChatUploads

if __package__:
    from . import test_relay_send as fixture
else:
    import test_relay_send as fixture


class DiscussionFileSend(unittest.IsolatedAsyncioTestCase):
    props = fixture.RelaySend.props
    keys = fixture.RelaySend.keys

    def configure(self, agent):
        fixture.RelaySend.configure(self, agent)
        self.pane["cwd"] = self.meta["cwd"]

    def setUp(self):
        fixture.RelaySend.setUp(self)
        self.root = self.home.resolve() / "workspace"
        self.client.cfg = {"workspace": str(self.root)}
        self.client.name = "mac"
        self.client.fetch_files = AsyncMock(side_effect=AssertionError("No download for local uploads"))
        uploads = ChatUploads(self.root)
        self.files = []
        for i, (name, data) in enumerate([("test image.png", b"\x89PNG\r\n\x1a\n"), ("notes.txt", b"text")]):
            key = str(i) * 32
            uploads.start(key, name, len(data))
            uploads.append(key, 0, data)
            self.files.append(uploads.reference(key))
        self.text = "[AIHub discussion d111111111111-1 · T-0001 · @reader]\n一起看一下"

    async def send(self, **kw):
        return await self.client.rpc_relay_send(fixture.SID, self.chat, self.text, files=self.files, **kw)

    async def test_every_agent_receives_one_verified_turn_with_both_paths(self):
        for agent, prompt, echo in (("codex", "» Ask Codex to do anything", ""),
                                    ("claude", "❯", "❯ [Pasted text #1 +18 lines]"),
                                    ("agy", "│ > Ask anything… │", "│ > [Pasted Content 908 chars] │")):
            with self.subTest(agent=agent):
                self.configure(agent)
                if agent == "agy":
                    self.text = self.text.replace("@reader", "reader")
                paths = [str(self.root / f["rel"]) for f in self.files]
                expected = followups.attachment_message(self.text, paths)
                frame = fixture.FRAME.replace("» Ask Codex to do anything", prompt)
                self.screen.side_effect = [frame] * (2 if agent == "claude" else 1) + [
                    frame.replace(prompt, echo or "» " + expected)]
                self.paste.reset_mock()
                self.run.reset_mock()
                result = await self.send()
                self.assertEqual(result["delivery"], "delivered")
                self.paste.assert_awaited_once_with("%8", expected)
                self.assertTrue(expected.startswith(self.text + "\n"))
                self.assertEqual(self.keys(), [("send-keys", "-t", "%8", "Enter")])
                check = await self.client.rpc_check_delivery(result["delivery_id"], recover=True)
                self.assertEqual(check["enter_count"], 1)
                self.assertTrue(check["ok"])

    async def test_private_remote_or_moved_conversation_never_gets_paths(self):
        self.client.name = "remote"
        self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.client.name = "mac"
        private = str(self.root.parent / "isolated" / "chat")
        self.meta["cwd"] = private
        self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.meta["cwd"] = "."
        self.pane["cwd"] = private
        self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.pane.update(cwd=".", conversation="codex:changed")
        self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()
        self.assertFalse(self.keys())

    async def test_bad_or_original_file_never_falls_back_to_plain_send(self):
        self.assertEqual((await self.send(queue_reply=True))["delivery"], "not_attempted")
        first = self.files[0]
        for bad in (dict(first, original_id="original"), dict(first, rel="../file"),
                    dict(first, size=42), dict(first, url="/fs/other")):
            self.files[0] = bad
            self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.files[0] = first
        (self.root / first["rel"]).write_bytes(b"badimage")
        self.assertEqual((await self.send())["delivery"], "not_attempted")
        self.paste.assert_not_awaited()
        self.assertFalse(self.keys())

    async def test_after_paste_different_conversation_does_not_receive_enter_or_second_paste(self):
        self.panes.side_effect = [[self.pane], [dict(self.pane, conversation="codex:changed")]]
        result = await self.send()
        self.assertEqual(result["delivery"], "unknown")
        self.assertFalse((await self.client.rpc_check_delivery(result["delivery_id"], recover=True))["ok"])
        self.paste.assert_awaited_once()
        self.assertFalse(self.keys())
