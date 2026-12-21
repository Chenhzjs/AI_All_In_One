"""Ask the logged-in Mac user to select original files without uploading copies."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import json

_TIMEOUT = 180
_ERROR = "Could not select original files on this Mac. Try again or upload a copy."

# A fixed AppKit script keeps user input out of the program and avoids Apple Events
# to Finder or System Events. Each invocation owns its modal window.
_PICKER = """
ObjC.import("AppKit");

function selectFiles(panel) {
    panel.title = "AIHub";
    panel.message = "Choose files to share their original paths with the agent.";
    panel.prompt = "Use Originals";
    panel.canChooseDirectories = false;
    panel.canChooseFiles = true;
    panel.allowsMultipleSelection = true;
    const response = Number(panel.runModal);
    if (response === Number($.NSModalResponseCancel)) return [];
    if (response !== Number($.NSModalResponseOK)) throw Error("Panel unavailable");
    const urls = panel.URLs;
    const paths = [];
    for (let i = 0; i < urls.count; i++) {
        paths.push(ObjC.unwrap(urls.objectAtIndex(i).path));
    }
    return paths;
}

function pick() {
    const app = $.NSApplication.sharedApplication;
    app.setActivationPolicy($.NSApplicationActivationPolicyAccessory);
    const panel = $.NSOpenPanel.openPanel;
    panel.level = $.NSFloatingWindowLevel;
    app.activateIgnoringOtherApps(true);
    return JSON.stringify(selectFiles(panel));
}
"""


async def choose_originals() -> list[str]:
    """Return POSIX paths in selection order. Cancel returns an empty list."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "/usr/bin/osascript", "-l", "JavaScript", "-e", _PICKER + "pick()",
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            async with asyncio.timeout(_TIMEOUT):
                output, _ = await proc.communicate()
        finally:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        if proc.returncode:
            raise ValueError(_ERROR)
        paths = json.loads(output)
    except (OSError, ValueError, RecursionError):
        raise ValueError(_ERROR) from None
    if not isinstance(paths, list) or not all(
            isinstance(path, str) and path.startswith("/") and path.isprintable() for path in paths):
        raise ValueError(_ERROR)
    return paths
