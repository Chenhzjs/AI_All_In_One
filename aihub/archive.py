"""Read a bounded ZIP directory for the file preview. Never open archive members."""
import io
import os
import re
import zipfile
from pathlib import Path, PurePosixPath


MAX_DIRECTORY = 1024 * 1024
MAX_ENTRIES = 2000
MAX_NAME_CHARS = 128 * 1024


class _IndexReader(io.FileIO):
    # ZipFile reads the entire central directory up front, before infolist() can be limited.
    # Bound that read, not the archive itself, so large downloads with small indexes work.
    def read(self, size=-1):
        if size > MAX_DIRECTORY:
            raise zipfile.LargeZipFile
        # Older Python versions use read() for the final 64 KiB comment search.
        return super().read(MAX_DIRECTORY if size < 0 else size)


def _member(info: zipfile.ZipInfo) -> dict | None:
    name = info.filename.replace("\\", "/")
    if len(name) > 1024 or "\0" in info.orig_filename or re.search(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", name):
        return None
    path = PurePosixPath(name)
    if not path.parts or path.is_absolute() or ".." in path.parts or len(path.parts) > 32:
        return None
    if re.match(r"[A-Za-z]:", path.parts[0]):
        return None
    return {"path": path.as_posix(), "size": info.file_size, "dir": name.endswith("/")}


def zip_listing(path: Path) -> dict:
    if not path.is_file():
        raise FileNotFoundError
    if path.suffix.lower() != ".zip":
        raise ValueError("Choose a ZIP file.")
    entries = []
    truncated = False
    remaining = MAX_NAME_CHARS
    try:
        with _IndexReader(path, "rb") as stream, zipfile.ZipFile(stream) as archive:
            stat = os.fstat(stream.fileno())
            for info in archive.infolist():
                if len(entries) >= MAX_ENTRIES:
                    truncated = True
                    break
                item = _member(info)
                if item is None:
                    truncated = True
                    continue
                remaining -= len(item["path"])
                if remaining < 0:
                    truncated = True
                    break
                entries.append(item)
    except zipfile.LargeZipFile:
        raise ValueError("The ZIP directory is too large to preview.") from None
    except (zipfile.BadZipFile, OSError, ValueError, OverflowError, NotImplementedError):
        raise ValueError("Could not read the ZIP directory.") from None
    return {"size": stat.st_size, "mtime": stat.st_mtime, "entries": entries, "truncated": truncated}
