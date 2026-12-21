"""Display-only work notes for verified Gemini CLI turns. Never create synthetic messages."""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import hashlib
import re
import shlex

ACTIVE = ("STREAMING", "IN_PROGRESS", "RUNNING", "GENERATING", "ACTIVE")
_LABELS = {
    "read_file": "Read file", "view_file": "Read file", "list_dir": "List files",
    "search_in_files": "Search", "grep_search": "Search", "run_command": "Run command",
    "command_status": "Check command", "call_mcp_tool": "MCP tool", "update_steps": "Update plan",
    "edit_file": "Edit file", "write_file": "Write file", "schedule": "Schedule",
    "search_web": "Web search", "read_url_content": "Read page", "manage_task": "Manage task",
}
# Only public plan titles and simple filenames are eligible for display. Drop a
# suspect field as a whole, rather than attempting to edit credentials out of it.
_PRIVATE = re.compile(
    r"(?i)://|(?:[A-Z]:\\|[/\\])(?:users|home|private|root|var|etc|tmp)[/\\]|"
    r"bearer\s|authorization\s*[:=]|cookie\s*[:=]|token|password|passwd|(?:api|access)[ _-]?key|secret|credential|private[ _-]?key|"
    r"\.env\b|\.netrc|\.npmrc|id_(?:rsa|ed25519)|\.(?:pem|p12|key)\b|"
    r"task:T-\d+:|[a-z0-9_-]{32,}|(?:sk-|ghp_|AIza|AKIA|xox[baprs]-)\S+|"
    r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]"
)
_PROGRAMS = set("bash sh zsh python python3 pytest pip uv ruff lint-imports npm pnpm yarn node npx "
                "tsc vitest eslint git make cargo go docker curl rg grep ls cat find cd pwd".split())
_VERBS = set("test tests check build run lint status restart start stop logs diff log show "
             "version install format fmt vet typecheck unittest pytest".split())


def _basename(value):
    if not isinstance(value, str) or len(value) > 4096 or "://" in value:
        return ""
    name = value.replace("\\", "/").rsplit("/", 1)[-1]
    if not re.fullmatch(r"[\w][\w .()+-]{0,95}", name) or _PRIVATE.search(name):
        return ""
    return name


def _command(value):
    """Describe common invocation shapes without exposing arbitrary arguments or shell text."""
    if not isinstance(value, str) or len(value) > 4096 or any(c in value for c in "\r\n\0"):
        return ""
    parts = []
    try:
        lexer = shlex.shlex(value, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        start = True
        words = []
        for word in lexer:
            if word in ("&&", "||", "|", ";"):
                start = True
                continue
            if start:
                if len(parts) == 3:
                    break
                words = []
                parts.append(words)
                start = False
            if len(words) < 3:
                words.append(word)
    except ValueError:
        return ""
    labels = []
    for words in parts:
        exe = _basename(words[0])
        if exe not in _PROGRAMS:
            continue
        label = exe
        if len(words) > 1:
            arg = words[1]
            if exe in ("bash", "sh", "zsh", "python", "python3", "node", "pytest"):
                if re.search(r"\.(?:py|sh|m?js)$", arg) and (file := _basename(arg)):
                    label += " " + file
                    if len(words) > 2 and words[2] in _VERBS:
                        label += " " + words[2]
                elif arg == "-m" and len(words) > 2 and words[2] in _VERBS:
                    label += " -m " + words[2]
            elif exe in ("git", "npm", "pnpm", "yarn", "make", "go", "cargo", "uv", "docker", "ruff"):
                if arg in _VERBS:
                    label += " " + arg
                    if arg == "run" and len(words) > 2 and words[2] in _VERBS:
                        label += " " + words[2]
        labels.append(label)
    return " → ".join(labels)[:180]


def _steps(items):
    if not isinstance(items, list) or len(items) > 64:
        return None
    steps = []
    for step in items:
        if not isinstance(step, dict):
            return None
        title, status = step.get("title"), step.get("status")
        if status not in ("done", "pending", "in_progress", "failed") or not isinstance(title, str):
            return None
        if not title.strip() or len(title) > 512 or _PRIVATE.search(title):
            title = f"Step {len(steps) + 1}"
        steps.append({"title": title.strip()[:180], "status": status})
    return steps


def _call(item):
    if not isinstance(item, dict) or not isinstance(name := item.get("name"), str):
        return None
    args = item.get("args")
    args = args if isinstance(args, dict) else {}
    detail, steps = "", None
    if name in ("read_file", "view_file", "edit_file", "write_file"):
        detail = _basename(args.get("Path") or args.get("path") or args.get("AbsolutePath"))
    elif name == "run_command":
        detail = _command(args.get("CommandLine"))
    elif name == "update_steps":
        steps = _steps(args.get("steps"))
    elif name == "call_mcp_tool" and args.get("ServerName") == "aihub":
        tool = args.get("ToolName")
        if tool in ("ask_agent", "start_agent", "task_files", "get_task", "update_task",
                    "read_member", "task_brief", "check_delivery", "list_sessions", "handoff"):
            detail = "aihub · " + tool
    return _LABELS.get(name, "Tool"), detail, steps


def _time(value):
    if isinstance(value, str) and len(value) <= 40:
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo:
                return stamp.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    return None


class WorkLog:
    """Read just the visible facts, keyed by native index so rewritten steps replace old ones."""

    def __init__(self):
        self.batches = {}
        self.results = {}
        self.times = {}

    def add(self, index, record):
        kind, source, status = record.get("type"), record.get("source"), record.get("status")
        self.batches.pop(index, None)
        self.results.pop(index, None)
        if kind == "USER_INPUT":
            # Even an unparseable user request separates two unrelated turns.
            self.batches[index] = None
        elif kind == "PLANNER_RESPONSE" and source == "MODEL":
            calls = record.get("tool_calls")
            if status == "DONE" or status in ACTIVE:
                self.batches[index] = [_call(c) for c in calls] if isinstance(calls, list) else []
        elif kind == "GENERIC" and source == "MODEL":
            code = record.get("exit_code")
            if type(code) is not int or not -65535 <= code <= 65535:
                code = None
            if status in ("ERROR", "FAILED") or status == "DONE" and code:
                state = "failed"
            elif status == "DONE":
                state = "done"
            else:
                state = "running" if status in ACTIVE else "unknown"
            self.results[index] = (state, code)
        else:
            return
        self.times[index] = _time(record.get("created_at"))

    def build(self, thread, messages):
        # 'at' is the ordinary chat message index. It must never advance the
        # receipt cursor or turn a tool result into a teammate's final reply.
        users = {i: pos for pos, i in enumerate(sorted(messages)) if messages[i]["role"] == "user"}
        turns, current = {}, None
        for index, batch in sorted(self.batches.items()):
            if batch is None:
                current = None
                if index not in users:
                    continue
                start = self.times.get(index)
                key = f"{thread}:{index}:{start}:{messages[index]['text']}"
                current = {"id": hashlib.sha256(key.encode("utf8", "replace")).hexdigest()[:20],
                           "at": users[index], "count": 0, "failed": 0, "steps": [], "actions": deque(maxlen=80)}
                turns[users[index]] = current
                continue
            if current is None:
                continue
            # A planner batch is followed by one contiguous GENERIC entry per
            # call, in order. Never associate results across a gap or user turn.
            contiguous = True
            for offset, call in enumerate(batch, 1):
                pos = index + offset
                contiguous = contiguous and pos in self.results
                if not call:
                    continue
                label, detail, plan = call
                state, code = self.results[pos] if contiguous else ("unknown", None)
                action = {"label": label, "detail": detail, "status": state}
                if code is not None and label == "Run command":
                    action["exit_code"] = code
                when = (self.times.get(pos) if contiguous else None) or self.times[index]
                if when:
                    action["ts"] = when.isoformat()
                    if start and when >= start:
                        current["elapsed_s"] = int((when - start).total_seconds())
                if plan is not None and state != "failed":
                    current["steps"] = plan
                current["count"] += 1
                current["failed"] += int(state == "failed")
                current["actions"].append(action)
        for turn in turns.values():
            turn["actions"] = list(turn["actions"])
            # An asynchronous command can initially be recorded as RUNNING
            # without a final result. Never show it as live in an older turn.
            for action in turn["actions"]:
                if action["status"] == "running" and turn is not current:
                    action["status"] = "unknown"
        return turns, _activity(current)


def _activity(turn):
    """Short fallback for existing clients."""
    if not turn or not turn["count"]:
        return ""
    recent = []
    for item in turn["actions"]:
        label = item["label"]
        if recent and recent[-1][0] == label:
            recent[-1][1] += 1
        else:
            recent.append([label, 1])
    tail = " → ".join(label + (f" ×{n}" if n > 1 else "") for label, n in recent[-3:])
    count = turn["count"]
    return f"{count} tool call{'s' if count != 1 else ''} · {tail}"


def add_to_page(turns, page, since):
    """For a poll with no new chat messages, still refresh the existing open turn."""
    first = page["first"]
    end = first + len(page["messages"])
    if since is not None and first == int(since):
        first = max((at for at in turns if at < first), default=first)
        # A rewrite can retract the last action without changing the message
        # count. The browser replaces this whole range, even when it is empty.
        page["gemini_work_from"] = first
    page["gemini_work"] = [turn for at, turn in turns.items() if first <= at < end and turn["count"]]
