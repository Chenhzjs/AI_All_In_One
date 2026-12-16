"""Browser leases for the local GUI2TUI terminal, scoped to configured GUI agents."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import logging
import os
from pathlib import Path
import secrets
import time

from .desktop_pty import WindowsDesktopPty

log = logging.getLogger("aihub.desktop_terminal")
_CHATGPT_LAYOUT_RULES = Path(__file__).resolve().with_name("native_profiles") / "chatgpt.json"

KEYS = {
    "Tab": b"\t",
    "Shift+Tab": b"\x1b[Z",
    "PageUp": b"\x1b[5~",
    "PageDown": b"\x1b[6~",
    "F3": b"\x1bOR",
    "Escape": b"\x1b",
    "F6": b"\x1b[17~",
    "Shift+F6": b"\x1b[17;2~",
    # The legacy keycap was labeled Open document. Native clients send CR through input.
    "Enter": b"\x1b[20~",
}
POLL_SECONDS = 8
IDLE_SECONDS = 30
BUFFER_BYTES = 512 * 1024
PAGE_BYTES = 64 * 1024
INPUT_BYTES = 4096
INPUT_ENCODED_LIMIT = (INPUT_BYTES + 2) // 3 * 4


def _problem(status: str, error: str) -> dict:
    return {"status": status, "error": error}


def _valid_size(cols: int, rows: int) -> bool:
    return type(cols) is int and type(rows) is int and 20 <= cols <= 300 and 6 <= rows <= 100


class _Lease:
    def __init__(self, pty: WindowsDesktopPty, size: tuple[int, int]):
        self.id = secrets.token_urlsafe(24)
        self.pty = pty
        self.size = size
        self.closed = False
        self._close_reason = ""
        self._closing = False
        self._last_request = time.monotonic()
        self._output = bytearray()
        self._offset = 0
        self._updated = asyncio.Condition()
        self._io = asyncio.Lock()
        self._reader = asyncio.create_task(self._pump())

    async def _pump(self) -> None:
        reason = "closed"
        try:
            while not self._closing:
                remaining = self._last_request + IDLE_SECONDS - time.monotonic()
                if remaining <= 0:
                    reason = "expired"
                    break
                try:
                    data = await self.pty.read(max_bytes=PAGE_BYTES, timeout=min(5, remaining))
                except TimeoutError:
                    continue
                if not data:
                    if not self._closing:
                        reason = "exited"
                    break
                async with self._updated:
                    self._output.extend(data)
                    excess = len(self._output) - BUFFER_BYTES
                    if excess > 0:
                        del self._output[:excess]
                        self._offset += excess
                    self._updated.notify_all()
        except Exception as error:
            reason = "failed"
            log.warning("Desktop terminal output ended: %s", error)
        finally:
            try:
                await self._close_pty()
            finally:
                async with self._updated:
                    self._close_reason = reason
                    self.closed = True
                    self._updated.notify_all()
                if reason != "closed":
                    log.info("Desktop terminal ended: %s, process exit code %s", reason, self.pty.exit_code)

    async def read(self, cursor: int) -> dict:
        self._last_request = time.monotonic()
        async with self._updated:
            if cursor == self._offset + len(self._output) and not self.closed:
                try:
                    await asyncio.wait_for(self._updated.wait_for(
                        lambda: cursor != self._offset + len(self._output) or self.closed
                    ), POLL_SECONDS)
                except TimeoutError:
                    pass
            start = cursor - self._offset
            if not 0 <= start <= len(self._output):
                return _problem("conflict", "Desktop terminal output expired. Reopen the terminal.")
            data = self._output[start:start + PAGE_BYTES]
            result = {
                "data": base64.b64encode(data).decode("ascii"),
                "cursor": cursor + len(data),
                "closed": self.closed and start + len(data) == len(self._output),
            }
            if result["closed"]:
                result["close_reason"] = self._close_reason
                if self.pty.exit_code is not None:
                    result["exit_code"] = self.pty.exit_code
            return result

    async def write(self, data: bytes) -> dict:
        async with self._io:
            if self._closing:
                return _problem("conflict", "The desktop terminal has closed.")
            self._last_request = time.monotonic()
            try:
                async with asyncio.timeout(5):
                    await self.pty.write(data)
            except (OSError, EOFError):
                return _problem("unknown", "Could not confirm the terminal input. Check the terminal before continuing.")
            return {"ok": True}

    async def resize(self, cols: int, rows: int) -> dict:
        async with self._io:
            if self._closing:
                return _problem("conflict", "The desktop terminal has closed.")
            self._last_request = time.monotonic()
            if self.size != (cols, rows):
                await self.pty.resize(cols, rows)
                self.size = (cols, rows)
            return {"ok": True}

    async def _close_pty(self) -> None:
        async with self._io:
            if not self._closing:
                self._closing = True
                try:
                    await self.pty.close()
                except Exception as error:
                    log.warning("Could not close the desktop terminal: %s", error)

    async def close(self) -> None:
        await self._close_pty()
        await asyncio.shield(self._reader)


class DesktopTerminals:
    def __init__(self, config: dict, specs: list[dict]):
        binary = config.get("terminal_bin")
        self._binary = Path(os.path.expanduser(binary)) if isinstance(binary, str) and binary else None
        self._apps: dict[str, tuple[str, Path | None]] = {}
        for spec in specs:
            if spec.get("desktop_terminal") is not True:
                continue
            name = spec["name"]
            app = spec.get("app", name)
            profile = spec.get("terminal_profile")
            rules = None
            if profile is not None:
                if profile != "chatgpt" or not isinstance(app, str) or app.strip().casefold() != "chatgpt":
                    log.warning("Unsupported terminal_profile for GUI session %s", name)
                    continue
                rules = _CHATGPT_LAYOUT_RULES
            self._apps[name] = (app, rules)
        self._leases: dict[str, _Lease] = {}
        self._lock = asyncio.Lock()

    def available(self, name: str) -> bool:
        return bool(
            name in self._apps and os.name == "nt" and self._binary
            and self._binary.is_absolute() and self._binary.is_file()
            and importlib.util.find_spec("winpty") is not None
        )

    async def open(self, name: str, cols: int, rows: int) -> dict:
        if not _valid_size(cols, rows):
            return _problem("invalid", "Invalid desktop terminal dimensions.")
        if not self.available(name):
            return _problem("unavailable", "The native terminal is unavailable on this desktop.")
        async with self._lock:
            current = self._leases.get(name)
            if current and not current.closed:
                return _problem("conflict", "The desktop terminal is open in another view.")
            app, layout_rules = self._apps[name]
            try:
                pty = await WindowsDesktopPty.start(
                    self._binary, app, cols=cols, rows=rows, layout_rules=layout_rules,
                )
            except (OSError, RuntimeError, ValueError) as error:
                log.warning("Could not start the native desktop terminal for %s: %s", name, error)
                return _problem("unavailable", "Could not start the native GUI2TUI terminal.")
            lease = self._leases[name] = _Lease(pty, (cols, rows))
            return {"terminal_id": lease.id}

    def _lease(self, name: str, terminal_id: str) -> _Lease | None:
        lease = self._leases.get(name)
        return lease if lease and lease.id == terminal_id else None

    async def read(self, name: str, terminal_id: str, cursor: int) -> dict:
        if type(cursor) is not int or cursor < 0:
            return _problem("invalid", "Invalid desktop terminal cursor.")
        lease = self._lease(name, terminal_id)
        if not lease:
            return _problem("conflict", "This desktop terminal has closed.")
        return await lease.read(cursor)

    async def key(self, name: str, terminal_id: str, key: str) -> dict:
        if not isinstance(key, str) or key not in KEYS:
            return _problem("invalid", "Unsupported desktop terminal key.")
        lease = self._lease(name, terminal_id)
        if not lease:
            return _problem("conflict", "This desktop terminal has closed.")
        return await lease.write(KEYS[key])

    async def input(self, name: str, terminal_id: str, data: str) -> dict:
        invalid = _problem("invalid", "Provide up to 4096 bytes of UTF-8 terminal input encoded as base64.")
        if not isinstance(data, str) or not 0 < len(data) <= INPUT_ENCODED_LIMIT:
            return invalid
        try:
            payload = base64.b64decode(data, validate=True)
            payload.decode("utf-8")
        except ValueError:
            return invalid
        if not 0 < len(payload) <= INPUT_BYTES or base64.b64encode(payload).decode("ascii") != data:
            return invalid
        lease = self._lease(name, terminal_id)
        if not lease:
            return _problem("conflict", "This desktop terminal has closed.")
        return await lease.write(payload)

    async def resize(self, name: str, terminal_id: str, cols: int, rows: int) -> dict:
        if not _valid_size(cols, rows):
            return _problem("invalid", "Invalid desktop terminal dimensions.")
        lease = self._lease(name, terminal_id)
        if not lease:
            return _problem("conflict", "This desktop terminal has closed.")
        return await lease.resize(cols, rows)

    async def close(self, name: str, terminal_id: str) -> dict:
        async with self._lock:
            if lease := self._lease(name, terminal_id):
                await lease.close()
                del self._leases[name]
        return {"ok": True}

    async def close_all(self) -> None:
        async with self._lock:
            await asyncio.gather(*(lease.close() for lease in self._leases.values()))
            self._leases.clear()
