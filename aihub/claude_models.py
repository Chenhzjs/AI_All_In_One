"""Read the Claude client's picker with one control request and no user turn."""
from __future__ import annotations

from contextlib import suppress
import json
import os
import re
import selectors
import signal
import subprocess
import tempfile
import threading
import time


_PROBING = threading.Lock()
_TIMEOUT = 18
_MAX_BYTES = 8 * 1024 * 1024
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,79}")
_EFFORT = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_REQUEST = {"type": "control_request", "request_id": "1", "request": {"subtype": "initialize"}}


def _read_models(stream) -> list | None:
    # Bound the entire exchange, including partial lines and unrelated events.
    deadline = time.monotonic() + _TIMEOUT
    remaining, pending = _MAX_BYTES, b""
    with selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_READ)
        while remaining:
            wait = deadline - time.monotonic()
            if wait <= 0 or not selector.select(wait):
                return None
            chunk = os.read(stream.fileno(), min(65536, remaining))
            if not chunk:
                return None
            remaining -= len(chunk)
            *lines, pending = (pending + chunk).split(b"\n")
            for line in lines:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(message, dict) or message.get("type") != "control_response":
                    continue
                reply = message.get("response")
                if not isinstance(reply, dict) or reply.get("request_id") != _REQUEST["request_id"]:
                    continue
                result = reply.get("response")
                if reply.get("subtype") != "success" or not isinstance(result, dict):
                    return None
                models = result.get("models")
                return models if isinstance(models, list) else None
    return None


def _query(binary: str) -> list | None:
    args = [binary, "--strict-mcp-config", "--no-session-persistence", "--print",
            "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
    with tempfile.TemporaryDirectory(prefix="aihub-claude-") as cwd:
        proc = subprocess.Popen(args, cwd=cwd, start_new_session=True, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            proc.stdin.write(json.dumps(_REQUEST).encode() + b"\n")
            proc.stdin.flush()
            return _read_models(proc.stdout)
        finally:
            with suppress(OSError):
                proc.stdin.close()
            proc.stdout.close()
            # Allow a clean EOF exit, then reap any stuck launcher and its descendants.
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=1)


def choices(binary: str, configured: dict) -> dict | None:
    """Only the local Mac preset supplies its own absolute adapter path. Never probe PATH."""
    if os.name != "posix" or not os.path.isabs(binary) or not _PROBING.acquire(blocking=False):
        return None
    try:
        rows = _query(binary)
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return None
    finally:
        _PROBING.release()
    labels, levels = {}, {}
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        model = row.get("value")
        if not isinstance(model, str) or not _MODEL.fullmatch(model):
            continue
        if model == "default":
            model = ""  # omitting --model keeps the native account default
        if model in levels:
            continue
        if model:
            name = row.get("displayName")
            valid = isinstance(name, str) and name.strip() and name.isprintable() and len(name) <= 100
            labels[model] = name if valid else model
        supported = row.get("supportedEffortLevels")
        if row.get("supportsEffort", True) is not True or not isinstance(supported, list):
            supported = []
        levels[model] = list(dict.fromkeys(e for e in supported if isinstance(e, str) and _EFFORT.fullmatch(e)))
    if not labels:
        return None

    models = list(labels)
    if isinstance(configured.get("models"), list) and configured["models"]:
        models = list(dict.fromkeys(m for m in configured["models"] if isinstance(m, str) and m in labels))
        if not models:
            return None
    by_model = {m: levels.get(m, []) for m in ["", *models]}
    if isinstance(configured.get("efforts"), list) and configured["efforts"]:
        by_model = {m: [e for e in values if e in configured["efforts"]] for m, values in by_model.items()}
    efforts = list(dict.fromkeys(e for values in by_model.values() for e in values))
    return {"agent": "claude", "models": models, "model_labels": {m: labels[m] for m in models},
            "efforts": efforts, "efforts_by_model": by_model}
