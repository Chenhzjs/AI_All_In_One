"""Discover project deliverables without reading file contents or moving any files."""
from __future__ import annotations

import os
import re
import stat
from contextlib import contextmanager, suppress
from itertools import islice
from pathlib import Path, PurePosixPath
from urllib.parse import unquote


MAX_ITEMS = 300
MAX_ENTRIES = 6000
MAX_REFERENCES = 512
_OUTPUTS = set("""artifacts deliverables output outputs out export exports reports report release releases
                  docs documents previews preview screenshots 产出 输出 交付 交付物 导出 报告 文档 预览 截图""".split())
_SKIP = set("""tasks node_modules vendor target build dist coverage __pycache__ venv cache tmp temp
               logs backups config settings credentials private secrets""".split())
_CONTROL = {"agents", "claude", "gemini", "tasks", "task", "changelog", "license", "contributing",
            "package", "package-lock", "tsconfig", "manifest", "mcp"}
_TYPES = set("""md markdown txt pdf rtf doc docx ppt pptx xls xlsx csv tsv odt odp ods epub html htm excalidraw
                zip 7z tar tgz rar png jpg jpeg gif webp avif heic tif tiff mp4 mov webm wav mp3 m4a""".split())
_PRIVATE = re.compile(r"(?:^|[-_. ])(?:api[-_ ]?keys?|keys?|secrets?|tokens?|auth|passwords?|passwd|credentials?|"
                      r"private|cookies?|sessions?|config|settings|env|tmp|temp|backup|bak|id_rsa|ssh)(?:[-_. ]|$)")
_REFERENCE = re.compile(r'\]\((<[^>\n]{1,1024}>|[^)\n]{1,1024})\)|\x60([^\x60\n]{1,1024})\x60|'
                        r'"([^"\n]{1,1024})"|([^\s\x60"()[\]<>,;，；。：“”]+)')


def _safe(name: str) -> bool:
    return bool(name and len(name) <= 255 and not name.startswith((".", "~", "#"))
                and name.casefold() not in _SKIP and not _PRIVATE.search(name.casefold())
                and not re.search(r"[\\/:*\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", name))


def _eligible(name: str, explicit: bool) -> bool:
    stem, _, ext = name.casefold().rpartition(".")
    return (bool(stem) and stem not in _CONTROL and not re.fullmatch(r"t-\d+", stem)
            and (explicit or stem != "readme")
            and (ext in _TYPES or name.casefold().endswith(".tar.gz") or explicit and ext == "json"))


def _references(root: Path, tasks: list[dict]):
    remaining = 256 * 1024
    for task in reversed(tasks[-500:]):
        if remaining <= 0:
            break
        if task.get("context_sharing") == "off":
            continue
        project, tid = task.get("project", ""), task.get("id", "")
        if not isinstance(project, str) or not isinstance(tid, str) or not re.fullmatch(r"[A-Za-z]+-\d+", tid):
            continue
        texts = [task.get("summary"), task.get("description")]
        activity = task.get("activity")
        if isinstance(activity, list):
            texts.extend(a.get("text") for a in reversed(activity[-25:]) if isinstance(a, dict))
        text = "\n".join(s[:8192] for s in texts if isinstance(s, str))[:min(remaining, 24576)]
        remaining -= len(text)
        for match in _REFERENCE.finditer(text):
            raw = next(s for s in match.groups() if s).strip("<>'").rstrip(".")
            if "." not in raw or len(raw) > 1024:
                continue
            if raw.startswith("file:///"):
                raw = raw.removeprefix("file://")
            path = PurePosixPath(unquote(re.split(r"[?#]", raw, 1)[0]))
            if path.is_absolute():
                try:
                    path = path.relative_to(root)
                except ValueError:
                    continue
                if path.parts[:1] != ("projects",):
                    continue
            parts = path.parts
            if parts[:1] == ("projects",):
                parts = parts[1:]
                if project and parts[:1] != (project,):
                    continue
            else:
                parts = (project, *parts)
            if 2 <= len(parts) <= 16 and _eligible(parts[-1], True) and all(map(_safe, parts)):
                yield parts, tid


@contextmanager
def _folder(parent, name):
    # Never follow a directory symlink, even if a build replaces a folder during a scan.
    if os.name == "posix":
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            yield fd
        finally:
            os.close(fd)
    else:
        path = Path(parent, name) if parent else Path(name)
        if path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError("Not a project directory")
        yield path


def project_artifacts(root: Path, tasks: list[dict]) -> list[dict]:
    """Return the newest project files. Only explicit task references establish attribution."""
    found = {}
    remaining = MAX_ENTRIES

    def add(parts, info, tid=""):
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return
        rel = "projects/" + "/".join(parts)
        found.setdefault(rel, dict(rel=rel, name=parts[-1], project=parts[0], task=tid,
                                   size=info.st_size, mtime=info.st_mtime))

    def referenced(folder, parts, tid, depth=0):
        name = parts[depth]
        if depth == len(parts) - 1:
            info = (os.stat(name, dir_fd=folder, follow_symlinks=False) if os.name == "posix"
                    else (folder / name).lstat())
            add(parts, info, tid)
        else:
            with _folder(folder, name) as child:
                referenced(child, parts, tid, depth + 1)

    def scan(folder, parts=()):
        nonlocal remaining
        with os.scandir(folder) as entries:
            for entry in islice(entries, 500):
                if remaining <= 0:
                    return
                remaining -= 1
                name = entry.name
                if not _safe(name):
                    continue
                with suppress(OSError):
                    if entry.is_dir(follow_symlinks=False):
                        if len(parts) >= 4 or len(parts) == 1 and name.casefold() not in _OUTPUTS:
                            continue
                        with _folder(folder, name) as child:
                            scan(child, (*parts, name))
                    elif parts and _eligible(name, False):
                        add((*parts, name), entry.stat(follow_symlinks=False))

    with suppress(OSError), _folder(None, root) as workspace, _folder(workspace, "projects") as projects:
        for parts, tid in islice(_references(root, tasks), MAX_REFERENCES):
            with suppress(OSError):
                referenced(projects, parts, tid)
        scan(projects)
    return sorted(found.values(), key=lambda item: (-item["mtime"], item["rel"]))[:MAX_ITEMS]
