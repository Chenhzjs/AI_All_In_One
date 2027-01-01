"""Read-only image links issued for a local Gemini reply, outside the workspace."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import re
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import unquote, urlencode

from aiohttp import web

from . import antigravity, followups
from .artifacts import _folder


_LINK = re.compile(r'\]\(\s*<?(file:///(?:(?!\]\()[^\r\n<>?#]){1,1536}?\.(?:png|jpe?g|gif|webp))>?(?:\s+"[^"\n]*")?\s*\)', re.I)
_TYPES = {".png": "image/png", ".gif": "image/gif", ".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
_LIMIT = 32 * 1024 * 1024


def _signature(token, thread, name):
    data = f"chat-image\0{thread}\0{name}".encode()
    return hmac.digest(token.encode(), data, "sha256").hex()


def _valid(name):
    return (bool(name) and not name.startswith(".") and not re.search(r"[/\\\x00-\x1f]", name)
            and len(os.fsencode(name)) <= 255 and Path(name).suffix.lower() in _TYPES)


@contextmanager
def _directory(thread):
    # Pin every component, including the CLI directory. No symlinks during reads.
    if os.name != "posix" or not antigravity._uuid(thread):
        raise ValueError
    with ExitStack() as stack:
        folder = stack.enter_context(_folder(None, Path.home().resolve()))
        for part in (*antigravity.home().relative_to(Path.home().resolve()).parts, "brain", thread):
            folder = stack.enter_context(_folder(folder, part))
        yield folder


def _version(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= _LIMIT:
        raise ValueError
    fields = info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    return hashlib.sha256(str(fields).encode()).hexdigest()[:32]


def annotate(page, token, *, transcript=None, conversation=None):
    """Decorate a browser response only. Keep native transcripts and MCP text untouched."""
    messages = page.get("messages") or []
    if not any(m.get("role") == "assistant" and "file:///" in (m.get("text") or "") for m in messages):
        return page
    try:
        if transcript:
            thread = antigravity.thread_id(transcript)
        elif conversation and conversation.startswith("agy:"):
            thread = conversation[4:]
        else:
            return page
        if not thread or not antigravity.lookup(thread):
            return page
        prefix = str(antigravity.home() / "brain" / thread) + "/"
        result = []
        with _directory(thread) as folder:
            for msg in messages:
                images = {}
                if msg.get("role") == "assistant":
                    for target in _LINK.findall(msg.get("text") or ""):
                        path = unquote(target[7:])
                        name = path.removeprefix(prefix)
                        if path == name or not _valid(name):
                            continue
                        try:
                            version = _version(os.stat(name, dir_fd=folder, follow_symlinks=False))
                        except (OSError, ValueError):
                            continue
                        images[target] = "/api/chat-image?" + urlencode({
                            "thread": thread, "name": name, "sig": _signature(token, thread, name), "v": version})
                        if len(images) >= 64:
                            break
                result.append(dict(msg, chat_images=images) if images else msg)
        return dict(page, messages=result)
    except (OSError, ValueError, RuntimeError):
        return page


def _read(thread, name, head):
    if not antigravity.lookup(thread):
        raise ValueError
    with _directory(thread) as folder:
        version = _version(os.stat(name, dir_fd=folder, follow_symlinks=False))
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(name, flags, dir_fd=folder), "rb") as stream:
            info = os.fstat(stream.fileno())
            if _version(info) != version or not followups.is_image(name, stream.read(12)):
                raise ValueError
            stream.seek(0)
            data = b"" if head else stream.read(info.st_size)
            if _version(os.fstat(stream.fileno())) != version:
                raise ValueError
            return version, info.st_size, data


async def serve(request, token):
    try:
        thread, name, sig = (request.query[key] for key in ("thread", "name", "sig"))
        if not _valid(name) or not sig.isascii() or not hmac.compare_digest(sig, _signature(token, thread, name)):
            raise ValueError
        version, size, data = await asyncio.to_thread(_read, thread, name, request.method == "HEAD")
    except (KeyError, OSError, ValueError, RuntimeError):
        raise web.HTTPNotFound() from None
    return web.Response(body=data, content_type=_TYPES[Path(name).suffix.lower()], headers={
        "Content-Length": str(size), "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox", "X-AIHub-File-Version": version})
