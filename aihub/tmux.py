"""TUI agents through tmux: list panes, paste input, capture output, start agents.

Uses the default tmux server so sessions you start by hand are reachable too.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
import shutil
import time
import subprocess
import sys
import uuid
from pathlib import Path

from . import agent_settings, antigravity, transcripts

AGENT_RE = re.compile(r"(?:^|[/\\\s])(claude|codex|agy|gemini|aider|opencode|cursor-agent|qwen|amp)(?:\.exe|\.js|\.cmd)?(?:\s|$)")
FMT = "#{pane_id}\t#{session_name}\t#{window_index}\t#{pane_index}\t#{pane_pid}\t#{pane_current_path}\t#{pane_current_command}\t#{session_attached}\t#{window_activity}\t#{@aihub_agent}\t#{@aihub_transcript}\t#{pane_dead}\t#{@aihub_mcp_missing}\t#{session_created}"
_LINUX_PROC = Path("/proc")
_CODEX_PLAIN_SESSION = re.compile(r"codex-\d{4}-\d{6}-[0-9a-f]{8}")

# tmux key names accepted from the web app (anything else is rejected)
ALLOWED_KEYS = {"Enter", "Escape", "Tab", "BTab", "Up", "Down", "Left", "Right", "C-c", "C-d", "C-o", "C-r", "C-t",
                "Home", "End", "Delete", "C-a", "C-e", "C-k", "C-u", "C-w", "C-l",
                "Space", "BSpace", "PageUp", "PageDown", "y", "n", "1", "2", "3", "4", "5"}


def available() -> bool:
    return shutil.which("tmux") is not None


async def run(*args: str, stdin: bytes | None = None) -> str:
    proc = await asyncio.create_subprocess_exec(
        "tmux", *args, stdin=asyncio.subprocess.PIPE if stdin is not None else None,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate(stdin)
    if proc.returncode != 0:
        raise RuntimeError(f"tmux {args[0]}: {err.decode(errors='replace').strip()}")
    return out.decode(errors="replace")


async def _process_table() -> dict[int, tuple[int, str]]:
    proc = await asyncio.create_subprocess_exec("ps", "-A", "-o", "pid=,ppid=,args=",
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate()
    table = {}
    for line in out.decode(errors="replace").splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            table[int(parts[0])] = (int(parts[1]), parts[2] if len(parts) > 2 else "")
    return table


def _pane_processes(pane_pid: int, table: dict[int, tuple[int, str]]):
    children: dict[int, list[int]] = {}
    for pid, (ppid, _) in table.items():
        children.setdefault(ppid, []).append(pid)
    stack = [pane_pid]
    while stack:
        pid = stack.pop()
        yield pid
        stack.extend(children.get(pid, []))


def _detect_agent(pane_pid: int, table: dict[int, tuple[int, str]]) -> str | None:
    for pid in _pane_processes(pane_pid, table):
        m = AGENT_RE.search(" " + table.get(pid, (0, ""))[1])
        if m:
            return m.group(1)
    return None


def _codex_open_rollouts(process: Path) -> set[Path]:
    paths = set()
    root = (transcripts.codex_home() / "sessions").resolve()
    for fd in (process / "fd").iterdir():
        try:
            path = fd.readlink()
            if not path.name.startswith("rollout-") or path.suffix != ".jsonl" or not path.is_relative_to(root):
                continue
            info = (process / "fdinfo" / fd.name).read_text(encoding="ascii")
            flags = int(next(line.split()[1] for line in info.splitlines() if line.startswith("flags:")), 8)
            if (flags & (os.O_WRONLY | os.O_RDWR)) not in (os.O_WRONLY, os.O_RDWR):
                continue
            if os.path.samestat(fd.stat(), path.stat()):
                paths.add(path)
        except (OSError, ValueError, StopIteration):
            continue
    return paths


def _claude_session_path(process: Path, pane: str) -> Path | None:
    registry = transcripts.claude_home() / "sessions" / f"{process.name}.json"
    if registry.is_symlink():
        return None
    with registry.open("rb") as record:
        entry = json.loads(record.read(16384))
    if not isinstance(entry, dict):
        return None
    started = (process / "stat").read_text(encoding="utf-8").rsplit(") ", 1)[1].split()[19]
    tmux_ref, domain = entry.get("tmux"), entry.get("pidDomain")
    pid_ns = (process / "ns" / "pid").readlink()
    if (entry.get("pid") != int(process.name) or str(entry.get("procStart")) != started
            or entry.get("kind") != "interactive" or entry.get("entrypoint") != "cli"
            or not isinstance(tmux_ref, str) or not tmux_ref.endswith(f".{pane}")
            or not isinstance(domain, str) or not domain.startswith("linux:") or not domain.endswith(f":{pid_ns}")):
        return None
    meta = transcripts.resolve_conversation(f"claude:{entry.get('sessionId')}")
    return Path(meta["path"])


def _live_transcript(pane: str, pane_pid: int, agent: str, table: dict[int, tuple[int, str]]) -> str | None:
    """Use only native evidence owned by the live terminal agent."""
    paths = set()
    for pid in _pane_processes(pane_pid, table):
        process = _LINUX_PROC / str(pid)
        try:
            if (process / "exe").readlink().name != agent:
                continue
            if agent == "codex":
                paths.update(_codex_open_rollouts(process))
            elif (path := _claude_session_path(process, pane)) is not None:
                paths.add(path)
        except (OSError, ValueError, IndexError):
            continue
    if len(paths) == 1:
        try:
            return transcripts.conversation_from_path(str(next(iter(paths))))["path"]
        except (OSError, ValueError):
            pass
    return None


def _open_chats(pids: set[int]) -> dict[int, set[tuple[str, str]]]:
    """Inspect only CLI processes in our tmux server. Never guess by recency or folder."""
    if not pids:
        return {}
    lsof = "/usr/sbin/lsof" if sys.platform == "darwin" else shutil.which("lsof")
    if not lsof:
        return {}
    try:
        output = subprocess.run([lsof, "-nP", "-a", "-p", ",".join(map(str, sorted(pids))), "-Fpcfan"],
                                capture_output=True, text=True, errors="replace", timeout=3).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    found = {}
    pid, program, access = None, "", ""
    presence = antigravity.home() / "presence"
    for line in output.splitlines():
        code, val = line[:1], line[1:]
        if code == "p":
            pid, program, access = int(val) if val.isdigit() else None, "", ""
        elif code == "c":
            program = val
        elif code == "f":
            access = ""
        elif code == "a":
            access = val
        elif code == "n" and pid in pids:
            path = Path(val)
            if program == "agy" and path.parent == presence and path.suffix == ".lock":
                found.setdefault(pid, set()).add(("agy", path.stem))
            elif program == "codex" and access in ("w", "u") and path.name.startswith("rollout-") and path.suffix == ".jsonl":
                found.setdefault(pid, set()).add(("codex", val))
    return found


def _server_writer(client: int, servers: set[int], rollout: str, lock: str) -> int | None:
    """macOS Codex TUI can be a Unix socket client of a separate, shared app-server."""
    if not servers or client in servers:
        return None
    try:
        result = subprocess.run(["/usr/sbin/lsof", "-nP", "-a", "-p",
                                 ",".join(map(str, sorted(servers | {client}))), "-Fpcftadn"],
                                capture_output=True, text=True, errors="replace", timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return None
    # A server can own many rollouts. Its other files never identify this pane.
    peers, endpoints, written = set(), {}, {}
    pid, program = None, ""
    access = kind = device = ""
    for line in result.stdout.splitlines():
        code, val = line[:1], line[1:]
        if code == "p":
            pid, program = int(val) if val.isdigit() else None, ""
        elif code == "c":
            program = val
        elif code == "f":
            access = kind = device = ""
        elif code == "a":
            access = val
        elif code == "t":
            kind = val
        elif code == "d":
            device = val
        elif code == "n" and program == "codex":
            if pid == client and kind == "unix" and re.fullmatch(r"->0x[\da-fA-F]+", val):
                peers.add(val[2:])
            elif pid in servers and kind == "unix" and device:
                endpoints.setdefault(pid, set()).add(device)
            elif pid in servers and kind == "REG" and access in ("w", "u") and val in (rollout, lock):
                written.setdefault(pid, set()).add(val)
    writers = [pid for pid in servers if written.get(pid) == {rollout, lock} and peers & endpoints.get(pid, set())]
    return writers[0] if len(writers) == 1 else None


async def codex_server_owner(pane: dict, meta: dict) -> tuple[int, int] | None:
    """Prove the process, its peer, and the exact native thread. Never infer from cwd or recency."""
    if (sys.platform != "darwin" or meta.get("agent") != "codex" or not meta.get("conversation")
            or not pane.get("cwd") or not meta.get("cwd") or pane.get("transcript") != meta.get("path")
            or not os.path.samefile(pane["cwd"], meta["cwd"])):
        return None
    plain_pin = pane.get("plain_codex_pin")
    fmt = "#{pane_pid}\t#{session_name}"
    if plain_pin:
        fmt += "\t#{session_created}\t#{@aihub_agent}\t#{@aihub_transcript}"
    props = await run("display-message", "-p", "-t", pane["pane"], fmt)
    pid, _, session = props.rstrip("\n").partition("\t")
    if plain_pin:
        session, _, pin = session.partition("\t")
    if not pid.isdigit() or session != pane["name"].partition(":")[0]:
        return None
    client = int(pid)
    table = await _process_table()
    cmd = table.get(client, (0, ""))[1]
    marker = pane.get("launch_marker")
    if plain_pin:
        # Ordinary start_agent launches predate task markers. Only confirm an existing
        # pin, never discover a log from the launch time, folder or a prompt fragment.
        original_pid, created = plain_pin
        command = re.fullmatch(r"(?:\S*/)?codex\s+(.+)", cmd.replace(r"\012", "\n"), re.S)
        if (pid != original_pid or pin != f"{created}\tcodex\t{meta['path']}"
                or not _CODEX_PLAIN_SESSION.fullmatch(session) or not command
                or any(p != client and other == cmd for p, (_, other) in table.items())
                or not await asyncio.to_thread(transcripts.codex_pinned_launch, meta, created, command[1].strip())):
            return None
    elif not ((pane.get("resume_thread") == meta["conversation"] == _codex_resume_thread(cmd, session))
              or (marker and marker == _task_marker(cmd, session, meta["path"])
                  and meta.get("prompt", "").startswith(marker))):
        return None
    servers = {p for p, (_, command) in table.items()
               if re.match(r"^(?:\S*/)?codex\s+app-server\s", command)
               and "--managed-daemon" in command.split() and "unix://" in command}
    _, thread = transcripts.conversation_parts(meta["conversation"])
    lock = transcripts.codex_home() / "thread-writer-locks" / (thread + ".lock")
    server = await asyncio.to_thread(_server_writer, client, servers, meta["path"], str(lock))
    return (client, server) if server else None


def _owned_chat(agent: str, cwd: str, pids, files) -> dict | None:
    candidates = {value for pid in pids for name, value in files.get(pid, ()) if name == agent}
    if agent != "codex" and len(candidates) != 1:
        return None
    # Codex may also hold subagent logs. Only a unique verified main CLI conversation is usable.
    matches = []
    for value in candidates:
        try:
            meta = antigravity.lookup(value) if agent == "agy" else transcripts.conversation_from_path(value)
            if meta and meta.get("agent") == agent and os.path.samefile(meta["cwd"], cwd):
                matches.append(meta)
        except (OSError, ValueError, KeyError):
            continue
    return matches[0] if len(matches) == 1 else None


def _codex_resume_thread(command: str, session: str) -> str:
    """Only a native resume in AIHub's own named session, never a child or a prompt mentioning resume."""
    try:
        argv = shlex.split(command)
    except ValueError:
        return ""
    if (len(argv) < 3 or os.path.basename(argv[0]) != "codex" or argv[1] != "resume"
            or session != "codex-resume-" + argv[2] or not re.fullmatch(r"[0-9a-f-]{36}", argv[2])):
        return ""
    if (len(argv) - 3) % 2 or any(flag not in ("-m", "-c") for flag in argv[3::2]):
        return ""
    return "codex:" + argv[2]


def _task_marker(command: str, session: str, pinned: str = "") -> str:
    match = re.fullmatch(r"(t-\d+)-[\w-]+-([a-f0-9]{16}|[a-f0-9]{4})", session)
    if not match or not re.match(r"^(?:\S*/)?codex\s", command):
        return ""
    header = f"[AIHub task {match[1].upper()}]"
    if len(match[2]) == 4:
        # Older launches had no unique marker. Only verify an existing pin, never discover
        # a transcript by task id. Require the actual launch brief, not just the title.
        if pinned:
            try:
                brief = transcripts.conversation_from_path(pinned)["prompt"]
                if len(brief) >= 160 and brief.startswith(header) and brief in command.replace(r"\012", "\n"):
                    return header
            except (OSError, ValueError, KeyError):
                pass
        return ""
    marker = f"{header} [{session}]"
    return marker if marker in command else ""


async def _pin_codex(pane: str, pid: str, path: str) -> bool:
    """Recheck the process and never overwrite another pin after an asynchronous lookup."""
    try:
        current = await run("display-message", "-p", "-t", pane, "#{pane_pid}\t#{@aihub_transcript}")
        actual, _, pinned = current.rstrip("\n").partition("\t")
        if actual != pid or (pinned and pinned != path):
            return False
        if not pinned:
            await run("set-option", "-p", "-t", pane, "@aihub_transcript", path)
        return True
    except RuntimeError:
        return False


async def list_panes(*, verify_conversations: bool = False) -> list[dict]:
    if not available():
        return []
    try:
        out = await run("list-panes", "-a", "-F", FMT)
    except RuntimeError as error:
        detail = str(error).lower()
        no_server = "no server running" in detail or (
            "error connecting to" in detail and "no such file or directory" in detail
        )
        if verify_conversations and not no_server:
            raise
        return []
    table = await _process_table()
    panes = []
    owners = {}
    resumes = {}
    launches = {}
    for line in out.splitlines():
        f = line.split("\t")
        if len(f) < 12:
            if verify_conversations:
                raise RuntimeError("Could not verify the tmux pane list")
            continue
        pane_id, sess, win, idx, pid, cwd, cmd, attached, activity, agent, tpath, dead = f[:12]
        live_agent = _detect_agent(int(pid), table) if verify_conversations or not agent or not tpath or agent == "agy" else None
        agent = agent or live_agent
        if not tpath and dead == "0" and live_agent == agent and agent in ("codex", "claude") and _LINUX_PROC.is_dir():
            tpath = await asyncio.to_thread(_live_transcript, pane_id, int(pid), agent, table)
        if agent == "agy":
            # The native /new and /resume commands can change a live pane's UUID.
            tpath = None
        if dead == "0" and live_agent == agent and (agent == "agy" or (
                agent == "codex" and (verify_conversations or not tpath) and sys.platform == "darwin")):
            owners[pane_id] = set(_pane_processes(int(pid), table))
            if agent == "codex":
                command = table.get(int(pid), (0, ""))[1]
                if tpath:
                    resumes[pane_id] = _codex_resume_thread(command, sess)
                if f[9] == "codex" and len(f) > 13 and f[13].isdigit():
                    launches[pane_id] = (pid, int(f[13]), _task_marker(command, sess, tpath))
        panes.append({
            "id": "tmux:" + pane_id, "kind": "tmux", "pane": pane_id,
            "name": f"{sess}:{win}.{idx}", "agent": agent or cmd, "is_agent": bool(agent),
            "cwd": cwd, "attached": attached != "0",
            "activity": int(activity or 0), "transcript": tpath or None,
        })
        if f[12:13] == ["1"]:
            panes[-1]["mcp_missing"] = True
        if verify_conversations:
            panes[-1]["conversation_alive"] = bool(tpath and dead == "0" and live_agent and live_agent == agent)
            panes[-1]["conversation_state"] = "stopped"
    if owners:
        files = await asyncio.to_thread(_open_chats, set().union(*owners.values()))
        for p in panes:
            if p["pane"] not in owners:
                continue
            meta = _owned_chat(p["agent"], p["cwd"], owners[p["pane"]], files)
            writer = bool(meta)
            conflict = any(files.get(pid) for pid in owners[p["pane"]])
            if p["pane"] in launches and not p.get("transcript"):
                pid, created, marker = launches[p["pane"]]
                if marker and not conflict:
                    meta = await asyncio.to_thread(transcripts.codex_task_launch, marker, p["cwd"], created)
                if marker and meta and not meta["prompt"].startswith(marker):
                    meta = None
                if meta and not await _pin_codex(p["pane"], pid, meta["path"]):
                    meta = None
            if verify_conversations and p["agent"] == "codex" and not writer and (meta or p.get("transcript")):
                # A resumed pane may only have its initial pin. Do not use that pin for live steering.
                p["pin_only"] = True
                # macOS Codex can defer opening the rollout until the first new message.
                # Never override conflicting native logs with the original command line.
                if resumes.get(p["pane"]) and not conflict:
                    p["resume_thread"] = resumes[p["pane"]]
                if p["pane"] in launches:
                    pid, created, marker = launches[p["pane"]]
                    if marker and not conflict:
                        p["launch_marker"] = marker
                    elif p["transcript"] and _CODEX_PLAIN_SESSION.fullmatch(p["name"].partition(":")[0]):
                        if conflict:
                            p["conversation_alive"] = False
                        else:
                            p["plain_codex_pin"] = (pid, created)
            if meta:
                p["transcript"] = meta["path"]
                p["conversation"] = meta["conversation"]
                if p["agent"] == "agy":
                    p["title"] = meta.get("title") or ""
                    p["native_busy"] = bool(meta.get("not_fully_idle") or meta.get("status") == "CASCADE_RUN_STATUS_RUNNING")
                if verify_conversations:
                    p["conversation_alive"] = True
    # live status for agent panes from the bottom of their screens (cheap: ~25 lines each)
    agents = [p for p in panes if p["is_agent"] and (not verify_conversations or p["conversation_alive"])]
    screens = await asyncio.gather(*(capture(p["pane"], 0 if verify_conversations else 25) for p in agents),
                                   return_exceptions=True)
    for p, scr in zip(agents, screens):
        p["state"] = screen_state(scr) if isinstance(scr, str) else None
        if p["agent"] == "codex" and isinstance(scr, str):
            if (fast := _codex_fast(scr)) is not None:
                p["fast_active"] = fast
        if p["agent"] == "agy":
            p["state"] = _agy_state(scr if isinstance(scr, str) else "", p.get("native_busy", False))
        if verify_conversations:
            p["conversation_state"] = p["state"] if p["agent"] == "agy" else conversation_terminal_state(p["agent"], scr if isinstance(scr, str) else "")
    return panes


async def pane_info(pane: str) -> dict:
    for p in await list_panes():
        if p["pane"] == pane:
            return p
    raise KeyError(f"no such tmux pane {pane}")


def transcript_for(p: dict) -> transcripts.Transcript | None:
    agent = p.get("agent")
    if agent not in transcripts.PARSERS:
        return None
    path = p.get("transcript")
    if path and not os.path.exists(path):
        return None
    if not path and (agent == "agy" or (agent == "codex" and sys.platform == "darwin")):
        return None  # an empty pane must never inherit another session in the same directory
    if not path:
        finder = transcripts.latest_claude_transcript if agent == "claude" else transcripts.latest_codex_transcript
        path = finder(p["cwd"])
    return transcripts.read(path, agent) if path else None


async def capture(pane: str, lines: int = 200) -> str:
    out = await run("capture-pane", "-p", "-J", "-t", pane, "-S", f"-{lines}")
    return out.rstrip("\n")


# "· 1 shell ·" = Claude Code still has a background shell; its final answer comes after that finishes
BUSY_RE = re.compile(r"esc to interrupt|ctrl\+c to interrupt|esc to cancel|\bWorking\b|Thinking…|· \d+ shells? ·|shells? still running", re.I)
ATTENTION_RE = re.compile(r"Do you want to|Would you like to|Yes, I trust|\(y/n\)|\[y/N\]|Allow .* \?|❯ 1\. ", re.I)
# The MCP picker says "esc to cancel" too. This footer indicates pending input, even
# when the selector is above the last few terminal lines or the title is wrapped.
SUBMIT_FOOTER_RE = re.compile(r"^[ \t│]*enter to submit[ \t]*\|[ \t]*esc to cancel[\s│]*\Z", re.I | re.M)
CONVERSATION_PICKER_RE = re.compile(
    r"^[ \t│╭┌─]*\b(?:resume (?:a |an )?(?:previous |saved )?(?:session|conversation|thread)|"
    r"(?:select|choose|search) (?:a |for )?(?:session|conversation)s?)"
    r"(?:[ \t]+\([^)\n]+\))?[ \t│─╮┐]*$",
    re.I | re.M,
)
CONVERSATION_ATTENTION_RE = re.compile(
    r"^[ \t│]*(?:[❯›»][ \t]+\d+\.[ \t]+\S|"
    r"(?:do you want to|would you like to) (?:trust|run|allow|execute|proceed)\b|"
    r"(?:press )?enter to (?:select|confirm)\b|yes, i trust\b)",
    re.I | re.M,
)
CONVERSATION_BUSY_RE = re.compile(
    r"\b(?:esc|ctrl\+c) to interrupt\b|[·•] \d+ shells?\b|"
    r"^[ \t│]*[·•✶✻✳✽][ \t]+(?:working|thinking)(?:[ \t]*(?:…|\(|$))",
    re.I | re.M,
)
CONVERSATION_PROMPTS = {"claude": ("❯",), "codex": ("›", "»")}


def _codex_fast(screen: str) -> bool | None:
    """Only the native status row indicates the live tier. Rollouts may not record it."""
    lines = [line.strip() for line in screen.splitlines()[-10:] if line.strip()]
    if len(lines) < 3 or "? for shortcuts" not in lines[-1]:
        return None
    if not any(row.startswith(CONVERSATION_PROMPTS["codex"]) for row in lines[:-2]):
        return None
    match = re.match(r"GPT-[\w.-]+ (?:default|none|minimal|low|medium|high|xhigh|extra high|max|ultra)"
                     r"( fast)?(?: ·|$)", lines[-2], re.I)
    return bool(match[1]) if match else None


async def check_restart(pane: dict) -> None:
    """Recheck the input just before closing. Do not lose terminal drafts, queued work or approvals."""
    ref, agent = pane["pane"], pane["agent"]
    screen = await capture(ref, 0)
    footer = "\n".join(screen.splitlines()[-12:])
    props = await run("display-message", "-p", "-t", ref, "#{pane_in_mode} #{cursor_x}")
    mode, cursor = props.split()
    if (mode != "0" or conversation_terminal_state(agent, screen) != "idle" or
            re.search(r"Queued follow-up inputs|enter to (?:select|confirm)|esc to (?:dismiss|go back)", footer, re.I)):
        raise ValueError("Check the terminal and wait for an idle conversation before restarting.")
    markers = CONVERSATION_PROMPTS.get(agent, (">", "❯", "›"))
    row = next((line for line in reversed(footer.splitlines()) if line.lstrip(" \t│").startswith(markers)), "")
    field = row.lstrip(" \t│")
    content = field[1:].strip().rstrip("│").strip()
    if (not row or int(cursor) > len(row) - len(field) + 2 or (content and not re.fullmatch(
            r"Ask Codex to do anything|Type (?:a |your )?message(?: here)?[.…]*|Ask anything[.…]*", content, re.I))):
        raise ValueError("Check the terminal for an unsent draft before restarting.")
    if pane.get("pin_only"):
        # Even the original process arguments can have gone stale after an in-CLI /new or /resume.
        # Before closing such a terminal also require actual history on the current screen.
        log = transcript_for(pane)
        recent = log.page(limit=30)["messages"] if log else []
        visible = re.sub(r"\W", "", screen).casefold()
        turns = [m for m in recent if m.get("role") in ("user", "assistant")][-2:]
        for turn in reversed(turns):
            tail = re.sub(r"\W", "", turn.get("text") or "").casefold()[-320:]
            if any(tail[i:i + 24] in visible for i in range(0, len(tail) - 23, 24)):
                break
        else:
            raise ValueError("Could not confirm the resumed chat on screen. Check the terminal before restarting.")


_AGY_JOB = re.compile(r"●\s+\[\d{2}:\d{2}:\d{2}\]\s+.+\s+running", re.I)


def agy_frame(screen: str) -> tuple[list[str], list[str], str] | None:
    """Split Gemini's bottom frame into text above the input, input lines, and controls."""
    lines = screen.rstrip().splitlines()
    if len(lines) < 4 or not re.fullmatch(r"[─━]{3,}", lines[-2].strip()):
        return None
    status = lines[-1].strip()
    rule = lines[-2].strip()
    bottom = len(lines) - 2
    # A running shell adds a separate, ruled task panel *below* the composer.
    # Accept only the native timestamped rows, never arbitrary intervening text,
    # action buttons, approval menus or an older prompt from scrollback.
    if re.search(r"\bGemini(?:\s+|-)\d", status, re.I) and _AGY_JOB.fullmatch(lines[bottom - 1].strip()):
        bottom -= 1
        while bottom > 0 and _AGY_JOB.fullmatch(lines[bottom].strip()):
            bottom -= 1
        if lines[bottom].strip() != rule:
            return None
    for i in range(bottom - 2, -1, -1):
        if lines[i].strip() == rule:
            first = lines[i + 1].lstrip()
            if not re.match(r"^>(?:\s|$)", first):
                return None
            return lines[:i], [first[1:], *lines[i + 2:bottom]], status
    return None


def agy_composer(screen: str) -> tuple[list[str], str] | None:
    frame = agy_frame(screen)
    return frame[1:] if frame else None


_AGY_QUESTION = re.compile(r"^\s*Question (\d{1,3})/(\d{1,3}):\s*(\S.*)$")
_AGY_CHOICE = re.compile(r"^([>❯›]?)\s*(\d{1,2})\. (?:\[([ xX])\]\s+(.+)|(Write-in(?:\.\.\.|…)))$")
_AGY_HINT = re.compile(r"(?:^|\s)(?:Toggle|Submit(?: All)?|Next|Write-in|Skip|Later)(?=\s|$)")


def agy_question(screen: str) -> dict | None:
    """Read only the active native checkbox picker. Never infer consent from a recommendation."""
    if "Question " not in screen or agy_composer(screen):
        return None
    lines = [s.rstrip() for s in screen.rstrip().splitlines()[-100:] if s.strip()]
    start = next((i for i in reversed(range(len(lines))) if _AGY_QUESTION.fullmatch(lines[i])), None)
    if start is None:
        return None
    number, total, prompt = _AGY_QUESTION.fullmatch(lines[start]).groups()
    if not 1 <= int(number) <= int(total):
        return None
    header = start >= 2 and lines[start - 2].strip() == "Question" and re.fullmatch(r"[─━]{3,}", lines[start - 1].strip())
    choices, cursor, write_in, hints = [], 0, False, []
    for row in lines[start + 1:]:
        text = row.strip()
        match = _AGY_CHOICE.fullmatch(text)
        if match:
            arrow, index, mark, label, custom = match.groups()
            if hints or write_in or int(index) != len(choices) + 1 or (cursor and arrow):
                return None
            if arrow:
                cursor = int(index)
            if custom:
                write_in = True
            else:
                choices.append({"text": label, "checked": mark != " "})
        elif re.fullmatch(r"[─━]{3,}", text):
            continue
        elif choices and _AGY_HINT.search(text) and (" · " in text or re.match(r"^(?:esc|enter|space|tab) ", text, re.I)):
            hints.append(text)
        elif not hints and not write_in and re.match(r"^\s{3,}\S", row) and not re.match(r"(?:\d+\.|Your answer:)", text):
            if choices:
                choices[-1]["text"] += " " + text
            else:
                prompt += " " + text
        else:
            return None
    if not choices or not cursor:
        return None
    footer = " ".join(hints)
    if not header and "Toggle" not in footer:
        return None
    complete = write_in or ("Toggle" in footer and re.search(r"\b(?:Submit|Next)\b", footer))
    return {"prompt": prompt, "number": int(number), "total": int(total), "choices": choices,
            "write_in": write_in, "cursor": cursor,
            "read_only": not complete or len(choices) > 9 or cursor > len(choices)}


def _agy_state(screen: str, native_busy: bool = False) -> str:
    box = agy_composer(screen)
    if box:
        # A pasted review may itself discuss approval prompts or keyboard shortcuts.
        body, footer = box
        if not any(line.strip() for line in body):
            footer = ">\n" + footer
    else:
        lines = [line.strip() for line in screen.splitlines() if line.strip()]
        if agy_question(screen):
            return "attention"
        footer = "\n".join(lines[-5:])
    if re.search(r"enter (?:confirm|select)|navigate .{0,4}enter|yes, i trust|select login method|"
                 r"allow (?:once|always)|accept changes|requires your approval", footer, re.I):
        return "attention"
    if native_busy or re.search(r"esc to (?:cancel|interrupt|stop)|^.{0,4}Generating\.\.\.", footer, re.I | re.M):
        return "busy"
    if re.search(r"\? for shortcuts|^>\s*$", footer, re.I | re.M):
        return "idle"
    return "starting"


def conversation_terminal_state(agent: str, screen: str) -> str:
    """Classify only the visible provider pane. Unknown frames are never ready."""
    if agent == "agy":
        return _agy_state(screen)
    markers = CONVERSATION_PROMPTS.get(agent)
    if not markers:
        return "starting"
    footer = "\n".join(screen.splitlines()[-12:])
    if (CONVERSATION_PICKER_RE.search(screen) or CONVERSATION_ATTENTION_RE.search(footer)
            or SUBMIT_FOOTER_RE.search(footer)):
        return "attention"
    if CONVERSATION_BUSY_RE.search(footer):
        return "busy"
    for line in footer.splitlines():
        words = line.lstrip(" \t│").split(maxsplit=1)
        if words and words[0] in markers:
            return "idle"
    return "starting"


def screen_state(screen: str) -> str:
    """Rough status from the bottom of the screen: 'attention' (agent is asking), 'busy', or 'idle'."""
    tail = "\n".join(screen.splitlines()[-25:])
    if ATTENTION_RE.search(tail) or SUBMIT_FOOTER_RE.search(tail):
        return "attention"
    return "busy" if BUSY_RE.search(tail) else "idle"


async def read(pane: str, since=None, before=None, limit=transcripts.MAX_MESSAGES,
               screen: bool = True, screen_hash: str = "") -> dict:
    """Messages are paged (see transcripts.page). The screen is omitted when not wanted or unchanged."""
    p = await pane_info(pane)
    tr = transcript_for(p)
    scr = await capture(pane)
    h = hashlib.md5(scr.encode()).hexdigest()[:12]
    out = {"session": p, "state": screen_state(scr), "screen_hash": h,
           "screen": scr if (screen and h != screen_hash) or not tr else None,
           "title": tr.title if tr else None, "transcript": str(tr.path) if tr else None, "messages": None}
    if tr:
        out.update(tr.page(since=since, before=before, limit=limit))
    if p["agent"] == "agy":
        out["state"] = _agy_state(scr, p.get("native_busy", False))
        if out["state"] == "attention" and before is None and (question := agy_question(scr)):
            out["question"] = question
        live = out["state"] == "busy" and before is None
        out["draft"] = (getattr(tr, "draft", "") or "") if live else ""
        out["activity"] = (getattr(tr, "activity", "") or "") if live else ""
        out["title"] = p.get("title") or out["title"]
        if not tr:
            out.update(transcripts.page([]))
    elif p["agent"] == "codex" and tr:
        state = conversation_terminal_state("codex", scr)
        if state != "starting":
            out["state"] = state
    return out


async def send(pane: str, text: str, submit: bool = True) -> None:
    """Paste text as one bracketed paste (keeps newlines inside the prompt), then press Enter."""
    if text and (await run("display-message", "-p", "-t", pane, "#{@aihub_agent}")).strip() == "agy":
        state = _agy_state(await capture(pane, 0))
        if state in {"attention", "starting"}:
            raise ValueError("Gemini is not ready. Check the Terminal tab and respond to the CLI prompt first.")
    if text:
        await paste(pane, text)
    if submit:
        await run("send-keys", "-t", pane, "Enter")


async def paste(pane: str, text: str) -> None:
    buf = f"aihub-{uuid.uuid4().hex[:8]}"
    await run("load-buffer", "-b", buf, "-", stdin=text.encode())
    await run("paste-buffer", "-p", "-d", "-b", buf, "-t", pane)
    await asyncio.sleep(0.4 + min(len(text) / 20000, 1.5))


def validate_terminal_text(text: str) -> None:
    if not isinstance(text, str) or not 1 <= len(text) <= 4096 or not text.isprintable():
        raise ValueError("Type up to 4096 printable characters. Use Enter separately.")


async def type_text(pane: str, text: str, *, private_cwd=None) -> None:
    """Type literal characters into exactly one terminal, without pressing Enter."""
    validate_terminal_text(text)
    if not re.fullmatch(r"%[0-9]+", pane):
        raise ValueError("Choose a tmux pane.")
    fmt = "#{pane_id}\t#{pane_dead}\t#{synchronize-panes}\t#{pane_current_path}"
    fields = (await run("display-message", "-p", "-t", pane, fmt)).rstrip("\n").split("\t", 3)
    if (len(fields) != 4 or fields[:2] != [pane, "0"] or fields[2] not in ("0", "off")
            or not fields[3] or private_cwd and private_cwd(fields[3])):
        raise ValueError("Direct typing is unavailable here. Check the terminal or use the chat composer.")
    # tmux parses a final semicolon as a command separator even for literal argv.
    if text.endswith(";"):
        text = text[:-1] + r"\;"
    await run("send-keys", "-t", pane, "-l", "--", text)


async def keys(pane: str, names: list[str]) -> None:
    bad = [k for k in names if k not in ALLOWED_KEYS]
    if bad:
        raise ValueError(f"key not allowed: {bad}")
    for k in names:
        await run("send-keys", "-t", pane, "DC" if k == "Delete" else k)
        await asyncio.sleep(0.05)


async def launch(cmd: str, cwd: str, prompt: str = "", name: str = "", node: str = "", transcript: str = "") -> dict:
    """Start an agent in a new detached tmux session; returns its pane record."""
    argv = shlex.split(cmd, posix=os.name != "nt")
    agent = _detect_agent(0, {0: (-1, " ".join(argv))}) or os.path.basename(argv[0])
    resumed = any(a in ("-r", "--resume", "-c", "--continue", "resume") for a in argv[1:])
    tpath = transcript  # resumed sessions keep appending to their original log
    if agent == "claude" and not resumed:
        sid = str(uuid.uuid4())
        argv += ["--session-id", sid]
        tpath = str(transcripts.claude_project_dir(os.path.realpath(cwd)) / f"{sid}.jsonl")
    # A managed task should not stall behind an interactive installer. Only
    # suppress the startup check in this process; leave standalone clients alone.
    if (agent == "codex" and node == "mac" and sys.platform == "darwin"
            and re.fullmatch(r"t-\d+-codex-[0-9a-f]{16}", name)):
        argv += ["-c", "check_for_update_on_startup=false"]
    # The shared MCP bearer token does not identify a particular CLI. Supply the
    # existing caller header only to this Mac's managed Codex sessions, without
    # changing the user's config or overriding any credentials.
    if (agent == "codex" and node == "mac" and sys.platform == "darwin"
            and re.fullmatch(r"t-\d+-codex-[0-9a-f]{16}|codex-resume-[0-9a-f-]{36}", name)
            and agent_settings.mac_mcp_server(agent).get("url") == "http://127.0.0.1:8765/mcp"):
        argv += ["-c", f'mcp_servers.aihub.http_headers.X-AIHub-Caller="mac/{name}"']
    if prompt and agent == "agy":
        # Let agy present its own workspace trust prompt before processing the message.
        argv += ["--prompt-interactive", prompt]
        prompt = ""
    if prompt and agent in ("claude", "codex"):
        argv.append(prompt)  # both accept an initial prompt and stay interactive
        prompt = ""
    name = re.sub(r"[^A-Za-z0-9_-]", "-", name or f"{agent}-{time.strftime('%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}")
    env = ["-e", f"AIHUB_CALLER={node}/{name}"] if node else []  # lets MCP clients identify this agent to the hub
    env += ["-e", f"PATH={os.environ.get('PATH', '')}"]  # the node's PATH (incl. nvm etc.), not the tmux server's
    missing_mcp = (sys.platform == "darwin" and agent in ("codex", "agy")
                   and not agent_settings.mac_mcp_server(agent))
    pane = (await run("new-session", "-d", "-P", "-F", "#{pane_id}", "-s", name, "-c", cwd, *env,
                      "-x", "200", "-y", "50", shlex.join(argv))).strip()
    await run("set-option", "-p", "-t", pane, "@aihub_agent", agent)
    if missing_mcp:
        await run("set-option", "-p", "-t", pane, "@aihub_mcp_missing", "1")
    if tpath and agent != "agy":
        await run("set-option", "-p", "-t", pane, "@aihub_transcript", tpath)
    if prompt:  # generic TUI: wait for it to draw, then type
        await asyncio.sleep(4)
        await send(pane, prompt)
    return await pane_info(pane)


async def kill(pane: str) -> None:
    await run("kill-pane", "-t", pane)
