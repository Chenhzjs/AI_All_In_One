"""Publish one current copy of a shared artifact, without retaining old versions."""
from __future__ import annotations

import hashlib
import os
import secrets
import stat
import threading
import unicodedata
from contextlib import ExitStack, suppress
from pathlib import Path

from .artifacts import _folder

_uploads = threading.Lock()
_UNCHECKED = object()


def _current(folder, name):
    try:
        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_mode & 0o222:
        raise ValueError("Choose a writable shared file without links.")
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mode & 0o777


def _parts(rel):
    parts = rel.split("/") if isinstance(rel, str) else []
    if (not 2 <= len(parts) <= 64 or parts[0] != "artifacts"
            or any(not p or p.startswith(".") or not p.isprintable() or "\\" in p or ":" in p for p in parts)):
        raise ValueError("Choose a file in the shared artifacts folder.")
    return parts


def check_upload(root: Path, directory: str, names: list[str]):
    """Pin the folder while checking every destination, before publishing any file."""
    if not names:
        raise ValueError("Choose files to upload.")
    keys = set()
    for name in names:
        if _parts(f"{directory}/{name}")[-1] != name:
            raise ValueError("Choose a filename without directories.")
        key = unicodedata.normalize("NFC", name).casefold()
        if key in keys:
            raise ValueError(f"Duplicate filename in this upload: {name}")
        keys.add(key)
    try:
        with ExitStack() as stack:
            folder = stack.enter_context(_folder(None, root))
            for part in directory.split("/"):
                folder = stack.enter_context(_folder(folder, part))
            expected = {name: _current(folder, name) for name in names}
    except FileNotFoundError:
        expected = dict.fromkeys(names)
    except OSError:
        raise ValueError("Check the shared folder and file permissions.") from None
    # A confirmation only covers the same batch and the same destination versions.
    stamp = hashlib.sha256(repr((directory, expected)).encode()).hexdigest()
    return expected, stamp


def replace_artifact(root: Path, rel: str, content: bytes, *, require_existing: bool = False,
                     expected=_UNCHECKED) -> bool:
    """Atomically upload under artifacts/. Return True when replacing an existing file."""
    parts = _parts(rel)
    if not isinstance(content, (bytes, bytearray)):
        raise ValueError("Choose a file in the shared artifacts folder.")
    if os.name != "posix":
        raise ValueError("Atomic artifact uploads require a POSIX hub.")

    # Pin every directory. A path check alone is stale if a folder is replaced during an upload.
    try:
        with _uploads, ExitStack() as stack:
            folder = stack.enter_context(_folder(None, root))
            for part in parts[:-1]:
                if not require_existing:
                    with suppress(FileExistsError):
                        os.mkdir(part, 0o700, dir_fd=folder)
                folder = stack.enter_context(_folder(folder, part))
            name = parts[-1]
            old = _current(folder, name)
            if expected is not _UNCHECKED and expected != old:
                raise ValueError("The file changed during upload. Check the latest version.")
            if require_existing and old is None:
                raise ValueError("This artifact no longer exists. Refresh the list.")
            temp = ".upload-" + secrets.token_hex(12)
            fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=folder)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    if old:
                        os.fchmod(fd, old[-1])
                    os.fsync(fd)
                if old:
                    if _current(folder, name) != old:
                        raise ValueError("The artifact changed during upload. Refresh the list.")
                    os.replace(temp, name, src_dir_fd=folder, dst_dir_fd=folder)
                    temp = None
                else:
                    # An independent writer may have created the destination while we were writing.
                    os.link(temp, name, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
            finally:
                if temp:
                    os.unlink(temp, dir_fd=folder)
            return old is not None
    except OSError as exc:
        raise ValueError("Could not save the artifact. Check the folder, permissions and free space.") from exc
