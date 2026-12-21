"""Per-session, file-by-file exchange. Only the review side may inspect the project."""
from __future__ import annotations

import difflib
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import unicodedata
from contextlib import contextmanager
from pathlib import Path


_LIMIT = 256 * 1024
_INDEX = "files.json"
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_BLOCKED = {"tasks", "node_modules", "__pycache__", "venv", "agents.md", "claude.md",
            "gemini.md", "credentials", "secrets", "keychains", "private_keys"}
_SECRET_NAME = re.compile(
    r"(^|[._-])(env|id_(rsa|dsa|ecdsa|ed25519)|credentials?|secrets?|passwords?|"
    r"private[._-]?key|service[._-]?account|api[._-]?key|keychain|netrc)([._-]|$)"
    r"|^(auth|tokens?)\.(json|toml|ya?ml)(\.|$)|\.(key|pem|p12|pfx|kdbx?|jks|der|cer|crt)(\.|$)"
)
_SECRET = re.compile(
    r"-----BEGIN [\w ]*PRIVATE KEY-----|\b(?:sk-[a-z0-9_-]{16,}|gh[pousr]_[a-z0-9]{20,}|"
    r"github_pat_[a-z0-9_]{20,}|AKIA[A-Z0-9]{16}|AIza[\w-]{32,}|xox[baprs]-[\w-]{12,})"
    r"|\bbearer\s+[\w./+=-]{12,}|://[^/\s:@]+:[^/\s@]+@"
    r"|(?:api[_-]?key|password|secret|access[_-]?token|auth[_-]?token|client[_-]?secret|\btoken)"
    r"""['"]?\s*[:=]\s*(?:['"][^'"\r\n]+['"]|[\w./+=-]{8,})""", re.I
)


def _path(path: str) -> str:
    if not isinstance(path, str):
        raise ValueError("Specify a relative file path.")
    path = unicodedata.normalize("NFC", path.removeprefix("./"))
    parts = path.split("/")
    if (len(path) > 768 or len(parts) > 32 or re.search(r'[\\:*?\[\]{}<>|"]', path)
            or any(unicodedata.category(c).startswith("C") for c in path)
            or any(not p or p != p.strip() or p.startswith(".") or p.endswith(".")
                   or len(p.encode()) > 240 or p.casefold() in _BLOCKED
                   or _SECRET_NAME.search(p.casefold()) for p in parts)):
        raise ValueError("Use an explicit project filename outside private, hidden and reserved paths.")
    return path


def _text(content: str) -> str:
    if (not isinstance(content, str) or len(content) > _LIMIT
            or re.search(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f\ud800-\udfff]", content)
            or len(content.encode()) > _LIMIT):
        raise ValueError("Only UTF-8 text or source code up to 256 KiB is supported.")
    if _SECRET.search(content):
        raise ValueError("Remove possible credentials before exchanging this file.")
    return content


def _hash(content: str | None) -> str | None:
    return None if content is None else hashlib.sha256(content.encode()).hexdigest()


@contextmanager
def _locked(root: Path):
    fd = os.open(root, _DIR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _folder(root: int, name: str, create=False):
    """Pin each directory component. Never use a previously checked string path for IO."""
    fd = os.dup(root)
    try:
        for part in name.split("/")[:-1]:
            try:
                child = os.open(part, _DIR, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    yield None
                    return
                os.mkdir(part, 0o700, dir_fd=fd)
                child = os.open(part, _DIR, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _read(root: int, name: str, *, index=False) -> str | None:
    with _folder(root, name) as fd:
        if fd is None:
            return None
        try:
            handle = os.open(name.split("/")[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=fd)
        except FileNotFoundError:
            return None
        with os.fdopen(handle, "rb") as stream:
            info = os.fstat(handle)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Choose a regular file without links.")
            limit = 48 * 1024 * 1024 if index else _LIMIT
            raw = stream.read(limit + 1)
            if len(raw) > limit:
                raise ValueError("File exceeds the exchange size limit.")
            text = raw.decode("utf-8")
            return text if index else _text(text)


def _put(root: int, name: str, content: str, prior: str | None, *, index=False):
    """New files must not clobber a late arrival. Existing files must match the review."""
    with _folder(root, name, create=True) as fd:
        leaf = name.split("/")[-1]
        tmp = ".exchange-" + secrets.token_hex(12)
        handle = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(content.encode())
                stream.flush()
                os.fsync(handle)
                if prior is None:
                    os.link(tmp, leaf, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                else:
                    if _read(fd, leaf, index=index) != prior:
                        raise ValueError("The file changed. Review again before approving.")
                    info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_mode & 0o222:
                        raise ValueError("The exchange target must be a writable regular file.")
                    os.fchmod(handle, info.st_mode & 0o777)
                    os.replace(tmp, leaf, src_dir_fd=fd, dst_dir_fd=fd)
                    tmp = None
        finally:
            if tmp:
                os.unlink(tmp, dir_fd=fd)


def _summary(state, *, public=False):
    rows = [{k: r[k] for k in ("id", "kind", "path", "status")} for r in state["reviews"]]
    if public:
        for row in rows:
            if row["status"] == "conflict":
                row["status"] = "denied"
    return {"files": sorted(state["files"]), "reviews": rows}


def _copy(fd, state, path):
    entry = state["files"].get(path)
    if entry is None:
        return None
    value = _read(fd, "work/" + path)
    if value is None or _hash(value) != entry["digest"]:
        raise ValueError("The private copy changed outside the exchange.")
    return value


def _store(fd, state, path, content, previous):
    files = state["files"]
    if path not in files and len(files) >= 64:
        raise ValueError("This session has reached its limit of 64 files.")
    _put(fd, "work/" + path, content, previous)
    entry = files.setdefault(path, {"base": None, "baseline": ""})
    entry["digest"] = _hash(content)
    return entry


def _review(state, id):
    if not isinstance(id, str) or not re.fullmatch("[a-f0-9]{32}", id):
        raise ValueError("Invalid file review.")
    for row in state["reviews"]:
        if row["id"] == id and row["status"] == "pending":
            return row
    raise ValueError("This file review is no longer pending.")


def _proposal(original, entry, working):
    """Only splice a previously granted, uniquely identifiable span into the original."""
    baseline = entry["baseline"]
    if original is None or baseline == original:
        return working, False, False
    start = original.find(baseline)
    if (not entry.get("manual") and baseline.strip() and start >= 0
            and original.find(baseline, start + 1) == -1):
        return original[:start] + working + original[start + len(baseline):], True, False
    return original, False, True


def _diff(before, after, name):
    left, right = before.splitlines(True), after.splitlines(True)
    # Limit worst-case SequenceMatcher cost on repetitive, untrusted inputs.
    if len(left) + len(right) > 6000:
        return "Diff omitted for a large file. Review the complete text."
    lines = difflib.unified_diff(left, right, "a/" + name, "b/" + name)
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                   for line in lines)


class IsolatedFiles:
    def __init__(self, project: Path, private: Path, mapping=None):
        self.project = project
        self.private = private
        self.mapping = mapping

    @contextmanager
    def _state(self):
        try:
            with _locked(self.private) as fd:
                raw = _read(fd, _INDEX, index=True)
                state = json.loads(raw) if raw is not None else {"files": {}, "reviews": []}
                yield fd, state
                updated = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
                if updated != raw:
                    _put(fd, _INDEX, updated, raw, index=True)
        except (OSError, UnicodeError, KeyError, json.JSONDecodeError) as exc:
            raise ValueError("Cannot open this exchange file safely.") from exc

    def _queue(self, paths: list[str], kind: str) -> dict:
        if not isinstance(paths, list) or not 1 <= len(paths) <= 32:
            raise ValueError("Provide 1 to 32 relative filenames.")
        with self._state() as (fd, state):
            rows = state["reviews"]
            for value in paths:
                path = _path(value)
                working = _copy(fd, state, path)
                if kind == "submit" and working is None:
                    raise ValueError("Only private copies can be submitted.")
                current = next((r for r in rows if r["path"] == path and r["status"] == "pending"), None)
                if current:
                    if current["kind"] != kind:
                        raise ValueError("A different review is pending for this file.")
                    continue
                if len(rows) >= 512:
                    raise ValueError("This session has reached its review limit.")
                rows.append(dict(id=secrets.token_hex(16), kind=kind, path=path,
                                 status="pending", snapshot=_hash(working)))
            return _summary(state, public=True)

    def request(self, paths: list[str]) -> dict:
        return self._queue(paths, "request")

    def submit(self, paths: list[str]) -> dict:
        return self._queue(paths, "submit")

    def list_files(self) -> dict:
        with self._state() as (_, state):
            return _summary(state, public=True)

    def prior_grants(self):
        """Legacy approved content only. Never discover names in unapproved proposals."""
        with self._state() as (_, state):
            return {path: entry["baseline"] for path, entry in state["files"].items()
                    if entry.get("base") is not None and entry.get("baseline")}

    def snapshot(self) -> dict[str, str]:
        """Copy only tracked files for checks, without walking the host filesystem."""
        with self._state() as (fd, state):
            return {_path(path): _copy(fd, state, path) for path in state["files"]}

    def read(self, path: str) -> dict:
        path = _path(path)
        with self._state() as (fd, state):
            value = _copy(fd, state, path)
            if value is None:
                raise ValueError("Request this file and wait for approval first.")
            return {"path": path, "content": value}

    def write(self, path: str, content: str) -> dict:
        path, content = _path(path), _text(content)
        with self._state() as (fd, state):
            prior = _copy(fd, state, path)
            if content != prior:
                _store(fd, state, path, content, prior)
                for row in state["reviews"]:
                    if row["path"] == path and row["status"] == "pending":
                        row["status"] = "conflict"
            return {"path": path, "bytes": len(content.encode())}

    def view(self) -> dict:
        with self._state() as (_, state):
            return _summary(state)

    @contextmanager
    def _project(self):
        project, private = self.project.resolve(), self.private.resolve()
        if project.is_relative_to(private) or private.is_relative_to(project):
            raise ValueError("Exchange storage must be separate from the project.")
        with _locked(self.project) as fd:
            yield fd

    def _preview(self, project, fd, state, row):
        path = _path(row["path"])
        working = _copy(fd, state, path)
        if _hash(working) != row["snapshot"]:
            raise ValueError("The copy changed. Submit a new review.")
        original = _read(project, path)
        agent_copy = working
        if self.mapping and working is not None:
            working = _text(self.mapping.restore(working))
        entry = state["files"].get(path, {})
        manual = excerpt = False
        if row["kind"] == "request":
            if original is None:
                raise ValueError("Project file unavailable. Deny or retry this request.")
            content = original
        else:
            if _hash(original) != entry["base"]:
                row["status"] = "conflict"
                return None
            content, excerpt, manual = _proposal(original, entry, working)
        baseline = entry.get("baseline", "")
        before, after = (baseline, working) if manual else (original or "", content)
        inputs = [row["id"], path, _hash(original), row["snapshot"], _hash(baseline)]
        extra = {}
        if self.mapping:
            inputs.append(self.mapping.revision())
            additions = []
            if row["kind"] == "submit":
                additions = self.mapping.proposed(path, baseline, agent_copy, original or "", new_file=original is None)
            extra = dict(mapping=True, mapped_path=self.mapping.encode(path, issue=False),
                         mapped_content=agent_copy or "", introduced=additions)
        return dict(id=row["id"], path=path, kind=row["kind"], original=original or "",
                    content=content, working=working or "", baseline=baseline, has_copy=working is not None,
                    manual_merge=manual, excerpt=excerpt, revision=_hash(json.dumps(inputs)),
                    diff=_diff(before, after, path), **extra)

    def preview(self, id: str) -> dict:
        with self._state() as (fd, state), self._project() as project:
            result = self._preview(project, fd, state, _review(state, id))
            if result is not None:
                return result
        raise ValueError("The project file conflicts with the approved baseline. Request a fresh copy.")

    def decide(self, id: str, action: str, revision: str = "", content: str | None = None) -> dict:
        with self._state() as (fd, state):
            row = _review(state, id)
            if action == "deny":
                row["status"] = "denied"
                return _summary(state)
            if action != "approve":
                raise ValueError("Choose approve or deny.")
            with self._project() as project:
                review = self._preview(project, fd, state, row)
                if review is not None:
                    if not revision or review["revision"] != revision:
                        raise ValueError("Review the latest file before approving.")
                    text = _text(review["content"] if content is None else content)
                    path = review["path"]
                    original = review["original"]
                    if row["kind"] == "request":
                        prior = _copy(fd, state, path)
                        released = text
                        if self.mapping:
                            _, released = self.mapping.release(path, text)
                            # Commit a recoverable inverse before a token can reach an agent copy.
                            self.mapping.flush()
                        entry = _store(fd, state, path, released, prior)
                        entry.update(base=_hash(original), baseline=text, manual=False)
                    else:
                        if self.mapping:
                            text = _text(self.mapping.restore(text))
                        entry = state["files"][path]
                        working = review["working"]
                        if review["manual_merge"] and text.strip() in (original.strip(), working.strip()):
                            raise ValueError("Integrate the changes into the complete original before approval.")
                        if review["excerpt"] and text.strip() == working.strip() and text != review["content"]:
                            raise ValueError("Review the complete file including the unshared sections.")
                        prior = original if entry["base"] is not None else None
                        if prior is not None:
                            backup = "backups/" + row["id"]
                            if _read(fd, backup) != prior:
                                _put(fd, backup, prior, None)
                        _put(project, path, text, prior)
                        if self.mapping:
                            self.mapping.accept(path, text, review["introduced"])
                        # Keep host-only edits out of work/ and out of all public results.
                        entry.update(base=_hash(text), baseline=working,
                                     manual=review["manual_merge"] or text != review["content"])
                    row["status"] = "approved"
                    return _summary(state)
        raise ValueError("The project file conflicts with the approved baseline. Request a fresh copy.")
