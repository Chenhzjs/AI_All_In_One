"""Project-scoped, reversible aliases. Only the host ever opens the dictionary."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import json
import keyword
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import stat

from .isolated_files import _hash, _locked, _path, _put, _read, _text
from .isolated_symbols import declared_names, privacy_candidates


# Reserve a case-sensitive, valid identifier. It can also be embedded in a longer identifier.
_PREFIX = re.compile(r"AihX", re.I)
_ALIAS = re.compile(r"AihX[0-9a-f]{16}Z")
_KINDS = {"project", "private", "email", "home", "host", "codename", "symbol"}
_SYMBOL = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_LIMIT = 4096
_GENERIC = {"local", "project", "default", "main", "class", "false", "true", "none", "index",
            "return", "this", "self", "value", "const", "function", "public", "private", "static",
            "null", "string", "number", "result", "data", "name", "text", "object", "import",
            "request_files", "list_files", "read_file", "write_file", "submit_files", "run_checks", "aihub",
            "update_task", "read_member", "task_brief", "ask_agent", "claude", "codex", "gemini"}


def _key(name):
    return (-len(name), name)


def _identifier(name):
    return (isinstance(name, str) and 2 <= len(name) <= 128 and not _PREFIX.search(name)
            and not name.startswith("__") and name.casefold() not in _GENERIC
            and not keyword.iskeyword(name) and re.fullmatch(r"[^\W\d][\w.-]*", name)
            and not name.endswith((".", "-")) and ".." not in name)


def _distinct(name):
    """Avoid turning common words, local variables or standard names into private identifiers."""
    return bool(_identifier(name) and (re.search(r"[a-z][A-Z]", name)
                                       or re.search(r"[a-zA-Z]_[a-zA-Z]", name)
                                       or not name.isascii()))


def _split(left, right):
    # Split snake case, camel humps and names next to Chinese prose, not arbitrary substrings.
    return (not left or not right or not (left.isalnum() and right.isalnum())
            or left.isascii() != right.isascii() or left.islower() and right.isupper())


def _encode_json(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class ProjectMaps:
    """One private file per original project directory. No task, workspace or transcript writes."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(mode=0o700, exist_ok=True)
        if root.resolve() != root or root.stat().st_uid != os.getuid():
            raise ValueError("Use private local mapping storage.")
        root.chmod(0o700)

    @contextmanager
    def open(self, state, *, preview=False):
        key = _hash(_encode_json([state["project"], state["directory"]]))
        filename = key + ".json"
        try:
            with _locked(self.root) as fd:
                raw = _read(fd, filename, index=True)
                if raw is None:
                    if state.get("map_id"):
                        raise ValueError("Project mapping is missing. Restore its private backup before continuing.")
                    data = dict(version=1, project=key, seed=secrets.token_hex(32), entries={}, grants={}, introduced={})
                else:
                    if stat.S_IMODE(os.stat(filename, dir_fd=fd, follow_symlinks=False).st_mode) & 0o077:
                        raise ValueError("Check permissions on the private mapping file.")
                    data = json.loads(raw)
                if (data["version"] != 1 or data["project"] != key
                        or not re.fullmatch("[a-f0-9]{64}", data["seed"])
                        or any(not isinstance(data[k], dict) for k in ("entries", "grants", "introduced"))):
                    raise ValueError("Invalid project mapping.")
                identity = _hash(data["seed"])
                if state.get("map_id", identity) != identity:
                    raise ValueError("Project mapping changed unexpectedly. Check the original backup.")

                def save():
                    nonlocal raw
                    if preview:
                        return
                    updated = _encode_json(data)
                    if len(updated.encode()) > 8 * 1024 * 1024:
                        raise ValueError("The project mapping has reached its size limit.")
                    if updated != raw:
                        _put(fd, filename, updated, raw, index=True)
                        raw = updated

                book = Book(data, state["id"], save)
                project = state["project"]
                if _identifier(project):
                    book.add(project, "project")
                yield book
                book.flush()
                if not preview:
                    state["map_id"] = identity
        except (OSError, TypeError, KeyError, AttributeError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("Cannot safely open the private project mapping. No unmasked fallback.") from exc


class Book:
    def __init__(self, data, sid, save):
        self.data, self.sid, self.save = data, sid, save
        self.entries = data["entries"]
        self.introduced = data["introduced"]
        self.local = data.get("forms", {}).get(sid, {})
        self.staged = data.get("staged", {}).get(sid, {})
        self.issued = set(data["grants"].get(sid, []))
        self.derived = dict(self.local)
        self.derived.update({name: alias for name, alias in self.introduced.items() if name != alias})
        self.by_alias = {}
        self.pattern = None
        for name, row in self.entries.items():
            if row["kind"] not in _KINDS or row["alias"] != self.alias(name) or not name or _PREFIX.search(name):
                raise ValueError("Invalid entry in project mapping.")
            self.by_alias[row["alias"]] = name
        for original, alias in self.derived.items():
            expanded = _ALIAS.sub(lambda m: self.by_alias.get(m[0], m[0]), alias)
            if expanded != original or _PREFIX.search(expanded):
                raise ValueError("Cannot verify an introduced name. Restore the private mapping.")
        if not self.issued.issubset(self.by_alias):
            raise ValueError("Incomplete project mapping. Check the private backup.")

    def alias(self, name):
        digest = hmac.new(bytes.fromhex(self.data["seed"]), name.encode(), "sha256").hexdigest()[:16]
        return "AihX" + digest + "Z"

    def flush(self):
        if self.issued:
            self.data["grants"][self.sid] = sorted(self.issued)
        self.save()

    def revision(self):
        return _hash(_encode_json([self.entries, self.introduced, self.local]))

    def summary(self, detail=False):
        result = dict(active=True, count=len(self.entries), introduced=len(self.introduced), revision=self.revision())
        if detail:
            result["entries"] = [dict(original=name, **row) for name, row in sorted(self.entries.items())]
            result["introduced"] = [dict(name=alias, restored=original)
                                    for original, alias in sorted(self.introduced.items())]
        return result

    def add(self, name, kind):
        if name in self.entries:
            return
        if len(self.entries) >= _LIMIT:
            raise ValueError("Too many private names. Share a smaller excerpt.")
        if _PREFIX.search(name):
            raise ValueError("The reserved alias prefix is already in use. Check this name.")
        alias = self.alias(name)
        if alias in self.by_alias:
            raise ValueError("Project alias collision. Check the private mapping.")
        self.entries[name] = dict(alias=alias, kind=kind)
        self.by_alias[alias] = name
        self.pattern = None

    def register(self, names, revision):
        if self.revision() != revision:
            raise ValueError("Project mapping changed. Refresh before adding names.")
        if not isinstance(names, list) or not 1 <= len(names) <= 64:
            raise ValueError("Add 1 to 64 private names.")
        for name in names:
            if not _identifier(name):
                raise ValueError("Use an exact private identifier, 2–128 characters, without spaces or wildcards.")
            _text(name)
            self.add(name, "private")

    def discover(self, text, *, path="", message=False):
        """Learn from released material only. Never scan the project or unrelated conversations."""
        if _PREFIX.search(text):
            raise ValueError("Reserved alias in the original. Check the file or message before sharing.")
        for name, kind in privacy_candidates(text).items():
            if len(name) <= 512 and (kind != "codename" or _identifier(name)):
                self.add(name, kind)
        names = set()
        if path:
            names.update(declared_names(path, text))
            names.update(PurePosixPath(part).stem for part in path.split("/"))
        if message:
            names.update(m[0] for m in _SYMBOL.finditer(text) if 3 <= len(m[0]) <= 128)
        # Do not alias a derived identifier a second time. Its components stay recognizable.
        pending = {name for group in self.staged.values() for name in group}
        candidates = {n for n in names if n not in self.entries and n not in self.introduced
                      and n not in pending and _distinct(n)}
        if candidates:
            prior = self._matcher()
            for name in sorted(candidates, key=_key):
                if not prior or self._sub(name, prior) == name:
                    self.add(name, "symbol")

    def _matcher(self):
        if (self.entries or self.derived) and not self.pattern:
            names = self.entries.keys() | self.derived.keys()
            self.pattern = re.compile("|".join(map(re.escape, sorted(names, key=_key))))
        return self.pattern

    def _sub(self, text, pattern):
        def replace(m):
            start, end = m.span()
            name = m[0]
            # Compound project identifiers can be embedded in other files' undeclared references.
            # Preserve the inner token even before a corresponding declaration has been staged.
            embedded = len(name) >= 6 and name.isidentifier() and _distinct(name)
            if embedded or ((_split(text[start-1:start] if start else "", name[0]) or not name[0].isascii())
                            and (_split(name[-1], text[end:end+1]) or not name[-1].isascii())):
                return self.entries[name]["alias"] if name in self.entries else self.derived[name]
            return name
        return pattern.sub(replace, text)

    def encode(self, text, *, issue=True):
        if _PREFIX.search(text):
            raise ValueError("An original contains a reserved alias. Check this input.")
        pattern = self._matcher()
        mapped = self._sub(text, pattern) if pattern else text
        if issue:
            self.issued.update(_ALIAS.findall(mapped))
        return mapped

    def reencode(self, text):
        """Protect any later registrations while keeping issued token spelling in new code."""
        parts = []
        previous = 0
        for token in _ALIAS.finditer(text):
            parts.extend([self.encode(text[previous:token.start()]), token[0]])
            previous = token.end()
        parts.append(self.encode(text[previous:]))
        return "".join(parts)

    def restore(self, text, *, strict=True):
        """Only tokens actually released to this session may contribute to a write."""
        def replace(m):
            token = m[0]
            if token in self.issued:
                return self.by_alias[token]
            return token

        original = _ALIAS.sub(replace, text)
        if strict and _PREFIX.search(original):
            raise ValueError("Unknown or altered alias. Copy exact names from your released files and retry.")
        return original

    def release(self, path, content):
        self.discover(content, path=path)
        return _path(self.encode(path)), _text(self.encode(content))

    def _remember(self, spelling):
        """Preserve both sides of an alias even without camel-case or word boundaries."""
        if not _PREFIX.search(spelling):
            return
        real = self.restore(spelling)
        if "/" in real or "\\" in real or len(real) > 256:
            raise ValueError("Use a private identifier, not a path, to derive this name.")
        expected = self.encode(real, issue=False)
        if expected == spelling:
            return
        if real in self.entries or real in self.derived or _PREFIX.search(expected):
            raise ValueError("A new name has more than one mapping. Choose a distinct name.")
        if len(self.local) >= _LIMIT:
            raise ValueError("Too many private name variants in this session.")
        self.local[real] = spelling
        self.data.setdefault("forms", {})[self.sid] = self.local
        self.derived[real] = spelling
        self.pattern = None

    def project_path(self, path):
        path = _path(path)
        for part in path.split("/"):
            self._remember(PurePosixPath(part).stem)
            self._remember(part)
        real = _path(self.restore(path))
        if _PREFIX.search(path) and self.encode(real, issue=False) != path:
            raise ValueError("The path cannot be mapped unambiguously. Use the exact released names.")
        return real

    def stage(self, path, content):
        # Remember the spelling within this conversation while the file is pending. Only a
        # reviewed merge may promote new identifiers for use in other sessions.
        names = declared_names(path, content)
        for identifier in names:
            self._remember(identifier)
        names.add(PurePosixPath(path).stem)
        self.staged[path] = sorted(self.restore(n) for n in names if _distinct(n) or _PREFIX.search(n))
        if sum(map(len, self.staged.values())) > _LIMIT:
            raise ValueError("Too many staged identifiers. Submit a smaller change.")
        self.data.setdefault("staged", {})[self.sid] = self.staged

    def proposed(self, path, baseline, agent_copy, original, *, new_file):
        """Track new names without inventing a missing original or changing the agent's API."""
        before = declared_names(path, baseline)
        protected = declared_names(path, original) - before
        new = {}
        candidates = declared_names(path, agent_copy)
        if new_file:
            filename = PurePosixPath(self.encode(path, issue=False))
            candidates.update(part for part in filename.parts[:-1] if _PREFIX.search(part) or _distinct(part))
            candidates.add(filename.name)
            if _distinct(filename.stem) or _PREFIX.search(filename.stem):
                candidates.add(filename.stem)
        for name in sorted(candidates):
            restored = self.restore(name)
            if restored in before:
                if name != restored and name != self.encode(restored, issue=False):
                    raise ValueError("A derived name overlaps an existing declaration. Rename it before merging.")
                continue
            if restored in protected or (restored in new and new[restored] != name):
                raise ValueError("A new name conflicts with another declaration. Rename it before merging.")
            expected = self.encode(restored, issue=False)
            if restored in self.introduced and self.introduced[restored] != name and name != expected:
                raise ValueError("A new name conflicts with a previously integrated identifier.")
            if name != expected and restored in self.entries:
                raise ValueError("A new name conflicts with an existing private identifier.")
            if restored not in before:
                new[restored] = name
        if len(new) > 512 or len(set(self.introduced) | set(new)) > _LIMIT:
            raise ValueError("Too many new identifiers. Submit a smaller change.")
        return [dict(name=alias, restored=original) for original, alias in sorted(new.items())]

    def accept(self, path, final, proposed):
        actual = declared_names(path, final) | set(PurePosixPath(path).parts) | {PurePosixPath(path).stem}
        self.staged.pop(path, None)
        for row in proposed:
            if row["restored"] in actual:
                self.introduced[row["restored"]] = row["name"]
                self.local.pop(row["restored"], None)
