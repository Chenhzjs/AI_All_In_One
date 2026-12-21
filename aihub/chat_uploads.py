"""Resumable chat uploads: chunks go to a hidden staging folder, the finished file moves into inbox/.

A manifest `<id>.json` (name, size, day) sits next to the partial `<id>.part`, so the browser can ask how far an
upload got after a dropped connection and continue from there.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

CHUNK_SIZE = 1024 * 1024
MAX_FILE_SIZE = 200 * 1024 * 1024
STAGING_NAME = ".chat-uploads"

_ID = re.compile(r"[0-9a-f]{32}")
_UNSAFE_NAME = re.compile(r"[/\\\x00-\x1f\x7f]")


def upload_name(name: str) -> str:
    """The filename component used in the shared inbox and in CLI attachment references."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)[-120:] or "file"


class UploadConflict(ValueError):
    """The upload exists with different metadata, or the client's offset is stale."""


class ChatUploads:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.directory = self.root / STAGING_NAME
        self._lock = threading.Lock()  # the hub calls us from worker threads

    def _paths(self, id: str) -> tuple[Path, Path]:
        if not isinstance(id, str) or not _ID.fullmatch(id):
            raise ValueError("Provide a valid chat upload ID.")
        return self.directory / f"{id}.json", self.directory / f"{id}.part"

    def _final(self, id: str, data: dict) -> Path:
        return self.root / "inbox" / data["day"] / f"{id}-{upload_name(data['name'])}"

    def _manifest(self, id: str) -> dict:
        manifest, _ = self._paths(id)
        try:
            return json.loads(manifest.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise FileNotFoundError("Chat upload not found.") from None
        except ValueError:
            raise UploadConflict("The saved upload metadata is invalid.") from None

    def _state(self, id: str, data: dict) -> dict:
        """Report progress; publish the file into inbox/ once every byte has arrived."""
        _, part = self._paths(id)
        final = self._final(id, data)
        if final.exists():
            offset = data["size"]
        else:
            offset = part.stat().st_size if part.exists() else 0
            if offset == data["size"]:
                final.parent.mkdir(parents=True, exist_ok=True)
                part.touch()  # an empty file has no chunks
                os.replace(part, final)
        return {"id": id, "name": data["name"], "size": data["size"], "offset": offset,
                "complete": final.exists()}

    def start(self, id: str, name: str, size: int) -> dict:
        manifest, _ = self._paths(id)
        if not isinstance(name, str) or not name.strip() or len(name) > 255 or _UNSAFE_NAME.search(name) \
                or name in (".", ".."):
            raise ValueError("Provide a valid attachment filename.")
        if type(size) is not int or not 0 <= size <= MAX_FILE_SIZE:
            raise ValueError("Chat uploads support files up to 200 MiB.")
        with self._lock:
            self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
            try:
                data = self._manifest(id)
            except FileNotFoundError:
                data = {"name": name, "size": size, "day": time.strftime("%Y-%m-%d")}
                manifest.write_text(json.dumps(data), encoding="utf-8")
            if (data["name"], data["size"]) != (name, size):
                raise UploadConflict("This upload ID belongs to a different attachment.")
            return self._state(id, data)

    def status(self, id: str) -> dict:
        with self._lock:
            return self._state(id, self._manifest(id))

    def append(self, id: str, offset: int, data: bytes) -> dict:
        if type(offset) is not int or not 0 < len(data) <= CHUNK_SIZE:
            raise ValueError("Provide a valid offset and an upload chunk of at most 1 MiB.")
        with self._lock:
            manifest = self._manifest(id)
            state = self._state(id, manifest)
            if state["complete"] or offset != state["offset"]:
                raise UploadConflict("The upload offset changed. Check progress before resuming.")
            if offset + len(data) > manifest["size"]:
                raise ValueError("This chunk exceeds the declared attachment size.")
            with self._paths(id)[1].open("ab") as stream:
                stream.write(data)
            return self._state(id, manifest)

    def reference(self, id: str) -> dict:
        """Workspace reference to a finished upload, for attaching it to a message."""
        with self._lock:
            data = self._manifest(id)
            if not self._state(id, data)["complete"]:
                raise UploadConflict("Wait for the attachment upload to finish before sending.")
        rel = self._final(id, data).relative_to(self.root).as_posix()
        return {"name": data["name"], "rel": rel, "url": "/fs/" + rel, "size": data["size"]}
