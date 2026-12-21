"""Task overview instructions and a credential-free fallback for older local CLI processes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import sys
import tempfile

from . import tasks


def fallback_command(task: dict, info: dict) -> str:
    tid = task["id"]
    if (info.get("local_task_status") is True and task.get("project")
            and re.fullmatch(r"T-\d+", tid) and not any(c in sys.executable for c in "\r\n")):
        return shlex.join([sys.executable, "-I", "-m", "aihub.task_status", tid])
    return ""


def note(task: dict, info: dict, *, author: str = "", agent: str = "") -> str:
    """One line so transcript viewers can omit the entire machine instruction."""
    tid = task["id"]
    prefix = author + " " if re.fullmatch(r"@[\w-]+", author) else ""
    arguments = json.dumps({"id": tid, "summary": prefix + "…"}, separators=(",", ":"), ensure_ascii=False)
    claude = agent == "claude"
    tool = "mcp__aihub__update_task" if claude else "native aihub MCP tool update_task"
    text = "[AIHub task status] "
    if claude:
        text += "Check this turn's receipt. If saved, do not retry. "
    text += f"Before replying, find and call {tool} {arguments} (2-4 sentences on progress/next/blockers). "
    if prefix:
        text += "Keep prefix and team progress. "
    text += ("Verify summary_saved=true and summary match. "
             "No HTTP, tokens, permission changes or bypassing denials. ")
    if claude:
        text += ("If you only have Agent, ask an already planned worker to save and return the receipt. "
                 "Never add workers or delegate around a denial. ")
    if command := fallback_command(task, info):
        text += (f"Only if the tool is missing or disconnected, run {command} in project root "
                 "(summary only on stdin). Verify Saved. ")
    return text + "If unsaved, report summary and actual error."


def save_local(project: Path, tid: str, summary: str) -> None:
    """Edit only the project's Status and stamps. Do not re-render hand-edited Markdown."""
    if not re.fullmatch(r"T-\d+", tid):
        raise ValueError("Invalid task ID.")
    summary = summary.strip()
    if len(summary) > 2000:
        raise ValueError("Limit the summary to 2000 characters.")
    summary = " ".join(summary.split())
    if not summary or summary.startswith("#") or not summary.isprintable():
        raise ValueError("Use a plain-text summary.")
    path = project / "tasks" / (tid + ".md")
    if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Choose the original project folder.")
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    task = tasks.parse(text)
    if task["id"] != tid or task.get("project") != project.name:
        raise ValueError("The task does not match this project.")
    header, sep, body = text.partition("\n---\n")
    if not sep or not header.startswith("---\n"):
        raise ValueError("Check the task header.")
    now = tasks.now()
    stamps = {"summary_by": "local agent", "summary_at": now, "updated": now}
    for field, value in stamps.items():
        header = re.sub(rf"(?m)^{field}:[^\n]*\n?", "", header).rstrip("\n")
        header += f"\n{field}: {value}"
    sections = list(re.finditer(r"(?im)^##[ \t]+(?:status|summary|current status)[ \t]*$", body))
    if len(sections) > 1:
        raise ValueError("Multiple Status sections in task file.")
    if sections:
        start = sections[0].start()
        following = re.search(r"(?m)^##[ \t]", body[sections[0].end():])
        end = sections[0].end() + following.start() if following else len(body)
    else:
        first = re.search(r"(?m)^##[ \t]", body)
        start = end = first.start() if first else len(body)
    before = body[:start]
    if before and not before.endswith("\n"):
        before += "\n"
    updated = header + sep + before + "## Status\n" + summary + "\n\n" + body[end:]
    if tasks.parse(updated) != {**task, **stamps, "summary": summary}:
        raise ValueError("The task cannot be updated without other changes.")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        stream.write(updated.encode("utf-8"))
    try:
        if path.read_bytes() != raw:
            raise ValueError("The task changed during the update.")
        os.replace(tmp, path)
        if tasks.parse(path.read_text(encoding="utf-8"))["summary"] != summary:
            raise ValueError("Could not confirm the saved summary.")
    finally:
        tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        if len(sys.argv) != 2:
            raise ValueError("Provide the current task ID.")
        project = Path.cwd()
        root = Path.home() / "Library/Application Support/AIHub/data/workspace/projects"
        if project.parent != root.resolve():
            raise ValueError("Run from the current AIHub project folder.")
        content = sys.stdin.read(2002)
        if len(content) > 2001:
            raise ValueError("Limit the summary to 2000 characters.")
        save_local(project, sys.argv[1], content)
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
    print("Saved", sys.argv[1], "Status")
