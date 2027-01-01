"""Gemini image previews. Use disposable CLI files and no real conversations."""
import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from aihub import antigravity, chat_images
from aihub.hub import COOKIE, Hub


PNG = b"\x89PNG\r\n\x1a\nfirst"


@unittest.skipUnless(os.name == "posix", "Gemini chat image previews require the local POSIX adapter")
class ChatImages(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=self.root))
        self.thread = str(uuid4())
        self.conversation = "agy:" + self.thread
        self.folder = antigravity.home() / "brain" / self.thread
        self.log = self.folder / ".system_generated" / "logs" / "transcript_full.jsonl"
        self.log.parent.mkdir(parents=True)
        self.log.touch()
        self.summaries = {self.thread: {"id": self.thread, "conversation": self.conversation, "agent": "agy"}}
        self.enterContext(patch.object(antigravity, "_summaries", return_value=self.summaries))
        self.image = self.folder / "review.png"
        self.image.write_bytes(PNG)
        self.token = uuid4().hex

    def page(self, target):
        return {"session": {"kind": "tmux", "agent": "agy"}, "first": 0, "total": 1,
                "messages": [{"role": "assistant", "text": f"2. 见 [预览]({target})。"}]}

    def url(self):
        target = self.image.as_uri()
        result = chat_images.annotate(self.page(target), self.token, transcript=str(self.log))
        return result["messages"][0]["chat_images"][target]

    async def fetch(self, url, method="GET", token=None):
        return await chat_images.serve(make_mocked_request(method, url), token or self.token)

    async def test_hub_requires_local_scope_and_logged_in_get_or_head(self):
        hub = Hub({"workspace": str(self.root / "workspace"), "token": self.token})
        app = hub.app()
        target = self.image.as_uri()
        page = dict(self.page(target), transcript=str(self.log))
        self.assertEqual(await hub._chat_images("local", page), page)
        with self.assertRaises(web.HTTPNotFound):
            await hub.r_chat_image(make_mocked_request("GET", self.url()))
        hub.local_resume_node = "local"
        self.assertEqual(await hub._chat_images("remote", page), page)
        for attrs in ({"isolation_id": "private"}, {"agent": "codex"}):
            other = dict(page, session=dict(page["session"], **attrs))
            self.assertEqual(await hub._chat_images("local", other), other)
        allowed = await hub._chat_images("local", page)
        url = allowed["messages"][0]["chat_images"][target]
        for method in ("GET", "HEAD"):
            request = make_mocked_request(method, url, app=app)
            route = await app.router.resolve(request)
            with self.assertRaises(web.HTTPUnauthorized):
                await hub.auth_mw(request, route.handler)
            logged_in = request.clone(headers={"Cookie": f"{COOKIE}={self.token}"})
            response = await hub.auth_mw(logged_in, route.handler)
            self.assertEqual(response.status, 200)

    async def test_only_assistant_links_in_the_original_conversation(self):
        target = self.image.as_uri()
        page = self.page(target)
        page["messages"] += [dict(page["messages"][0], role=role) for role in ("user", "tool")]
        page["total"] = len(page["messages"])
        original = copy.deepcopy(page)
        enhanced = chat_images.annotate(page, self.token, transcript=str(self.log))
        self.assertEqual(page, original)
        self.assertEqual([m["text"] for m in enhanced["messages"]], [m["text"] for m in page["messages"]])
        url = enhanced["messages"][0]["chat_images"][target]
        self.assertTrue(url.startswith("/api/chat-image?"))
        self.assertNotIn(self.token, url)
        self.assertNotIn(str(self.root), url)
        for item in enhanced["messages"][1:]:
            self.assertFalse(item.get("chat_images"))
        for method in ("GET", "HEAD"):
            response = await self.fetch(url, method)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.content_type, "image/png")
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(response.headers["Content-Security-Policy"], "sandbox")
            self.assertEqual(response.content_length, len(PNG))
            self.assertEqual(response.body, PNG if method == "GET" else b"")

    async def test_multiple_links_and_signed_target(self):
        second = self.folder / "comparison.jpg"
        second.write_bytes(b"\xff\xd8\xffsample")
        page = self.page(self.image.as_uri())
        page["messages"][0]["text"] += f'\n3. [笔记](file:///notes.md) 见 [比较图](<{second.as_uri()}> "比较")。'
        result = chat_images.annotate(page, self.token, transcript=str(self.log))
        images = result["messages"][0]["chat_images"]
        self.assertEqual(set(images), {self.image.as_uri(), second.as_uri()})
        jpeg = await self.fetch(images[second.as_uri()])
        self.assertEqual((jpeg.body, jpeg.content_type), (second.read_bytes(), "image/jpeg"))
        original = images[self.image.as_uri()]
        altered = original.replace(self.image.name, second.name)
        self.assertNotEqual(original, altered)
        with self.assertRaises(web.HTTPNotFound):
            await self.fetch(altered)

    async def test_saved_chat_requires_verified_index_and_handles_encoded_names(self):
        image = self.folder / "测试 图表.png"
        image.write_bytes(PNG)
        target = image.as_uri()
        page = self.page(target)
        page["messages"][0]["text"] = f"![图表]({target})"
        result = chat_images.annotate(page, self.token, conversation=self.conversation)
        url = result["messages"][0]["chat_images"][target]
        self.assertEqual((await self.fetch(url)).body, PNG)
        self.summaries.clear()
        unavailable = chat_images.annotate(page, self.token, conversation=self.conversation)
        self.assertFalse(unavailable["messages"][0].get("chat_images"))
        with self.assertRaises(web.HTTPNotFound):
            await self.fetch(url)

    def test_unverified_or_mismatched_conversation(self):
        page = self.page(self.image.as_uri())
        for source in ({}, {"transcript": str(self.image)}, {"conversation": "codex:" + self.thread},
                       {"conversation": "agy:" + str(uuid4())}):
            with self.subTest(source=source):
                result = chat_images.annotate(page, self.token, **source)
                self.assertFalse(result["messages"][0].get("chat_images"))

    def test_cannot_authorize_other_chats_hidden_files_or_parent_paths(self):
        other = self.folder.parent / str(uuid4()) / self.image.name
        hidden = self.log.parent / self.image.name
        outside = self.root / self.image.name
        for file in (other, hidden, outside):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(PNG)
        foreign = self.image.as_uri().replace("file://", "file://example.invalid")
        for target in (other.as_uri(), hidden.as_uri(), outside.as_uri(), foreign,
                       self.folder.as_uri() + "/%2e%2e/" + self.thread + "/review.png"):
            with self.subTest(target=target):
                result = chat_images.annotate(self.page(target), self.token, transcript=str(self.log))
                self.assertFalse(result["messages"][0].get("chat_images"))

    async def test_tampered_missing_or_disguised_file_is_unavailable(self):
        url = self.url()
        with self.assertRaises(web.HTTPNotFound):
            await self.fetch(url, token=uuid4().hex)
        with self.assertRaises(web.HTTPNotFound):
            await self.fetch("/api/chat-image")
        self.image.write_bytes(b"<html>not an image</html>")
        with self.assertRaises(web.HTTPNotFound):
            await self.fetch(url)
        self.image.unlink()
        with self.assertRaises(web.HTTPNotFound):
            await self.fetch(url)

    async def test_invalid_image_bytes_cannot_be_displayed_under_a_fresh_url(self):
        self.image.write_bytes(b"<html>not an image</html>")
        target = self.image.as_uri()
        page = chat_images.annotate(self.page(target), self.token, transcript=str(self.log))
        url = page["messages"][0].get("chat_images", {}).get(target)
        if url:
            with self.assertRaises(web.HTTPNotFound):
                await self.fetch(url)

    async def test_same_name_replacement_uses_latest_image(self):
        before = self.url()
        first = await self.fetch(before)
        self.assertEqual(first.body, PNG)
        info = self.image.stat()
        replacement = self.image.with_suffix(".new")
        updated = PNG[:-5] + b"later"
        replacement.write_bytes(updated)
        os.utime(replacement, ns=(info.st_atime_ns, info.st_mtime_ns))
        replacement.replace(self.image)
        after = self.url()
        self.assertNotEqual(before, after)
        latest = await self.fetch(after)
        self.assertEqual(latest.body, updated)
        head = await self.fetch(before, "HEAD")
        self.assertNotEqual(first.headers["X-AIHub-File-Version"], head.headers["X-AIHub-File-Version"])
        self.assertEqual(latest.headers["X-AIHub-File-Version"], head.headers["X-AIHub-File-Version"])

    async def test_size_checked_at_issue_and_again_on_read(self):
        url = self.url()
        with patch.object(chat_images, "_LIMIT", len(PNG) - 1):
            page = chat_images.annotate(self.page(self.image.as_uri()), self.token, transcript=str(self.log))
            self.assertFalse(page["messages"][0].get("chat_images"))
            with self.assertRaises(web.HTTPNotFound):
                await self.fetch(url)

    async def test_old_url_does_not_follow_links(self):
        url = self.url()
        outside = self.root / "other.png"
        outside.write_bytes(PNG)
        for link in (self.image.symlink_to, self.image.hardlink_to):
            self.image.unlink()
            link(outside)
            with self.assertRaises(web.HTTPNotFound):
                await self.fetch(url)
