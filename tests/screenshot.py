#!/usr/bin/env python3
"""Screenshot AIHub pages with headless Chromium (DevTools protocol), for checking UI changes.

    .venv/bin/python -I tests/screenshot.py URL TOKEN OUTDIR "name:WIDTHxHEIGHT:#hash[:dark][:js]" ...

    e.g. .venv/bin/python -I tests/screenshot.py http://10.0.0.1:8765 "$TOKEN" /tmp/shots \
            "dash:1440x900:#" "tasks-phone:390x844:#tasks" "agents-dark:1440x900:#agents:dark"

Needs `chromium` and aiohttp. Prints JavaScript exceptions; a blank shot usually means the VPS was slow, not a bug.
"""
import asyncio
import base64
import subprocess
import sys
from pathlib import Path

import aiohttp


async def main(url, token, out, specs):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(["chromium", "--headless=new", "--no-sandbox", "--disable-gpu", "--remote-debugging-port=9399",
                             f"--user-data-dir={out}/.chrome", "about:blank"], stderr=subprocess.DEVNULL)
    try:
        await asyncio.sleep(3)
        async with aiohttp.ClientSession() as s:
            tabs = await (await s.get("http://127.0.0.1:9399/json")).json()
            ws = await s.ws_connect(next(t for t in tabs if t["type"] == "page")["webSocketDebuggerUrl"], max_msg_size=0)
            n, errors = 0, []

            async def cmd(method, **params):
                nonlocal n
                n += 1
                await ws.send_json({"id": n, "method": method, "params": params})
                while True:
                    m = await ws.receive_json()
                    if m.get("method") == "Runtime.exceptionThrown":
                        errors.append(m["params"]["exceptionDetails"].get("exception", {}).get("description", "?")[:300])
                    if m.get("id") == n:
                        return m.get("result") or {}

            await cmd("Runtime.enable")
            await cmd("Network.enable")
            await cmd("Network.setCookie", name="aihub", value=token, url=url + "/")
            for spec in specs:
                name, size, hsh, *rest = spec.split(":", 3) + [""]
                w, h = map(int, size.split("x"))
                dark = rest[0].startswith("dark")
                js = rest[0][5:] if dark else rest[0]
                await cmd("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=2 if w < 500 else 1, mobile=w < 500)
                await cmd("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "dark" if dark else "light"}])
                await cmd("Page.navigate", url="about:blank")
                await cmd("Page.navigate", url=f"{url}/{hsh}")
                await asyncio.sleep(6)
                if js:
                    await cmd("Runtime.evaluate", expression=js)
                    await asyncio.sleep(2)
                shot = await cmd("Page.captureScreenshot", format="png")
                (out / f"{name}.png").write_bytes(base64.b64decode(shot["data"]))
                print(out / f"{name}.png")
            if errors:
                print("JS errors:", *errors, sep="\n  ")
    finally:
        proc.terminate()


if __name__ == "__main__":
    if len(sys.argv) < 5:
        sys.exit(__doc__)
    asyncio.run(main(sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3], sys.argv[4:]))
