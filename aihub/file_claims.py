"""Advisory reservations for agents sharing a project. No source files are modified."""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import unicodedata
from pathlib import Path


LEASE_SECONDS = 30 * 60


def _key(value: str) -> str:
    # A Mac volume can treat different spellings of the same name as one file.
    return unicodedata.normalize("NFC", value.casefold())


def _paths(base: Path, paths: list[str]) -> dict[str, str]:
    if not isinstance(paths, list) or not 1 <= len(paths) <= 64:
        raise ValueError("Provide 1 to 64 project-relative filenames.")
    result = {}
    for path in paths:
        if (not isinstance(path, str) or not path.strip() or len(path) > 1024
                or re.search(r"[\\:*?\[\]{}\x00-\x1f\x7f]", path)):
            raise ValueError("Use explicit relative filenames without wildcards or control characters.")
        path = path.removeprefix("./")
        parts = path.split("/")
        if (any(p in ("", ".", "..") or _key(p) == ".git" for p in parts)
                or _key(parts[0]) in ("tasks", ".onboarding.json")):
            raise ValueError("Choose project files outside AIHub task state and .git.")
        target = base
        for i, part in enumerate(parts):
            target /= part
            # Reject aliases, including broken links, before probing any descendant.
            if target.is_symlink():
                raise ValueError("Use the real project-relative filename, without symbolic links.")
            if target.exists() and not (target.is_file() if i == len(parts) - 1 else target.is_dir()):
                raise ValueError("Reserve individual files only.")
        result.setdefault(_key(path), path)
    return result


def _same(a: dict, b: dict) -> bool:
    return (a["task"], a["created"], a["member"]) == (b["task"], b["created"], b["member"])


def _local(user: dict, task: dict) -> bool:
    return user["task"] == task["id"] and user["created"] == task.get("created", "")


def _label(user: dict, task: dict) -> str:
    return user["handle"] if _local(user, task) else user["task"]


class FileClaims:
    def __init__(self, root: Path, state_file: Path):
        self.projects = root / "projects"
        self.file = state_file

    def _load(self, now: int, *, expired: dict | None = None) -> dict:
        try:
            data = json.loads(self.file.read_text(encoding="utf-8"))
            for project, rows in list(data.items()):
                for key, row in list(rows.items()):
                    if key != _key(row["path"]) or type(row["expires"]) is not int:
                        raise ValueError("Invalid file reservation.")
                    for who in [row["owner"], *row["waiting"]]:
                        if not all(isinstance(who[k], str) for k in ("task", "created", "member", "handle")):
                            raise ValueError("Invalid reservation owner.")
                    if row["expires"] <= now:
                        if expired is not None:
                            expired[project, key] = row["owner"]
                        del rows[key]
                        continue
                    row["waiting"] = [w for w in row["waiting"] if w["since"] + LEASE_SECONDS > now]
                if not rows:
                    del data[project]
            return data
        except FileNotFoundError:
            return {}
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise ValueError("Cannot read file reservations. Check the AIHub state before editing.") from error

    def _save(self, data: dict) -> None:
        # The hub has one event loop. No await between loading and replacing this private index.
        self.file.parent.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.NamedTemporaryFile("w", dir=self.file.parent, encoding="utf-8", delete=False)
        try:
            with tmp:
                json.dump(data, tmp, ensure_ascii=False)
            os.replace(tmp.name, self.file)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def reserved(self, project: str, path: str) -> bool:
        """A reviewed isolated write must also respect other tasks' active reservations."""
        return _key(path) in self._load(int(time.time())).get(project, {})

    def in_use(self, task: dict, member: str) -> bool:
        rows = self._load(int(time.time())).get(task.get("project"), {})
        return any(_local(user, task) and user["member"] == member
                   for row in rows.values() for user in [row["owner"], *row["waiting"]])

    def renew_work(self, task: dict, member: str, exchange: str) -> None:
        """Extend only live reservations made for this verified assignment."""
        now = int(time.time())
        data = self._load(now)
        changed = False
        for row in data.get(task.get("project"), {}).values():
            owner = row["owner"]
            if (exchange and row.get("exchange") == exchange and _local(owner, task)
                    and owner["member"] == member and row["expires"] - now <= LEASE_SECONDS // 3):
                row["expires"] = now + LEASE_SECONDS
                changed = True
        if changed:
            self._save(data)

    def change(self, task: dict, member: dict, action: str, paths: list[str], *, exchange: str = "") -> dict:
        if action not in ("claim", "release"):
            raise ValueError("Use claim or release.")
        project = task.get("project") or ""
        if not isinstance(project, str) or not re.fullmatch(r"[\w.-]+", project) or project in (".", ".."):
            raise ValueError("File reservations require a project.")
        base = self.projects / project
        if self.projects.is_symlink() or base.is_symlink() or not base.is_dir():
            raise ValueError("A local project folder is required.")
        files = _paths(base, paths)
        user = dict(task=task["id"], created=task.get("created", ""), member=member["id"], handle=member["handle"])
        now = int(time.time())
        expired = {}
        data = self._load(now, expired=expired if action == "release" else None)
        rows = data.setdefault(project, {})
        if action == "release":
            # Preserve paths as the files actually released. Missing rows can also
            # mean a previous release or cleanup, so never infer expiry from absence.
            released, timed_out, free, others = [], [], [], {}
            for key, path in files.items():
                row = rows.get(key)
                if not row:
                    previous = expired.get((project, key))
                    if previous and _same(previous, user):
                        timed_out.append(path)
                    else:
                        free.append(path)
                elif _same(row["owner"], user):
                    del rows[key]
                    released.append(path)
                else:
                    row["waiting"] = [w for w in row["waiting"] if not _same(w, user)]
                    others.setdefault(_label(row["owner"], task), []).append(path)
            remaining = [row["path"] for row in rows.values() if _same(row["owner"], user)]
            self._save(data)
            note = ("You still hold the other files listed in remaining." if remaining else
                    "You hold no file reservations in this task. No manual release needed.")
            return {"ok": True, "action": action, "paths": released, "expired": timed_out,
                    "already_free": free, "held_by_others": [dict(owner=o, paths=p) for o, p in others.items()],
                    "remaining": remaining, "note": f"Released {len(released)}. {note}"}

        conflicts = {}
        for key, path in files.items():
            row = rows.get(key)
            if not row or _same(row["owner"], user):
                continue
            row["waiting"] = [w for w in row["waiting"] if not _same(w, user)]
            row["waiting"].append(dict(user, since=now))
            owner = _label(row["owner"], task)
            conflicts.setdefault(owner, []).append(path)
        if conflicts:
            self._save(data)
            return {"ok": False, "action": action, "paths": [],
                    "conflicts": [dict(owner=o, paths=p) for o, p in conflicts.items()],
                    "note": "No files acquired. Wait for release, then claim again and reread before editing."}

        expires = now + LEASE_SECONDS
        for key, path in files.items():
            rows[key] = dict(path=path, owner=user, expires=expires, waiting=rows.get(key, {}).get("waiting", []))
            if exchange:
                rows[key]["exchange"] = exchange
        self._save(data)
        return {"ok": True, "action": action, "paths": list(files.values()), "expires": expires}

    def view(self, task: dict) -> dict:
        claims, conflicts = {}, {}
        try:
            rows = self._load(int(time.time())).get(task.get("project"), {})
        except (OSError, ValueError):
            # A broken private index must not prevent opening a task's chat.
            return {"claims": [], "conflicts": [], "warning": "File reservations unavailable."}
        for row in rows.values():
            owner = row["owner"]
            label = _label(owner, task)
            if _local(owner, task):
                claims.setdefault((label, row["expires"]), []).append(row["path"])
            for w in row["waiting"]:
                if _local(owner, task) or _local(w, task):
                    conflicts.setdefault((label, _label(w, task), w["since"]), []).append(row["path"])
        return {"claims": [dict(owner=o, paths=p, expires=e) for (o, e), p in claims.items()],
                "conflicts": [dict(owner=o, requester=r, paths=p, created=c)
                              for (o, r, c), p in conflicts.items()]}
