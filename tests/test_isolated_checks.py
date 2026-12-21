"""Disposable local checks. No CLI, workspace, real credentials or model requests."""
import asyncio
import ctypes
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from aihub import isolated_checks as checks


class Policy(unittest.IsolatedAsyncioTestCase):
    async def test_unsupported_hosts_are_closed(self):
        with patch.object(checks.sys, "platform", "linux"), patch.object(checks.subprocess, "Popen") as start:
            self.assertFalse((await checks.run_checks(None, "test.py", "test"))["ok"])
            start.assert_not_called()


@unittest.skipUnless(sys.platform == "darwin" and os.geteuid() != 0, "unprivileged Mac only")
class LocalMac(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from aihub.isolated_files import IsolatedFiles
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project = tmp / "project"
        self.private = tmp / "exchange"
        self.project.mkdir()
        self.private.mkdir()
        self.exchange = IsolatedFiles(self.project, self.private)
        self.nested = ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_check(os.getpid(), None, 0)

    async def run_file(self, source, path="tests/check.py", kind="test"):
        if self.nested:
            self.skipTest("macOS does not accept nested Seatbelt profiles")
        self.exchange.write(path, source)
        return await checks.run_checks(self.exchange, path, kind)

    async def test_unavailable_sandbox_does_not_run(self):
        if not self.nested:
            self.skipTest("requires an outer Mac sandbox")
        self.exchange.write("test.py", "print('must never run')")
        result = await checks.run_checks(self.exchange, "test.py", "test")
        self.assertFalse(result["ok"])
        self.assertNotIn("must never run", result["output"])
        self.assertIsNone(result["exit_code"])

    async def test_reject_unknown_files_commands_and_modified_copies(self):
        self.exchange.write("t.py", "pass")
        (self.private / "work" / "untracked.py").write_text("pass")
        with patch.object(checks.subprocess, "Popen") as start:
            for path, kind in [("untracked.py", "test"), ("../t.py", "test"), ("/bin/bash", "test"),
                               ("t.sh", "test"), ("t.py", "shell"), ("t.py", "syntax; echo")]:
                self.assertFalse((await checks.run_checks(self.exchange, path, kind))["ok"])
            (self.private / "work" / "t.py").write_text("exit()")
            self.assertFalse((await checks.run_checks(self.exchange, "t.py", "test"))["ok"])
            start.assert_not_called()

    async def test_python_syntax_test_and_bash_parser(self):
        result = await self.run_file("raise RuntimeError('never run')", kind="syntax")
        self.assertTrue(result["ok"], result)
        result = await self.run_file("if 1", kind="syntax")
        self.assertFalse(result["ok"])
        self.assertIn("SyntaxError", result["output"])
        result = await self.run_file("echo should-not-run; exit 4", "中文 script.sh", "syntax")
        self.assertTrue(result["ok"], result)
        self.assertNotIn("should-not-run", result["output"])
        result = await self.run_file("if then", "bad.sh", "syntax")
        self.assertFalse(result["ok"])
        self.assertIn("syntax", result["output"])

    async def test_approved_snapshot_and_stdlib(self):
        (self.project / "calc.py").write_text("answer = 50")
        row = self.exchange.request(["calc.py"])["reviews"][0]
        rev = self.exchange.preview(row["id"])["revision"]
        self.exchange.decide(row["id"], "approve", rev, "answer = 42")
        (self.private / "work" / "untracked.py").write_text("pass")
        result = await self.run_file("""
import calc, unittest, json, os
from pathlib import Path
class TestCalc(unittest.TestCase):
    def test_answer(self):
        self.assertEqual(calc.answer, 42)
        self.assertEqual(sorted(os.listdir()), ["calc.py", "tests"])
        self.assertEqual(json.loads('[1]'), [1])
if __name__ == "__main__":
    unittest.main()
""")
        self.assertTrue(result["ok"], result)
        self.assertIn("Ran 1 test", result["output"])
        self.assertEqual((self.project / "calc.py").read_text(), "answer = 50")

    async def test_deny_host_files_network_processes_and_credentials(self):
        outside = self.project / "outside.txt"
        outside.write_text("unshared")
        with patch.dict(os.environ, {"AIHUB_TEST_VALUE": "synthetic"}):
            result = await self.run_file(f"""
import os, socket, subprocess, resource
assert "AIHUB_TEST_VALUE" not in os.environ
assert os.getcwd() == os.environ["HOME"]
assert resource.getrlimit(resource.RLIMIT_CPU)[1] <= 3
def denied(fn, errors=PermissionError):
    try:
        fn()
    except errors:
        return
    raise AssertionError("unexpected access")
denied(lambda: open({str(outside)!r}))
denied(lambda: open({str(outside)!r}, "w"))
denied(lambda: open({str(self.private / 'files.json')!r}))
denied(lambda: open("new", "w"))
denied(lambda: os.listdir("/private/tmp"))
denied(lambda: socket.socket().bind(("127.0.0.1", 0)))
denied(lambda: os.kill(os.getppid(), 0))
# Darwin may enforce RLIMIT_NPROC before checking the Seatbelt policy.
denied(lambda: subprocess.run(["/bin/echo", "unexpected"]), (PermissionError, BlockingIOError))
denied(lambda: os.execve("/bin/echo", ["echo", "unexpected"], {{}}))
print("blocked")
""")
        self.assertTrue(result["ok"], result["output"])
        self.assertEqual(result, {"ok": True, "exit_code": 0, "output": "blocked\n"})
        self.assertEqual(outside.read_text(), "unshared")

    async def test_limits_and_cleanup(self):
        with patch.object(checks, "_WALL_SECONDS", 0.6):
            result = await self.run_file("import time; time.sleep(5)")
        self.assertIn("timed out", result["output"])
        result = await self.run_file("print('X' * 50000)")
        self.assertIn("output limit", result["output"])
        with patch.object(checks, "_RSS", 1):
            result = await self.run_file("import time; time.sleep(1)")
        self.assertIn("memory", result["output"])

    async def test_one_check_at_a_time_and_cancel_cleans_up(self):
        if self.nested:
            self.skipTest("requires a working Mac sandbox")
        started = threading.Event()
        launched = []
        original = checks._collect

        def observe(process, stop, root):
            launched.append((process, root))
            started.set()
            return original(process, stop, root)

        with patch.object(checks, "_collect", observe):
            task = asyncio.create_task(self.run_file("import time; time.sleep(5)"))
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            concurrent = await checks.run_checks(self.exchange, "./tests/check.py")
            self.assertFalse(concurrent["ok"])
            self.assertIn("Another isolated check", concurrent["output"])
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        proc, root = launched[0]
        self.assertIsNotNone(proc.returncode)
        self.assertFalse(root.exists())
        result = await checks.run_checks(self.exchange, "./tests/check.py")
        self.assertTrue(result["ok"], result)
