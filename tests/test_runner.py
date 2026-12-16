import asyncio
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp.web import HTTPBadGateway

from aihub.hub import Hub


class RunErrorReporting(unittest.IsolatedAsyncioTestCase):
    async def run_with_error(self, error):
        with tempfile.TemporaryDirectory() as workspace:
            hub = Hub({"token": "test", "workspace": workspace})
            hub.nodes["fixture"] = SimpleNamespace(info={"os": "windows", "hostname": "fixture"})
            hub.read = AsyncMock(return_value={"state": "idle"})
            hub.calls.ask = AsyncMock(side_effect=error)
            task_id = hub.tasks.create({"title": "Fixture"})["id"]

            await hub.assign(task_id, "fixture", session="gui:fixture")
            await asyncio.gather(*hub.runner.jobs)

            return hub.tasks.get(task_id)

    async def test_failed_run_records_the_node_error(self):
        error = HTTPBadGateway(
            text=json.dumps({"error": "RuntimeError: composer is occupied.\nDetails:\x00" + "x" * 400}),
            content_type="application/json",
        )
        task = await self.run_with_error(error)
        detail = task["result_note"].removeprefix("could not run: ")

        self.assertEqual(task["result"], "failed")
        self.assertTrue(detail.startswith("RuntimeError: composer is occupied. Details: "))
        self.assertEqual(len(detail), 300)
        self.assertEqual(task["activity"][-1]["text"], f"Run failed to start: {detail}")

    async def test_failed_run_uses_the_http_reason_for_an_unstructured_error(self):
        for text, content_type in [("not JSON", "application/json"),
                                   ('{"error":12}', "application/json"),
                                   ('{"error":"raw response"}', "text/html")]:
            with self.subTest(text=text, content_type=content_type):
                task = await self.run_with_error(HTTPBadGateway(text=text, content_type=content_type))
                self.assertEqual(task["result_note"], "could not run: Bad Gateway")
                self.assertEqual(task["activity"][-1]["text"], "Run failed to start: Bad Gateway")
