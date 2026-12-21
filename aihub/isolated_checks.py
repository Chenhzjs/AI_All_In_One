"""Local Mac hub only. Run a fixed check on a read-only exchange snapshot."""
from __future__ import annotations

import asyncio
import ctypes
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import sys
import tempfile
import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .isolated_files import IsolatedFiles


_SLOT = threading.BoundedSemaphore(1)
_WALL_SECONDS = 5
_OUTPUT = 16 * 1024
_RSS = 256 << 20


def _sandbox(root: Path, python: bool) -> None:
    """In the fresh interpreter, before changing sys.path or opening any input."""
    import resource

    for name, cap in (("CORE", 0), ("CPU", 3), ("FSIZE", 0), ("NPROC", 0), ("NOFILE", 32)):
        resource.setrlimit(getattr(resource, "RLIMIT_" + name), (cap, cap))
    profile = f"""(version 1)
        (deny default (with no-log))
        (allow file-read* (subpath {json.dumps(str(root))}))
    """
    if python:
        # Starting Python first avoids granting process-exec to Python scripts.
        std = Path(os.__file__).resolve().parent
        if std.name != f"python{sys.version_info.major}.{sys.version_info.minor}":
            os._exit(126)
        profile += f"""
            (allow file-read* (require-all
                (subpath {json.dumps(str(std))})
                (require-not (subpath {json.dumps(str(std / 'site-packages'))}))
                (require-not (subpath {json.dumps(str(std / 'dist-packages'))}))))
            (allow file-map-executable (subpath {json.dumps(str(std / 'lib-dynload'))}))
        """
    else:
        # Only the system parser and its dynamic loader can execute here.
        profile += """
            (import "dyld-support.sb")
            (allow process-exec file-read* file-map-executable (literal "/bin/bash"))
        """
    lib = ctypes.CDLL("/usr/lib/libsandbox.1.dylib")
    lib.sandbox_init.argtypes = [ctypes.c_char_p, ctypes.c_uint64, ctypes.POINTER(ctypes.c_char_p)]
    error = ctypes.c_char_p()
    if lib.sandbox_init(profile.encode(), 0, ctypes.byref(error)) != 0:
        os._exit(126)
    # Fail closed even if an OS change silently ignores the profile.
    try:
        os.stat(root.parent / "outside")
    except PermissionError:
        return
    os._exit(126)


def _child() -> None:
    if not (sys.flags.isolated and sys.flags.no_site) or os.geteuid() == 0:
        os._exit(126)
    root, path, kind = sys.argv[1:]
    python = path.endswith(".py")
    try:
        os.chdir(root)
        _sandbox(Path(root), python)
    except Exception:
        os._exit(126)
    if not python:
        os.execve("/bin/bash", ["bash", "--noprofile", "--norc", "-n", "--", "./" + path], {})
    code = compile(Path(path).read_text(encoding="utf-8-sig"), path, "exec", dont_inherit=True)
    if kind == "test":
        from types import ModuleType
        main = sys.modules["__main__"] = ModuleType("__main__")
        main.__file__ = path
        sys.path[:0] = [str(Path(root, path).parent), root]
        sys.argv = [path]
        exec(code, main.__dict__)


def _result(output: str, exit_code: int | None = None) -> dict:
    return {"ok": exit_code == 0, "output": output, "exit_code": exit_code}


def _collect(proc: subprocess.Popen, stop: threading.Event, root: Path) -> dict:
    # Darwin's RLIMIT_AS does not provide an address-space cap. Sample this
    # child's resident bytes and thread count via PROC_PIDTASKINFO instead.
    info = ctypes.create_string_buffer(96)
    query = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo
    query.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    data = bytearray()
    deadline = time.monotonic() + _WALL_SECONDS
    with selectors.DefaultSelector() as poll:
        poll.register(proc.stdout, selectors.EVENT_READ)
        while True:
            if stop.is_set() or time.monotonic() >= deadline:
                return _result("Check cancelled or timed out.")
            if proc.poll() is None:
                if query(proc.pid, 4, 0, info, len(info)) == len(info):
                    # struct proc_taskinfo in the macOS SDK, sys/proc_info.h
                    resident = ctypes.c_uint64.from_buffer(info, 8).value
                    threads = ctypes.c_int.from_buffer(info, 84).value
                    if resident > _RSS or threads > 32:
                        return _result("Check exceeded the memory or thread limit.")
                else:
                    # An exiting process may disappear from libproc just
                    # before waitpid can collect its status.
                    try:
                        proc.wait(timeout=0.04)
                    except subprocess.TimeoutExpired:
                        return _result("Cannot monitor the isolated process.")
            if not poll.select(0.02):
                continue
            chunk = os.read(proc.stdout.fileno(), _OUTPUT + 1)
            data.extend(chunk)
            if len(data) > _OUTPUT:
                return _result("Check exceeded the output limit.")
            if not chunk:
                if proc.poll() is not None:
                    break
                time.sleep(0.01)
    if proc.returncode == 126:
        return _result("macOS sandbox unavailable. Check refused.")
    output = data.decode("utf-8", errors="replace")
    for private in (str(root), str(Path(__file__).resolve()), sys.base_prefix, str(Path.home())):
        output = output.replace(private, "<private>")
    output = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", output)
    return _result(output, proc.returncode)


def _run(exchange: IsolatedFiles, path: str, kind: str, stop: threading.Event) -> dict:
    if not _SLOT.acquire(blocking=False):
        return _result("Another isolated check is running. Try again shortly.")
    try:
        files = exchange.snapshot()
        if path not in files:
            return _result("Choose a file in the approved private copies.")
        with tempfile.TemporaryDirectory(prefix="aihub-check-", dir="/private/tmp") as directory:
            root = Path(directory, "work")
            Path(directory, "outside").touch()
            for name, content in files.items():
                target = root / name
                if not target.is_relative_to(root) or ".." in target.parts:
                    return _result("Invalid exchange path.")
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("x", encoding="utf-8") as out:
                    out.write(content)
            if stop.is_set():
                return _result("Check cancelled.")
            # No shell, environment, terminal, inherited descriptors, site
            # hooks, cwd imports or startup files from the requesting agent.
            cmd = [sys.executable, "-I", "-S", "-B", "-u", "-X", "utf8",
                   str(Path(__file__).resolve()), str(root), path, kind]
            with subprocess.Popen(cmd, cwd="/", env={"HOME": str(root), "TMPDIR": str(root)},
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, start_new_session=True, close_fds=True) as proc:
                try:
                    return _collect(proc, stop, root)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()
    except (OSError, ValueError, AttributeError):
        return _result("Cannot safely prepare or run this isolated check.")
    finally:
        _SLOT.release()


async def run_checks(exchange: IsolatedFiles, path: str, kind: str = "syntax") -> dict:
    """Parse a .py or .sh file, or run one .py test script. Never auto-approve."""
    if sys.platform != "darwin" or os.geteuid() == 0:
        return _result("Checks require the local, unprivileged macOS hub.")
    if not isinstance(path, str) or kind not in ("syntax", "test") or not (
            path.endswith(".py") or (kind == "syntax" and path.endswith(".sh"))):
        return _result("Use syntax for .py or .sh and test for a .py script.")
    stop = threading.Event()
    worker = asyncio.create_task(asyncio.to_thread(_run, exchange, path.removeprefix("./"), kind, stop))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        # Cancelling a to_thread awaiter cannot stop its thread. Wake the
        # monitor and wait for cleanup before the hub completes this call.
        stop.set()
        await asyncio.shield(worker)
        raise


if __name__ == "__main__":
    _child()
