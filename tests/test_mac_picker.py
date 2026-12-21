"""Exercise the picker bridge without presenting a panel or accessing a real file."""
import asyncio
import json
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aihub import mac_picker


class MacPicker(unittest.IsolatedAsyncioTestCase):
    async def test_selected_paths_and_cancel(self):
        paths = ['/fixture/报告 #1.pdf', '/fixture/quote " image.png']
        for selected in (paths, []):
            proc = Mock(returncode=0, communicate=AsyncMock(return_value=(json.dumps(selected).encode(), None)))
            with patch.object(asyncio, "create_subprocess_exec", return_value=proc) as spawn:
                self.assertEqual(await mac_picker.choose_originals(), selected)
            spawn.assert_awaited_once_with(
                "/usr/bin/osascript", "-l", "JavaScript", "-e", mac_picker._PICKER + "pick()",
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            proc.kill.assert_not_called()

    async def test_picker_errors_are_private(self):
        for code, out in [(1, b"/private"), (0, b"broken /private"), (0, b'"/private"'),
                          (0, b'["/private", null]'), (0, b'["private.txt"]'), (0, b'["/private\\ntest"]')]:
            proc = Mock(returncode=code, communicate=AsyncMock(return_value=(out, None)))
            with patch.object(asyncio, "create_subprocess_exec", return_value=proc), self.assertRaises(ValueError) as cm:
                await mac_picker.choose_originals()
            self.assertNotIn("private", str(cm.exception))
        with patch.object(asyncio, "create_subprocess_exec", side_effect=OSError("/private")), self.assertRaises(ValueError) as cm:
            await mac_picker.choose_originals()
        self.assertNotIn("private", str(cm.exception))

    async def test_timeout_and_cancellation_reap_the_picker(self):
        for cancel in (True, False):
            started = asyncio.Event()

            async def pending():
                started.set()
                await asyncio.Future()

            proc = Mock(returncode=None, communicate=AsyncMock(side_effect=pending), wait=AsyncMock())
            with patch.object(asyncio, "create_subprocess_exec", return_value=proc), \
                    patch.object(mac_picker, "_TIMEOUT", 30 if cancel else 0):
                task = asyncio.create_task(mac_picker.choose_originals())
                await asyncio.wait_for(started.wait(), 1)
                if cancel:
                    task.cancel()
                with self.assertRaises(asyncio.CancelledError if cancel else ValueError):
                    await task
            proc.kill.assert_called_once_with()
            proc.wait.assert_awaited_once()

    @unittest.skipUnless(sys.platform == "darwin", "uses the system JXA interpreter")
    async def test_appkit_urls_with_stub_panel(self):
        # Only the stub calls selectFiles. The function that would open a window stays unused.
        script = mac_picker._PICKER + """
        const urls = $.NSMutableArray.alloc.init;
        urls.addObject($.NSURL.fileURLWithPath('/fixture/文件 1.pdf'));
        urls.addObject($.NSURL.fileURLWithPath('/fixture/照片 #2.png'));
        const stub = {URLs:urls, runModal:1};
        JSON.stringify([selectFiles(stub), stub.canChooseFiles, stub.canChooseDirectories,
                        stub.allowsMultipleSelection, selectFiles({runModal:0})])
        """
        proc = await asyncio.create_subprocess_exec(
            "/usr/bin/osascript", "-l", "JavaScript", "-e", script, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await proc.communicate()
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(json.loads(out), [["/fixture/文件 1.pdf", "/fixture/照片 #2.png"], True, False, True, []])
