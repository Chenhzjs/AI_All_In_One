"""Tasks and projects stored as plain files in the shared workspace.

A task is `tasks/T-0001.md`: a small front-matter header plus Markdown, so
people (via Mountain Duck) and agents (via their file tools) can read and edit
it directly. AIHub only parses and rewrites the same format.

    ---
    id: T-0001
    title: Build shared workspace sync
    status: in_progress          # todo | in_progress | review | done
    project: aihub
    priority: high               # low | medium | high
    due: 2026-01-31
    tags: [Storage, Integration]
    assignee: Claude Code
    assignee_node: mac
    assignee_session: tmux:%3
    created: 2026-12-05T14:00
    updated: 2026-12-05T14:30
    ---
    Free-form description.

    ## Checklist
    - [x] Mount the workspace
    - [ ] Write the sync client

    ## Activity
    - 2026-12-05 14:30 · comment · Looks good, ship it
    - 2026-12-05 14:31 · event · Assigned to Claude Code on mac
"""
from __future__ import annotations

import json
import os
import re
import secrets
import time
from pathlib import Path

STATUSES = ["todo", "in_progress", "review", "done"]
PRIORITIES = ["low", "medium", "high"]
FIELDS = ["id", "title", "status", "project", "priority", "due", "tags", "assignee", "assignee_node",
          "assignee_session", "assignee_conversation", "assignee_title", "result", "result_note", "review_feedback",
          "human_action", "task_chats", "task_chat_labels", "task_chat_roles", "context_sharing", "verified", "acceptance_source", "setup_key",
          "summary_by", "summary_at", "created", "updated"]
_JSON_FIELDS = {"assignee_title": str, "result_note": str, "review_feedback": str, "human_action": dict,
                "task_chats": list, "task_chat_labels": dict, "task_chat_roles": dict}
_UNCHANGED = object()
RESULTS = ["", "done", "blocked", "failed"]
ACCEPTANCE_SOURCES = ("", "self", "independent")
# Acceptance item states: "pass" [x], "fail" [!], "" [ ] (unconfirmed).
_MARK = {"x": "pass", "X": "pass", "!": "fail", " ": ""}
_UNMARK = {"pass": "x", "fail": "!", "": " "}
_CHECK = re.compile(r"^\s*[-*]\s+\[([ xX!])\]\s+(.*)$")
_ACT = re.compile(r"^\s*[-*]\s+(\d{4}-\d\d-\d\d[ T]\d\d:\d\d)\s+·\s+(\w+)\s+·\s+(.*)$")


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


def _parse_value(v: str):
    v = v.strip()
    if v.startswith("[") and v.endswith("]"):
        return [x.strip().strip("'\"") for x in v[1:-1].split(",") if x.strip()]
    return v.strip("'\"")


def parse(text: str) -> dict:
    meta, body = {}, text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            head, body = text[3:end], text[end + 4:].lstrip("\n")
            key = None
            for line in head.splitlines():
                field, _, raw = line.partition(":")
                if field in _JSON_FIELDS and raw.strip():
                    try:
                        value = json.loads(raw)
                    except ValueError:
                        pass
                    else:
                        if isinstance(value, _JSON_FIELDS[field]):
                            meta[field] = value
                            key = None
                            continue
                line = line.split(" #", 1)[0].rstrip()
                if not line.strip():
                    continue
                m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
                if m:
                    key = m.group(1)
                    meta[key] = _parse_value(m.group(2)) if m.group(2) else []
                elif key and re.match(r"^\s*-\s+", line):  # YAML block list
                    meta.setdefault(key, [])
                    if isinstance(meta[key], list):
                        meta[key].append(line.split("-", 1)[1].strip().strip("'\""))
    desc, checklist, activity, acceptance, summary, section = [], [], [], [], [], "desc"
    for line in body.splitlines():
        h = re.match(r"^##\s+(.*)$", line)
        if h:
            name = h.group(1).strip().lower()
            section = ("check" if name.startswith("checklist") else "accept" if name.startswith(("acceptance", "done when"))
                       else "activity" if name.startswith(("activity", "comments"))
                       else "summary" if name in ("status", "summary", "current status") else "other")
            if section == "other":
                desc.append(line)
            continue
        if section == "accept":
            m = _CHECK.match(line)
            if m:
                acceptance.append({"state": _MARK[m.group(1)], "text": m.group(2).strip()})
            elif acceptance and line.startswith("  Evidence: "):
                evidence = line.removeprefix("  Evidence: ").strip()
                if evidence:
                    acceptance[-1]["evidence"] = evidence
        elif section == "summary":
            summary.append(line)
        elif section == "check":
            m = _CHECK.match(line)
            if m:
                checklist.append({"done": m.group(1) != " ", "text": m.group(2).strip()})
        elif section == "activity":
            m = _ACT.match(line)
            if m:
                activity.append({"ts": m.group(1), "kind": m.group(2), "text": m.group(3).strip()})
            elif line.strip().startswith(("-", "*")):
                activity.append({"ts": "", "kind": "note", "text": line.strip()[1:].strip()})
        else:
            m = _CHECK.match(line) if section == "desc" else None
            if m and not desc:  # checklist without a heading
                checklist.append({"done": m.group(1) != " ", "text": m.group(2).strip()})
            else:
                desc.append(line)
    t = {k: meta.get(k, "") for k in FIELDS}
    t["tags"] = t["tags"] if isinstance(t["tags"], list) else [x.strip() for x in str(t["tags"]).split(",") if x.strip()]
    t["status"] = t["status"] if t["status"] in STATUSES else "todo"
    t["priority"] = t["priority"] if t["priority"] in PRIORITIES else "medium"
    t["description"] = "\n".join(desc).strip()
    t["summary"] = "\n".join(summary).strip()
    t["acceptance"] = acceptance
    t["acceptance_source"] = t["acceptance_source"] if t["acceptance_source"] in ACCEPTANCE_SOURCES else ""
    t["result"] = t["result"] if t["result"] in RESULTS else ""
    if not isinstance(t["human_action"], dict):
        t["human_action"] = {}
    if not isinstance(t["task_chats"], list):
        t["task_chats"] = []
    for field in ("task_chat_labels", "task_chat_roles"):
        if not isinstance(t[field], dict):
            t[field] = {}
    t["checklist"], t["activity"] = checklist, activity
    return t


def render(t: dict) -> str:
    def val(k):
        v = t.get(k, "")
        if k in _JSON_FIELDS:
            return json.dumps(v, ensure_ascii=False)
        if isinstance(v, list):
            return "[" + ", ".join(v) + "]"
        return str(v).replace("\n", " ")
    head = "\n".join(f"{k}: {val(k)}" for k in FIELDS if t.get(k) or k in ("id", "title", "status"))
    out = f"---\n{head}\n---\n{t.get('description', '').strip()}\n"
    if t.get("summary", "").strip():  # where the task stands now, kept current by its agents (update_task summary)
        out += f"\n## Status\n{t['summary'].strip()}\n"
    if t.get("acceptance"):
        out += "\n## Acceptance\n"
        for criterion in t["acceptance"]:
            mark = _UNMARK.get(criterion.get("state", ""), " ")
            out += f"- [{mark}] {criterion['text']}\n"
            if evidence := criterion.get("evidence"):
                out += f"  Evidence: {' '.join(evidence.splitlines())}\n"
    out += "\n## Checklist\n" + "".join(f"- [{'x' if c['done'] else ' '}] {c['text']}\n" for c in t.get("checklist", []))
    out += "\n## Activity\n" + "".join(f"- {a['ts']} · {a['kind']} · {a['text']}\n" if a.get("ts") else f"- {a['text']}\n"
                                          for a in t.get("activity", []))
    return out


class Store:
    """Tasks live next to their project: projects/<slug>/tasks/<ID>.md.
    Tasks without a project live in the workspace-level tasks/ folder ("General").
    The folder is the source of truth for the project; changing a task's project moves its file."""

    def __init__(self, root: Path):
        self.root = root
        self.on_change = None  # the hub's Hub.changed: open pages redraw when a task is saved (also by runs/MCP)
        self.dir = root / "tasks"
        self.dir.mkdir(parents=True, exist_ok=True)

    def files(self) -> list[Path]:
        return sorted(self.dir.glob("*.md")) + sorted((self.root / "projects").glob("*/tasks/*.md"))

    def project_of(self, p: Path) -> str:
        return p.parent.parent.name if p.parent.parent.parent == self.root / "projects" else ""

    def dir_for(self, project: str) -> Path:
        if not project:
            return self.dir
        if not re.fullmatch(r"[\w.-]+", project) or not (self.root / "projects" / project).is_dir():
            raise ValueError(f"no such project: {project}")
        return self.root / "projects" / project / "tasks"

    def locate(self, tid: str) -> Path:
        if not re.fullmatch(r"[A-Za-z]+-\d+", tid):
            raise ValueError("bad task id")
        for p in [self.dir / f"{tid}.md", *(self.root / "projects").glob(f"*/tasks/{tid}.md")]:
            if p.is_file():
                return p
        raise FileNotFoundError(tid)

    def _load(self, p: Path) -> dict:
        t = parse(p.read_text(encoding="utf-8"))
        t["id"] = t["id"] or p.stem
        t["project"] = self.project_of(p)          # folder wins over the header
        t["rel"] = p.relative_to(self.root).as_posix()
        t["mtime"] = p.stat().st_mtime
        return t

    def all(self) -> list[dict]:
        out = []
        for p in self.files():
            try:
                out.append(self._load(p))
            except (OSError, UnicodeDecodeError):
                continue
        return out

    def get(self, tid: str) -> dict:
        return self._load(self.locate(tid))

    def save(self, t: dict, old: Path | None = None) -> dict:
        t["updated"] = now()
        d = self.dir_for(t.get("project", ""))
        d.mkdir(parents=True, exist_ok=True)
        dest = d / f"{t['id']}.md"
        # Write a sibling file and rename it, so an agent or Mountain Duck never sees a half-written task.
        tmp = d / f".{t['id']}.md.tmp"
        tmp.write_text(render(t), encoding="utf-8")
        os.replace(tmp, dest)
        if old and old != dest and old.exists():
            old.unlink()
        if self.on_change:
            self.on_change()
        return self._load(dest)

    def next_id(self) -> str:
        nums = [int(m.group(1)) for p in self.files() if (m := re.match(r"T-(\d+)$", p.stem))]
        return f"T-{(max(nums) + 1) if nums else 1:04d}"

    def create(self, data: dict, *, setup_key: str = "") -> dict:
        t = {k: "" for k in FIELDS}
        t.update({"id": self.next_id(), "status": "todo", "priority": "medium", "tags": [], "created": now(),
                  "description": "", "checklist": [], "activity": [{"ts": now(), "kind": "event", "text": "Created"}]})
        t.update(clean(data))
        t["setup_key"] = setup_key
        return self.save(t)

    def update(self, tid: str, data: dict, *, human_action=_UNCHANGED, task_chats=_UNCHANGED, task_chat_labels=_UNCHANGED,
               task_chat_roles=_UNCHANGED, clear_conversation: bool = False) -> dict:
        old = self.locate(tid)
        t = self._load(old)
        before, before_proj = t.get("status"), t.get("project", "")
        before_session = (t["assignee_node"], t["assignee_session"])
        t.update(clean(data))
        if clear_conversation or (t["assignee_node"], t["assignee_session"]) != before_session:
            t.update({"assignee_conversation": "", "assignee_title": ""})
        if human_action is not _UNCHANGED:
            t["human_action"] = human_action or {}
        if task_chats is not _UNCHANGED:
            t["task_chats"] = task_chats or []
        if task_chat_labels is not _UNCHANGED:
            t["task_chat_labels"] = task_chat_labels or {}
        if task_chat_roles is not _UNCHANGED:
            t["task_chat_roles"] = task_chat_roles or {}
        if data.get("comment"):
            t["activity"].append({"ts": now(), "kind": "comment", "text": str(data["comment"]).replace("\n", " ")})
        if "status" in data and data["status"] != before:
            t["activity"].append({"ts": now(), "kind": "event", "text": f"Status: {label(before)} → {label(t['status'])}"})
        if t.get("project", "") != before_proj:
            # An address issued before the move must not open the new project's memories.
            for member in t.get("task_chats", []):
                if isinstance(member, dict) and member.get("node") == "mac" and not member.get("isolation_id"):
                    member["relay_link"] = secrets.token_hex(6)
            t["activity"].append({"ts": now(), "kind": "event",
                                  "text": f"Moved: {before_proj or 'General'} → {t.get('project') or 'General'}"})
        return self.save(t, old)

    def log(self, tid: str, text: str, kind: str = "event") -> dict:
        old = self.locate(tid)
        t = self._load(old)
        t["activity"].append({"ts": now(), "kind": kind, "text": text})
        return self.save(t, old)

    def delete(self, tid: str) -> None:
        self.locate(tid).unlink()

    def migrate_flat(self) -> int:
        """Move tasks/<ID>.md files whose header names an existing project into that project's folder."""
        n = 0
        for p in sorted(self.dir.glob("*.md")):
            try:
                proj = parse(p.read_text(encoding="utf-8")).get("project", "")
            except (OSError, UnicodeDecodeError):
                continue
            if proj and (self.root / "projects" / proj).is_dir():
                d = self.root / "projects" / proj / "tasks"
                d.mkdir(parents=True, exist_ok=True)
                p.rename(d / p.name)
                n += 1
        return n


def label(status: str) -> str:
    return {"todo": "Todo", "in_progress": "In Progress", "review": "Review", "done": "Done"}.get(status, status)


def clean(data: dict) -> dict:
    out = {}
    for k in ("title", "status", "project", "priority", "due", "assignee", "assignee_node", "assignee_session", "description",
              "result", "result_note", "review_feedback", "verified", "acceptance_source"):
        if k in data and data[k] is not None:
            out[k] = str(data[k]).strip() if k != "description" else str(data[k])
    if isinstance(data.get("summary"), str):  # the Status section; stamped so readers can tell how fresh it is
        out["summary"] = re.sub(r"(?m)^#+\s*", "", data["summary"]).strip()[:2000]  # no headings: it is one section
        out["summary_at"] = now()
        out["summary_by"] = str(data.get("summary_by") or "").strip()[:80]
    if out.get("status") and out["status"] not in STATUSES:
        raise ValueError("bad status")
    if out.get("priority") and out["priority"] not in PRIORITIES:
        raise ValueError("bad priority")
    if "tags" in data:
        out["tags"] = [str(x).strip() for x in data["tags"] if str(x).strip()]
    if out.get("result") not in (None, *RESULTS):
        raise ValueError("bad result")
    if "context_sharing" in data:  # "off" stops the task's agents from reading each other; default (empty) is on
        if data["context_sharing"] not in ("on", "off", ""):
            raise ValueError("context_sharing must be on or off")
        out["context_sharing"] = "" if data["context_sharing"] == "on" else data["context_sharing"]
    if out.get("acceptance_source") not in (None, *ACCEPTANCE_SOURCES):
        raise ValueError("bad acceptance source")
    if "acceptance" in data:
        out["acceptance"] = []
        for item in data["acceptance"]:
            if not (text := str(item.get("text", "")).strip()):
                continue
            state = item.get("state")
            criterion = {"state": state if state in ("pass", "fail") else "", "text": text}
            evidence = item.get("evidence")
            if isinstance(evidence, str) and (evidence := " ".join(evidence.splitlines()).strip()):
                criterion["evidence"] = evidence
            out["acceptance"].append(criterion)
    if "checklist" in data:
        out["checklist"] = [{"done": bool(c.get("done")), "text": str(c.get("text", "")).strip()}
                            for c in data["checklist"] if str(c.get("text", "")).strip()]
    return out


# ---- projects: folders under projects/ ----------------------------------------------------------

def projects(root: Path, tasks: list[dict]) -> list[dict]:
    pdir = root / "projects"
    out = []
    for d in sorted(p for p in pdir.iterdir() if p.is_dir() and not p.name.startswith(".")) if pdir.is_dir() else []:
        desc, title = "", d.name
        for f in ("AGENTS.md", "README.md"):
            if (d / f).is_file():
                txt = (d / f).read_text(encoding="utf-8", errors="replace")
                h = re.search(r"^#\s+(.+)$", txt, re.M)
                title = h.group(1).strip() if h else title
                paras = [p.strip() for p in re.split(r"\n\s*\n", re.sub(r"^#.*$", "", txt, flags=re.M)) if p.strip()]
                desc = paras[0][:300] if paras else ""
                break
        mine = [t for t in tasks if t.get("project") == d.name]
        out.append({"slug": d.name, "title": title, "description": desc, "rel": f"projects/{d.name}",
                    "tasks": len(mine), "open": sum(t["status"] != "done" for t in mine),
                    "by_status": {s: sum(t["status"] == s for t in mine) for s in STATUSES},
                    "mtime": max([d.stat().st_mtime] + [t.get("mtime", 0) for t in mine])})
    return out


def create_project(root: Path, name: str, description: str = "") -> dict:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not slug:
        raise ValueError("project name required")
    d = root / "projects" / slug
    d.mkdir(parents=True, exist_ok=False)
    (d / "AGENTS.md").write_text(
        f"# {name}\n\n{description or 'Describe the project here.'}\n\n"
        "Tasks for this project are Markdown files in `tasks/` inside this folder (one file per task:\n"
        "front matter, description, `## Checklist`, `## Activity`). Tick checklist items and add Activity lines as you work.\n"
        "Work inside this folder; don't search or read other projects unless the task asks for it.\n"
        "Shared conventions: see the workspace root `AGENTS.md`.\n", encoding="utf-8")
    (d / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
    return {"slug": slug, "rel": f"projects/{slug}"}
