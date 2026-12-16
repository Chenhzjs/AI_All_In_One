"""Private Windows ConPTY transport for the native GUI2TUI executable."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import subprocess
from contextlib import suppress

if os.name == "nt":
    import _winapi


_CHUNK_LIMIT = 64 * 1024
_OUTPUT_LIMIT = 1024 * 1024


def _validate_size(cols: int, rows: int) -> None:
    if type(cols) is not int or type(rows) is not int or not (1 <= cols <= 500 and 1 <= rows <= 300):
        raise ValueError("Invalid Desktop TUI dimensions.")


def _interrupt(terminal, process: int) -> None:
    """Unblock native I/O using the handle of this exact child."""
    try:
        if _winapi.WaitForSingleObject(process, 0) == _winapi.WAIT_TIMEOUT:
            try:
                _winapi.TerminateProcess(process, 0)
            except PermissionError:
                if _winapi.WaitForSingleObject(process, 0) == _winapi.WAIT_TIMEOUT:
                    raise
            if _winapi.WaitForSingleObject(process, 3000) == _winapi.WAIT_TIMEOUT:
                raise TimeoutError("The GUI2TUI process did not exit.")
    finally:
        with suppress(Exception):
            terminal.cancel_io()


def _open(binary: Path, app: str, cols: int, rows: int, layout_rules: Path | None = None):
    try:
        from winpty import Backend, PTY
    except ImportError as error:
        raise RuntimeError("The Windows Desktop Terminal requires pywinpty.") from error

    # Use the native API directly so the transport owns the output stream and
    # the caller's environment cannot select WinPTY instead of ConPTY.
    terminal = PTY(cols, rows, backend=Backend.ConPTY)
    arguments = ["--session", "desktop", f"--app={app}", "--lock-application", "--keep-open-on-escape"]
    if layout_rules is not None:
        arguments.extend(["--layout-rules", str(layout_rules)])
    if not terminal.spawn(str(binary), cwd=str(binary.parent), cmdline=" " + subprocess.list2cmdline(arguments)):
        raise RuntimeError("GUI2TUI did not start in the Windows pseudoconsole.")
    handle = terminal.fd
    if handle is None:
        raise RuntimeError("GUI2TUI did not return a child process handle.")
    current = _winapi.GetCurrentProcess()
    try:
        process = _winapi.DuplicateHandle(current, handle, current, 0, False, _winapi.DUPLICATE_SAME_ACCESS)
    except OSError:
        with suppress(OSError):
            _interrupt(terminal, handle)
        raise
    return terminal, process


class WindowsDesktopPty:
    """One GUI2TUI process with an ordered UTF-8 stream and bounded buffering."""

    def __init__(self, terminal, process: int):
        self._terminal = terminal
        self._process = process
        self._output = bytearray()
        self._available = asyncio.Event()
        self._read_lock = asyncio.Lock()
        self._mutation_lock = asyncio.Lock()
        self._mutation: asyncio.Task | None = None
        self._closing: asyncio.Task | None = None
        self._eof = False
        self._error: Exception | None = None
        self.exit_code: int | None = None
        self._reader = asyncio.create_task(self._read_output())

    @classmethod
    async def start(
        cls, binary: str | os.PathLike[str], app: str, *, cols: int = 110, rows: int = 30,
        layout_rules: Path | None = None,
    ) -> WindowsDesktopPty:
        if os.name != "nt":
            raise RuntimeError("The native Desktop Terminal is only available on Windows.")
        _validate_size(cols, rows)
        path = Path(binary)
        if not path.is_absolute() or path.name.casefold() != "gui2tui.exe":
            raise ValueError("Configure the absolute path of gui2tui.exe.")
        if not path.is_file():
            raise FileNotFoundError("The configured gui2tui.exe was not found.")
        if not isinstance(app, str) or not app.strip() or any(ord(char) < 32 for char in app):
            raise ValueError("Configure the GUI2TUI application name.")
        if layout_rules is not None and (not layout_rules.is_absolute() or not layout_rules.is_file()):
            raise ValueError("The native desktop layout rules file is unavailable.")

        opening = asyncio.create_task(asyncio.to_thread(_open, path, app, cols, rows, layout_rules))
        try:
            terminal, process = await asyncio.shield(opening)
        except asyncio.CancelledError:
            opening.add_done_callback(cls._close_abandoned_start)
            raise
        return cls(terminal, process)

    @classmethod
    def _close_abandoned_start(cls, opening: asyncio.Task) -> None:
        if not opening.cancelled() and opening.exception() is None:
            cls(*opening.result())._begin_close()

    def _read_chunk(self) -> tuple[bytes, bool]:
        try:
            text = self._terminal.read(blocking=False)
        except Exception:
            if self._terminal.isalive():
                raise
            return b"", False
        if text:
            return text.encode("utf-8"), True
        return b"", self._terminal.isalive()

    async def _read_output(self) -> None:
        try:
            while not self._closing:
                chunk, alive = await asyncio.to_thread(self._read_chunk)
                if self._closing or not alive:
                    break
                if chunk:
                    if len(self._output) + len(chunk) > _OUTPUT_LIMIT:
                        raise OSError("The Desktop Terminal reader exceeded its output buffer.")
                    self._output.extend(chunk)
                    self._available.set()
                else:
                    await asyncio.sleep(0.025)
        except Exception as error:
            if not self._closing:
                self._error = error
        finally:
            if not self._closing:
                with suppress(OSError):
                    if _winapi.WaitForSingleObject(self._process, 0) == _winapi.WAIT_OBJECT_0:
                        self.exit_code = _winapi.GetExitCodeProcess(self._process)
            self._eof = True
            self._available.set()
            self._begin_close()

    async def read(self, max_bytes: int = _CHUNK_LIMIT, *, timeout: float | None = None) -> bytes:
        """Read up to max_bytes of output. Empty bytes mean the stream reached EOF."""
        if type(max_bytes) is not int or not 1 <= max_bytes <= _CHUNK_LIMIT:
            raise ValueError("Invalid Desktop Terminal read size.")
        async with asyncio.timeout(timeout):
            async with self._read_lock:
                while not self._output and not self._eof:
                    self._available.clear()
                    await self._available.wait()
                if self._output:
                    data = bytes(self._output[:max_bytes])
                    del self._output[:max_bytes]
                    return data
                if self._error is not None:
                    raise OSError("Could not read the Desktop Terminal.") from self._error
                return b""

    async def _change(self, method: str, *args):
        async with self._mutation_lock:
            if self._closing or self._eof:
                raise EOFError("The Desktop Terminal is closed.")
            self._mutation = asyncio.create_task(asyncio.to_thread(getattr(self._terminal, method), *args))
            try:
                return await asyncio.shield(self._mutation)
            except (Exception, asyncio.CancelledError):
                # An interrupted mutation may already have reached the child.
                self._begin_close()
                raise
            finally:
                if self._mutation.done():
                    self._mutation = None

    async def write(self, data: bytes | str) -> None:
        data = data.encode("utf-8") if isinstance(data, str) else data
        if not isinstance(data, bytes) or len(data) > _CHUNK_LIMIT:
            raise ValueError("Invalid Desktop Terminal input.")
        if data and await self._change("write", data.decode("utf-8")) != len(data):
            self._begin_close()
            raise OSError("The Desktop Terminal only accepted part of the input.")

    async def resize(self, cols: int, rows: int) -> None:
        _validate_size(cols, rows)
        await self._change("set_size", cols, rows)

    def _begin_close(self) -> asyncio.Task:
        if self._closing is None:
            self._closing = asyncio.create_task(self._close())
            # Callers may cancel their wait without cancelling native cleanup.
            self._closing.add_done_callback(lambda task: None if task.cancelled() else task.exception())
        return self._closing

    async def _close(self) -> None:
        try:
            await asyncio.to_thread(_interrupt, self._terminal, self._process)
        finally:
            await asyncio.gather(self._reader, return_exceptions=True)
            if self._mutation is not None:
                await asyncio.gather(self._mutation, return_exceptions=True)
            await asyncio.to_thread(self._release)

    def _release(self) -> None:
        _winapi.CloseHandle(self._process)
        self._terminal = None

    async def close(self) -> None:
        await asyncio.shield(self._begin_close())
