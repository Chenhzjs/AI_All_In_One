"""End-to-end local file reviews, with real mapping and synthetic terminals and projects."""
import ctypes
import os
import sys
import unittest
from unittest.mock import patch

from aihub import isolation

if __package__:
    from . import test_isolation as fixture
else:
    import test_isolation as fixture


class MappingRoundTrip(unittest.IsolatedAsyncioTestCase):
    # Reuse the fake pane and request transport without rediscovering the base suite.
    setUp = fixture.IsolationTest.setUp
    rpc = fixture.IsolationTest.rpc
    http = fixture.IsolationTest.http
    token = fixture.IsolationTest.token
    start = fixture.IsolationTest.start
    tool = fixture.IsolationTest.tool

    def route(self, row):
        return self.path + "/reviews/" + row["id"]

    async def share(self, path, excerpt=None):
        result = await self.tool("request_files", paths=[path])
        route = self.route(result["reviews"][-1])
        review = await self.http(route)
        request = {"revision": review["revision"]}
        if excerpt is not None:
            request["content"] = excerpt
        draft = await self.http(route + "/mapped", request)
        await self.http(route, dict(request, action="approve"))
        released = await self.tool("read_file", path=draft["mapped_path"])
        self.assertEqual(released["content"], draft["mapped_content"])
        return released["content"]

    async def setup_copy(self, hidden=""):
        await self.start()
        source = 'class ExampleCard:\n    pass\n'
        self.file.write_text(source + hidden)
        released = await self.share("sample.py", source)
        alias = released.split()[1].rstrip(":")
        self.assertRegex(alias, r"^AihX[0-9a-f]{16}Z$")
        self.assertNotIn("ExampleCard", released)
        return alias, released

    async def check_snapshot(self, path, expected):
        snapshots = []
        run = isolation.run_checks

        async def observe(files, name, kind):
            snapshots.append((files.snapshot(), name))
            return await run(files, name, kind)

        with patch.object(isolation, "run_checks", new=observe):
            check = await self.tool("run_checks", path=path, kind="test")
        self.assertEqual(snapshots, [(expected, path)])
        self.assertNotIn("ExampleCard", str(snapshots))
        self.assertNotIn("ExampleCard", check["output"])
        # The sandbox-only execution tests also run from a nested sandbox, where
        # macOS denies setting the child profile. The snapshot is tested on every OS.
        if (sys.platform == "darwin" and os.geteuid() != 0
                and not ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_check(os.getpid(), None, 0)):
            self.assertTrue(check["ok"], check)
            self.assertIn("Cache", check["output"])

    async def test_new_names_in_code_filenames_checks_and_another_session(self):
        alias, released = await self.setup_copy()
        path = f"test_{alias}.py"
        target = self.project / "test_ExampleCard.py"
        source = released + (
            f"class {alias}Cache({alias}): pass\n"
            "class FreshHelper: pass\n"
            f"def load_{alias}_info(): return {alias}Cache()\n"
        )
        script = (f"from sample import {alias}Cache, FreshHelper, load_{alias}_info\n"
                  f"assert isinstance(load_{alias}_info(), {alias}Cache)\nprint({alias}Cache.__name__)\n")
        for name, text in (("sample.py", source), (path, script)):
            await self.tool("write_file", path=name, content=text)
            self.assertEqual((await self.tool("read_file", path=name))["content"], text)
        await self.check_snapshot(path, {"sample.py": source, path: script})
        result = await self.tool("submit_files", paths=["sample.py", path])
        self.assertNotIn("ExampleCard", str(result))
        first, second = (self.route(row) for row in result["reviews"][-2:])
        review = await self.http(first)
        self.assertEqual(review["mapped_content"], source)
        self.assertEqual(review["working"], source.replace(alias, "ExampleCard"))
        self.assertEqual(review["content"], review["working"])
        self.assertNotIn("AihX", review["diff"])
        self.assertEqual({r["name"]: r["restored"] for r in review["introduced"]}, {
            alias + "Cache": "ExampleCardCache",
            f"load_{alias}_info": "load_ExampleCard_info",
            "FreshHelper": "FreshHelper",
        })
        self.assertNotIn("FreshHelper", self.file.read_text())
        self.assertFalse(target.exists())
        self.assertNotIn("FreshHelper", str(await self.http(self.path + "/mapping")))
        await self.http(first, {"action": "approve", "revision": review["revision"]})
        self.assertEqual(self.file.read_text(), source.replace(alias, "ExampleCard"))
        review = await self.http(second)
        self.assertEqual(review["mapped_path"], path)
        self.assertEqual(review["path"], target.name)
        self.assertEqual(review["mapped_content"], script)
        await self.http(second, {"action": "approve", "revision": review["revision"]})
        self.assertEqual(target.read_text(), script.replace(alias, "ExampleCard"))
        before = (await self.http(self.path + "/mapping"))["introduced"]
        self.assertIn({"name": "FreshHelper", "restored": "FreshHelper"}, before)
        self.assertIn({"name": path, "restored": target.name}, before)
        first_sid = self.sid
        await self.start(standalone=True)
        self.assertNotEqual(first_sid, self.sid)
        self.assertEqual((await self.tool("list_files"))["files"], [])
        await self.tool("read_file", True, path=path)
        self.assertEqual(await self.share("sample.py"), source)
        self.assertEqual(await self.share(path), script)
        self.assertEqual((await self.http(self.path + "/mapping"))["introduced"], before)

    async def test_unissued_unknown_or_damaged_alias_is_never_resolved(self):
        alias, _ = await self.setup_copy()
        await self.start(standalone=True)
        for token in (alias, "AihX0000000000000000Z", alias[:-1], alias.lower()):
            with self.subTest(token=token):
                await self.tool("write_file", True, path="copy.py", content=f"class {token}Cache: pass")
                await self.tool("request_files", True, paths=[f"tools/{token}.py"])
        self.assertEqual((await self.tool("list_files")), {"files": [], "reviews": []})

    async def test_lowercase_affixes_in_folder_file_and_identifier_stay_private(self):
        alias, released = await self.setup_copy()
        path = f"pkg{alias}core/test{alias}helpers.py"
        target = path.replace(alias, "ExampleCard")
        source = f"class new{alias}item: pass\nprint('Cache', new{alias}item.__name__)\n"
        written = await self.tool("write_file", path=path, content=source)
        self.assertEqual(written["path"], path)
        read = await self.tool("read_file", path=path)
        self.assertEqual(read, {"path": path, "content": source})
        self.assertNotIn("ExampleCard", str(await self.tool("list_files")))
        await self.check_snapshot(path, {"sample.py": released, path: source})
        submitted = await self.tool("submit_files", paths=[path])
        self.assertNotIn("ExampleCard", str(submitted))
        route = self.route(submitted["reviews"][-1])
        review = await self.http(route)
        self.assertEqual(review["path"], target)
        self.assertEqual(review["mapped_path"], path)
        await self.http(route, {"action": "approve", "revision": review["revision"]})
        self.assertEqual((self.project / target).read_text(), source.replace(alias, "ExampleCard"))
        await self.start(standalone=True)
        self.assertEqual(await self.share("sample.py"), released)
        self.assertEqual(await self.share(path), source)
        self.assertEqual((await self.tool("read_file", path=path))["path"], path)
        self.assertNotIn("ExampleCard", str(await self.tool("list_files")))

    async def test_wholly_new_folder_filename_and_class_keep_their_spelling(self):
        await self.start()
        path, source = "FreshPackage/FreshRunner.py", "class FreshHandler: pass\n"
        await self.tool("write_file", path=path, content=source)
        submitted = await self.tool("submit_files", paths=[path])
        route = self.route(submitted["reviews"][-1])
        review = await self.http(route)
        self.assertEqual((await self.http(self.path + "/mapping"))["introduced"], [])
        await self.http(route, {"action": "approve", "revision": review["revision"]})
        self.assertEqual((self.project / path).read_text(), source)
        await self.start(standalone=True)
        self.assertEqual(await self.share(path), source)
        self.assertEqual((await self.tool("list_files"))["files"], [path])

    async def test_derived_name_cannot_overwrite_unshared_declaration(self):
        alias, source = await self.setup_copy(hidden="class ExampleCardCache: pass\n")
        original = self.file.read_text()
        await self.tool("write_file", path="sample.py", content=source + f"class {alias}Cache: pass\n")
        item = (await self.tool("submit_files", paths=["sample.py"]))["reviews"][-1]
        with self.assertRaisesRegex(ValueError, "conflict"):
            await self.http(self.route(item))
        await self.http(self.route(item), {"action": "deny"})
        self.assertEqual(self.file.read_text(), original)
        self.assertEqual((await self.http(self.path + "/mapping"))["introduced"], [])

    async def test_two_spellings_cannot_collapse_to_one_name(self):
        alias, source = await self.setup_copy()
        content = source + f"class {alias}Cache: pass\nclass ExampleCardCache: pass\n"
        await self.tool("write_file", path="sample.py", content=content)
        item = (await self.tool("submit_files", paths=["sample.py"]))["reviews"][-1]
        with self.assertRaisesRegex(ValueError, "conflict"):
            await self.http(self.route(item))
        self.assertNotIn("Cache", self.file.read_text())

    async def test_only_accepted_names_are_saved(self):
        alias, source = await self.setup_copy()
        content = source + "class ReviewDraft: pass\nclass ChosenHelper: pass\n"
        await self.tool("write_file", path="sample.py", content=content)
        item = (await self.tool("submit_files", paths=["sample.py"]))["reviews"][-1]
        route = self.route(item)
        review = await self.http(route)
        self.assertEqual(len(review["introduced"]), 2)
        final = review["content"].replace("class ReviewDraft: pass\n", "")
        await self.http(route, {"action": "approve", "content": final, "revision": review["revision"]})
        self.assertNotIn(alias, self.file.read_text())
        self.assertEqual((await self.http(self.path + "/mapping"))["introduced"],
                         [{"name": "ChosenHelper", "restored": "ChosenHelper"}])
