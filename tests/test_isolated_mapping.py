"""Project aliases, disclosure, delivery and restart boundaries. Synthetic data only."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import unittest

from aiohttp import web

from aihub.isolated_mapping import ProjectMaps
from aihub.isolation import Isolation

if __package__:
    from . import test_isolation as fixtures
else:
    import test_isolation as fixtures


class Names(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.maps = ProjectMaps(root / "maps")
        self.state = dict(id="a" * 32, project="sampleproject", directory=[14, 29])

    def test_boundaries_and_round_trip(self):
        original = "客户 Sample / SampleClient / get_Sample_data / mySampleAccount / Samples / 内部代号：示例乙"
        with self.maps.open(self.state) as book:
            book.register(["Sample"], book.revision())
            book.discover(original, message=True)
            alias = book.encode("Sample")
            self.assertRegex(alias, "^AihX[a-f0-9]{16}Z$")
            mapped = book.encode(original)
            self.assertIn(alias + "Client", mapped)
            self.assertIn("get_" + alias + "_data", mapped)
            self.assertIn("my" + alias + "Account", mapped)
            self.assertIn("Samples", mapped)
            self.assertNotIn("示例乙", mapped)
            self.assertEqual(book.restore(mapped), original)
            self.assertEqual(book.restore(alias + "Cache"), "SampleCache")
            self.assertEqual(book.encode("request_files and submit_files"), "request_files and submit_files")

    def test_references_before_a_declaration_reuse_compound_name(self):
        with self.maps.open(self.state) as book:
            book.register(["ExampleCard"], book.revision())
            alias = book.encode("ExampleCard")
            script = "print(newExampleCarditem())"
            self.assertEqual(book.release("use.py", script)[1], f"print(new{alias}item())")
            book.discover("Look at newExampleCarditem", message=True)
            self.assertEqual(book.encode(script), f"print(new{alias}item())")
            self.assertEqual(book.restore(book.encode(script)), script)

    def test_durable_private_file_and_project_separation(self):
        sample = "mail ops@demo.example on demo.example.internal in /Users/sampleuser/src. 项目代号：示例甲"
        with self.maps.open(self.state) as book:
            book.discover(sample, message=True)
            encoded = book.encode(sample)
        for value in ("ops@demo.example", "demo.example.internal", "sampleuser", "示例甲"):
            self.assertNotIn(value, encoded)
        f, = self.maps.root.glob("*.json")
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        self.assertEqual(f.parent.stat().st_mode & 0o777, 0o700)
        other = dict(self.state, id="b" * 32)
        with ProjectMaps(self.maps.root).open(other) as book:
            with self.assertRaises(ValueError):
                book.restore(encoded)
            self.assertEqual(encoded, book.restore(encoded, strict=False))
            self.assertEqual(encoded, book.encode(sample))
            self.assertEqual(book.restore(encoded), sample)
        other = dict(project="sampleproject", directory=[14, 30], id="c" * 32)
        with self.maps.open(other) as book:
            book.discover(sample, message=True)
            self.assertNotEqual(book.encode(sample), encoded)
            with self.assertRaises(ValueError):
                book.restore(encoded)
        self.assertEqual(len(list(self.maps.root.glob("*.json"))), 2)

    def test_damaged_dictionary_does_not_send_plaintext(self):
        with self.maps.open(self.state) as book:
            alias = book.encode("sampleproject")
        target, = self.maps.root.glob("*.json")
        target.write_text(target.read_text().replace(alias, "changed"))
        with self.assertRaises(ValueError), self.maps.open(self.state):
            self.fail("Accepted an altered mapping")
        target.unlink()
        with self.assertRaises(ValueError), self.maps.open(self.state):
            self.fail("Silently regenerated an existing dictionary")

    def test_concurrent_session_registration(self):
        def task(i):
            state = dict(self.state, id=f"{i:032x}")
            with self.maps.open(state) as book:
                book.register(["Sample", f"Private{i}"], book.revision())
                return book.encode("Sample")
        with ThreadPoolExecutor(max_workers=5) as pool:
            aliases = set(pool.map(task, range(12)))
        self.assertEqual(len(aliases), 1)
        with self.maps.open(self.state) as book:
            self.assertEqual(len(book.entries), 14)

    def test_mixed_new_names_are_staged_then_approved(self):
        with self.maps.open(self.state) as book:
            token = book.encode("sampleproject")
            raw = f"class {token}Cache: pass\nclass AddedService: pass\n"
            book.stage("config.py", raw)
            book.discover("Check AddedService", message=True)
            self.assertEqual(book.encode("AddedService"), "AddedService")
            self.assertFalse(book.introduced)
            names = book.proposed("config.py", "", raw, "", new_file=True)
            book.accept("config.py", book.restore(raw), names)
        with self.maps.open(dict(self.state, id="b" * 32)) as book:
            self.assertEqual(book.introduced["sampleprojectCache"], token + "Cache")
            self.assertEqual(book.introduced["AddedService"], "AddedService")
            self.assertEqual(book.release("config.py", book.restore(raw, strict=False).replace(token, "sampleproject"))[1], raw)


class MappingAPI(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.IsolationTest.setUp
    rpc = fixtures.IsolationTest.rpc
    http = fixtures.IsolationTest.http
    token = fixtures.IsolationTest.token
    start = fixtures.IsolationTest.start
    tool = fixtures.IsolationTest.tool

    async def test_real_launch_and_matching_history(self):
        prompt = "请检查 SampleCache 和 /Users/sampleuser/docs，联系 ops@demo.example"
        pane = await self.http("/api/launch", dict(node="mac", preset="claude", project="demo",
                                                   isolated=True, prompt=prompt))
        state = self.iso.sessions[pane["isolation_id"]]
        sent = self.launched[-1]["prompt"].split("\n", 1)[1]
        self.assertNotIn("SampleCache", sent)
        self.assertNotIn("sampleuser", sent)
        self.assertNotIn("ops@", sent)
        self.assertEqual(self.iso.outgoing("mac", pane["id"], prompt, binding=state["binding"]), sent)
        with self.assertRaises(ValueError):
            self.iso.outgoing("mac", pane["id"], prompt, binding="claude:other")
        page = dict(screen=sent, messages=[dict(role="assistant", text=sent)], title=sent, prompt=sent)
        restored = Isolation(self.hub, self.data, self.iso.url)
        result = restored.restore_page("mac", "", page, binding=state["binding"])
        self.assertEqual(result["messages"][0]["text"], prompt)
        self.assertEqual(result["title"], prompt)
        self.assertEqual(result["screen"], sent)
        self.assertEqual(page["messages"][0]["text"], sent)
        self.assertEqual(restored.restore_page("mac", "tmux:%94", page, binding=state["binding"]), page)
        self.iso.revoke(state["id"])
        with self.assertRaises(ValueError):
            self.iso.outgoing("mac", pane["id"], prompt)

    async def test_management_is_host_only_and_versioned(self):
        await self.start()
        url = self.path + "/mapping"
        for key in (self.secret, "regular"):
            with self.assertRaises(web.HTTPUnauthorized):
                await self.http(url, key=key)
        initial = await self.http(url)
        body = dict(names=["ExampleName", "示例丙"], revision=initial["revision"])
        updated = await self.http(url, body)
        self.assertEqual(updated["count"], initial["count"] + 2)
        with self.assertRaises(ValueError):
            await self.http(url, body)
        for invalid in (["/Users"], ["token\nName"], ["AihXbogus"], [], "wrong"):
            with self.assertRaises(ValueError):
                await self.http(url, dict(names=invalid, revision=updated["revision"]))
        proposed = dict(revision=updated["revision"], names=["ExampleName"], alias="other purpose")
        with self.assertRaises(ValueError):
            await self.http(url, proposed)
        self.assertNotIn("ExampleName", str(await self.tool("list_files")))
        token = next(e["alias"] for e in updated["entries"] if e["original"] == "ExampleName")
        await self.tool("write_file", True, path="new.py", content=f"class {token}: pass")
        await self.tool("request_files", True, paths=[token + ".py"])
        self.assertIn(token, self.iso.outgoing("mac", self.member["session"], "Review ExampleName"))
        await self.tool("write_file", path="new.py", content=f"class {token}Cache: pass")
        await self.tool("write_file", True, path="new.py", content=token[:-2] + "Z")

    async def test_preview_does_not_release_or_remember_rejected_material(self):
        await self.start()
        self.file.write_text("class SampleCache: pass\n# ops@demo.example\n")
        before = await self.http(self.path + "/mapping")
        req = await self.tool("request_files", paths=["sample.py"])
        route = self.path + "/reviews/" + req["reviews"][0]["id"]
        review = await self.http(route)
        self.assertNotIn("SampleCache", review["mapped_content"])
        self.assertNotIn("ops@", review["mapped_content"])
        await self.tool("read_file", True, path="sample.py")
        excerpt = "class SampleCache: pass\n"
        draft = await self.http(route + "/mapped", dict(revision=review["revision"], content=excerpt))
        self.assertEqual(before, await self.http(self.path + "/mapping"))
        self.assertTrue(review["mapped_content"].startswith(draft["mapped_content"]))
        await self.http(route, dict(action="approve", revision=review["revision"], content=excerpt))
        public = await self.tool("read_file", path="sample.py")
        self.assertEqual(public["content"], draft["mapped_content"])
        self.assertEqual((self.iso.base / self.sid / "work/sample.py").read_text(), public["content"])
        self.assertNotIn("ops@", str(await self.http(self.path + "/mapping")))
        self.assertNotIn("ops@", public["content"])

    async def test_concurrent_registration_invalidates_old_preview(self):
        await self.start()
        req = await self.tool("request_files", paths=["sample.py"])
        route = self.path + "/reviews/" + req["reviews"][0]["id"]
        review = await self.http(route)
        info = await self.http(self.path + "/mapping")
        await self.http(self.path + "/mapping", dict(names=["ExampleName"], revision=info["revision"]))
        with self.assertRaises(ValueError):
            await self.http(route, dict(action="approve", revision=review["revision"]))
        await self.tool("read_file", True, path="sample.py")
        await self.http(route, dict(action="deny"))
        self.assertEqual((await self.http(self.path))["reviews"][0]["status"], "denied")

    async def test_old_grant_gets_mapped_without_rewriting_native_files(self):
        await self.start()
        state = self.iso.sessions[self.sid]
        store = self.iso._files(state)
        self.file.write_text("class SampleCache: pass\n")
        rid = store.request(["sample.py"])["reviews"][0]["id"]
        store.decide(rid, "approve", store.preview(rid)["revision"])
        state.pop("map_id")
        self.iso._save(state)
        public = await self.tool("read_file", path="sample.py")
        self.assertNotIn("SampleCache", public["content"])
        self.assertIn("map_id", json.loads((store.private / "session.json").read_text()))
        self.assertEqual(self.file.read_text(), "class SampleCache: pass\n")
