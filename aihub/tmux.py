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
from dataclasses import dataclass
from pathlib import Path

from . import agent_settings, antigravity, codex_permissions, side_cards, transcripts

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
                or not await asyncio.to_thread(transcripts.codex_pinned_launch, meta, created,
                                               _codex_launch_prompt(command[1].strip()))):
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


def _codex_side_owner(matches, pinned, pids, files):
    """A TUI keeps /side rollouts open even after the user returns to the main chat."""
    by_path = {m["path"]: m for m in matches}
    main = by_path.get(pinned)
    writers = [{path for name, path in files.get(pid, ()) if name == "codex"} for pid in pids]
    # The same process must hold the exact pin and every child. A second CLI, a
    # mismatched cwd or an unverified file makes this exception inapplicable.
    if not main or len(by_path) != len(matches) or list(filter(bool, writers)) != [set(by_path)]:
        return None
    for path, meta in by_path.items():
        try:
            with Path(path).open("rb") as stream:
                header = json.loads(stream.readline(262145))
        except (OSError, ValueError, RecursionError):
            return None
        if not isinstance(header, dict) or header.get("type") != "session_meta":
            return None
        info = header.get("payload")
        if (not isinstance(info, dict) or info.get("source") != "cli" or info.get("originator") != "codex-tui"
                or info.get("id") != meta["id"] or info.get("cwd") != meta["cwd"]):
            return None
        if path == pinned:
            if info.get("thread_source") != "user" or info.get("attached_thread"):
                return None
        else:
            base = info.get("history_base")
            if (info.get("thread_source") != "tui_side_chat" or info.get("attached_thread") is not True
                    or info.get("forked_from_id") != main["id"] or not isinstance(base, dict)
                    or base.get("thread_id") != main["id"]):
                return None
    return main


def _owned_chat(agent: str, cwd: str, pids, files, *, pinned=None) -> dict | None:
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
    if agent == "codex" and pinned and len(matches) > 1:
        return _codex_side_owner(matches, pinned, pids, files)
    return matches[0] if len(matches) == 1 else None


def _codex_launch_prompt(arguments: str) -> str:
    """Strip only known launch flags in the order emitted by Node._with_options."""
    for flags in codex_permissions.FLAGS.values():
        if flags and arguments.startswith(" ".join(flags) + " "):
            arguments = arguments[len(" ".join(flags)) + 1:]
            break
    return re.sub(r"^(?:-m [\w.:\[\]-]+ )?(?:-c model_reasoning_effort=[\w.:\[\]-]+ )?"
                  r"(?:-c service_tier=(?:priority|default) )?", "", arguments, count=1)


def _codex_resume_thread(command: str, session: str) -> str:
    """Only a native resume in AIHub's own named session, never a child or a prompt mentioning resume."""
    try:
        argv = shlex.split(command)
    except ValueError:
        return ""
    if (len(argv) < 3 or os.path.basename(argv[0]) != "codex" or argv[1] != "resume"
            or session != "codex-resume-" + argv[2] or not re.fullmatch(r"[0-9a-f-]{36}", argv[2])):
        return ""
    options = argv[3:]
    for flags in (*codex_permissions.FLAGS.values(), ("--ask-for-approval", "on-request")):
        if flags and tuple(options[:len(flags)]) == flags:
            options = options[len(flags):]
            break
    if len(options) % 2 or any(flag not in ("-m", "-c") for flag in options[::2]):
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
            meta = _owned_chat(p["agent"], p["cwd"], owners[p["pane"]], files, pinned=p["transcript"])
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
    positions = {p["pane"]: PaneCursor() for p in agents if verify_conversations and p["agent"] == "agy"}
    screens = await asyncio.gather(*(capture(p["pane"], 0, positions[p["pane"]]) if p["pane"] in positions
                                     else capture(p["pane"], 0 if verify_conversations else 25) for p in agents),
                                   return_exceptions=True)
    for p, scr in zip(agents, screens):
        p["state"] = screen_state(scr) if isinstance(scr, str) else None
        if p["agent"] == "codex" and isinstance(scr, str):
            if (fast := _codex_fast(scr)) is not None:
                p["fast_active"] = fast
        if p["agent"] == "agy":
            p["state"] = _agy_state(scr if isinstance(scr, str) else "", p.get("native_busy", False),
                                    positions.get(p["pane"]))
        if verify_conversations:
            p["conversation_state"] = p["state"] if p["agent"] == "agy" else conversation_terminal_state(p["agent"], scr if isinstance(scr, str) else "")
        # Native cards can hide the composer or leave the main prompt visible
        # beneath them. Neither layout is available for a regular delivery.
        if isinstance(scr, str) and side_cards.visible(p["agent"], scr):
            p["native_side"] = True
            p["state"] = "busy"
            if verify_conversations:
                p["conversation_state"] = "busy"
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


@dataclass
class PaneCursor:
    """Physical cursor for one capture. A PID pins reads used for actual input."""
    pid: str = ""
    x: int = 0
    y: int | None = None
    width: int = 0
    visible: bool = True


async def capture(pane: str, lines: int = 200, cursor: PaneCursor | None = None) -> str:
    if cursor is not None:
        # tmux reports physical rows. -J joins soft wraps and would shift the cursor
        # into a different row. Read geometry and the visible pane in one command.
        fmt = ("#{pane_id} #{pane_pid} #{cursor_x} #{cursor_y} #{pane_width} #{pane_height} "
               "#{cursor_flag} #{pane_in_mode} #{pane_dead} #{synchronize-panes} #{bracket_paste_flag}")
        out = await run("display-message", "-p", "-t", pane, fmt, ";", "capture-pane", "-p", "-t", pane)
        header, _, screen = out.partition("\n")
        fields = header.split()
        if len(fields) != 11 or fields[0] != pane or not all(s.isdigit() for s in fields[1:6]):
            raise TerminalCheckError("Could not verify the terminal cursor.")
        x, y, width, height = map(int, fields[2:6])
        visible, mode, dead, sync, bracket = fields[6:]
        if (screen.count("\n") != height or not screen.endswith("\n") or x >= width or y >= height
                or (cursor.pid and (fields[1] != cursor.pid or mode != "0" or dead != "0"
                                    or sync not in ("0", "off") or bracket != "1"))):
            raise TerminalCheckError("The terminal process, focus or input mode changed.")
        # A modal can hide the cursor. It must remain readable, but cannot
        # serve as evidence for pasting into the underlying prompt.
        cursor.x, cursor.y, cursor.width = x, y, width
        cursor.visible = visible == "1" and mode == "0" and dead == "0"
        return screen[:-1]
    out = await run("capture-pane", "-p", "-J", "-t", pane, "-S", f"-{lines}")
    return out.rstrip("\n")


_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_SGR = re.compile(r"\x1b\[[0-9;:]{0,96}m")


async def _terminal_snapshot(pane: str, *, lines: int = 200) -> tuple[str, str | None]:
    """Keep the normal screen authoritative, including for approval hashes."""
    # Queue both reads in one tmux invocation to minimize skew during redraws.
    separator = uuid.uuid4().hex
    args = ("capture-pane", "-p", "-J", "-t", pane, "-S", f"-{lines}")
    try:
        pair = await run(*args, ";", "display-message", "-p", "-t", pane, separator, ";", *args, "-e")
    except RuntimeError:
        return await capture(pane, lines), None
    plain, found, colors = pair.partition(separator + "\n")
    if not found:
        return await capture(pane, lines), None
    plain = plain.rstrip("\n")
    # tmux may include hidden hyperlink targets (OSC 8). Only SGR formatting
    # for this exact visible text can leave the node.
    colors = _OSC.sub("", colors.rstrip("\n"))
    if (colors == plain or len(colors) > 512_000 or "\x1b" in plain
            or _SGR.sub("", colors) != plain):
        return plain, None
    return plain, colors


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


class TerminalCheckError(ValueError):
    """A fixed diagnostic safe to return to the sender without terminal output."""


def _mac_claude_owner(root: Path, pane_pid: str, target: str, meta: dict) -> tuple | None:
    # The launcher can be a shell wrapper. Match a descendant in this exact pane,
    # including its start time (Claude records Darwin lstart in UTC), not a launch flag.
    result = subprocess.run(["/bin/ps", "-A", "-o", "pid=,ppid=,lstart="],
                            env=dict(os.environ, TZ="UTC", LC_ALL="C"), capture_output=True,
                            text=True, timeout=3, check=True)
    table = {}
    for line in result.stdout.splitlines():
        pid, parent, started = line.split(None, 2)
        table[int(pid)] = (int(parent), started.strip())
    if int(pane_pid) not in table:
        raise ValueError
    owner = None
    for pid in _pane_processes(int(pane_pid), table):
        path = root / f"{pid}.json"
        if path.is_symlink():
            raise ValueError
        try:
            with path.open("rb") as record:
                entry = json.loads(record.read(16384))
        except FileNotFoundError:
            continue
        started = table[pid][1]
        if (owner or not isinstance(entry, dict) or entry.get("pid") != pid
                or entry.get("pidDomain") != "darwin" or entry.get("procStart") != started
                or entry.get("kind") != "interactive" or entry.get("entrypoint") != "cli"
                or entry.get("tmux") != target or f"claude:{entry.get('sessionId')}" != meta["conversation"]
                or not isinstance(entry.get("cwd"), str) or not os.path.samefile(entry["cwd"], meta["cwd"])):
            raise ValueError
        owner = (pane_pid, pid, started, target)
    return owner


async def claude_relay_owner(ref: str, meta: dict) -> tuple | None:
    """Return live CLI identity, or None for clients without a native registration."""
    if sys.platform != "darwin":
        return None
    root = transcripts.claude_home() / "sessions"
    if not root.is_dir():
        return None
    try:
        fmt = "#{pane_pid}\t#{session_name}:#{window_id}.#{pane_id}"
        pid, target = (await run("display-message", "-p", "-t", ref, fmt)).strip().split("\t")
        if not pid.isdigit() or not target.endswith("." + ref) or root.is_symlink():
            raise ValueError
        return await asyncio.to_thread(_mac_claude_owner, root, pid, target, meta)
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        raise TerminalCheckError("Could not verify Claude's live session. Check the linked chat in Terminal.") from exc


async def check_restart(pane: dict) -> None:
    """Recheck before closing. Do not lose terminal drafts, queued work or approvals."""
    await check_idle_input(pane, require_history=bool(pane.get("pin_only")))


async def check_idle_input(pane: dict, *, require_history: bool) -> None:
    ref, agent = pane["pane"], pane["agent"]
    screen = await capture(ref, 0)
    if side_cards.visible(agent, screen):
        raise TerminalCheckError("Leave the native side chat first.")
    footer = "\n".join(screen.splitlines()[-12:])
    props = await run("display-message", "-p", "-t", ref, "#{pane_in_mode} #{cursor_x}")
    mode, cursor = props.split()
    if (mode != "0" or conversation_terminal_state(agent, screen) != "idle" or
            re.search(r"Queued follow-up inputs|enter to (?:select|confirm)|esc to (?:dismiss|go back)", footer, re.I)):
        raise TerminalCheckError("Check the terminal and wait for an idle conversation.")
    markers = CONVERSATION_PROMPTS.get(agent, (">", "❯", "›"))
    row = next((line for line in reversed(footer.splitlines()) if line.lstrip(" \t│").startswith(markers)), "")
    field = row.lstrip(" \t│")
    content = field[1:].strip().rstrip("│").strip()
    if (not row or int(cursor) > len(row) - len(field) + 2 or (content and not re.fullmatch(
            r"Ask Codex to do anything|Type (?:a |your )?message(?: here)?[.…]*|Ask anything[.…]*", content, re.I))):
        raise TerminalCheckError("Check the terminal for an unsent draft.")
    if require_history:
        # Even the original process arguments can have gone stale after an in-CLI /new or /resume.
        # Without native identity, also require actual history on the current screen.
        log = transcript_for(pane)
        recent = log.page(limit=30)["messages"] if log else []
        visible = re.sub(r"\W", "", screen).casefold()
        turns = [m for m in recent if m.get("role") in ("user", "assistant")][-2:]
        for turn in reversed(turns):
            tail = re.sub(r"\W", "", turn.get("text") or "").casefold()[-320:]
            if any(tail[i:i + 24] in visible for i in range(0, len(tail) - 23, 24)):
                break
        else:
            raise TerminalCheckError("Could not match recent chat history on screen. Check the linked chat in Terminal.")


_AGY_JOB = re.compile(r"●\s+\[\d{2}:\d{2}:\d{2}\]\s+.+\s+running", re.I)
_AGY_CHILD = re.compile(
    r"●\s+Agent\(.+\)\s+·\s+Gemini[ -]\w.*\s+·\s+"
    r"(?:\d+h\s*)?(?:\d+m\s*)?\d+(?:\.\d+)?s", re.I)
# The optional /agents shortcut belongs to the count, not the model name.
_AGY_CHILD_COUNT = re.compile(
    r"(?:^|·)\s*([1-9]\d{0,2}) subagent(?:\(s\)|s)?(?:\s+·\s+/agents)?(?=\s*(?:·|$))", re.I)


def agy_model_status(status: str) -> bool:
    """Named models can display effort in parentheses or after a separator."""
    status = _AGY_CHILD_COUNT.sub("", status).strip()
    status = re.sub(r"^(?:\? for shortcuts|esc to cancel)\s+(?:·\s+)?", "", status, flags=re.I)
    # The CLI can append a /tasks shortcut to the background job count.
    status = re.sub(r"\s+·\s+\d+ task(?:\(s\)|s)?(?:\s+·\s+/tasks)?$", "", status, flags=re.I)
    # Managed Gemini profiles wrap the model and add an /agents shortcut.
    if profile := re.fullmatch(rf"{agent_settings.AGY_PROGRESS_NAME}\s+\((Gemini [^\n]+)\)(?:\s+/agents)?", status):
        status = profile[1]
    effort = r"(?:extra high|high|medium|low|minimal|max|default)"
    return bool(re.search(r"\bGemini(?:\s+|-)\d", status, re.I) or re.fullmatch(
        r"Gemini [\w.-]+(?: [\w.-]+){0,2}\s+"
        rf"(?:\({effort}\)(?: · [\w.-]+)?|·\s+{effort})", status, re.I))


_AGY_OVERLAY = re.compile(
    r"^[ \t│]*(?:[>❯›»▶]|\d+[.)]\s+|\[[ xX]\]\s+|Question \d+/\d+|"
    r"(?:Allow|Approve|Deny|Reject|Confirm|Trust|Select|Choose|Navigate|Write-in)\b)|"
    r"\b(?:enter(?:/esc)? (?:to )?(?:select|confirm|submit|accept|approve|dismiss|choose)|"
    r"esc (?:to )?(?:dismiss|go back)|type to search workspace files|press enter|"
    r"requires your approval|allow once|always allow|yes, i trust)\b", re.I | re.M)


def _agy_body(lines, top, bottom, status):
    body = lines[top + 1:bottom]
    if not body:
        return None
    if body[0].lstrip().startswith("│"):
        # Earlier clients enclose every line of the input in vertical rules.
        if not all(re.fullmatch("│.*│", line.strip()) for line in body):
            return None
        body = [line.strip()[1:-1] for line in body]
    first = body[0].lstrip()
    if not re.match(r"^>(?:\s|$)", first):
        return None
    return lines[:top], [first[1:], *body[1:]], status


def agy_frame(screen: str, cursor: PaneCursor | None = None) -> tuple[list[str], list[str], str] | None:
    """Locate the focused editor. Without physical coordinates only trust known layouts."""
    if cursor and cursor.y is not None:
        lines = screen.split("\n")
        if not cursor.visible or not (0 < cursor.y < len(lines) - 1 and cursor.width >= 3):
            return None
        # The prompt can span several rows. The surrounding full-width rules move
        # with the editor as panels appear, disappear or wrap below it.
        rules = {"─" * cursor.width, "━" * cursor.width}
        top = next((i for i in range(cursor.y - 1, -1, -1) if lines[i] in rules), None)
        bottom = next((i for i in range(cursor.y + 1, len(lines)) if lines[i] in rules), None)
        if top is None or bottom is None or lines[top] != lines[bottom] or lines[cursor.y] in rules:
            return None
        controls = "\n".join(lines[bottom + 1:]).strip()
        # Treat everything below the editor as controls, never as draft text.
        # Require a Gemini footer but do not parse model names, job counts or timers.
        if (not re.search(r"\bGemini\b|\? for shortcuts|esc to (?:cancel|stop|interrupt)", controls, re.I)
                or _AGY_OVERLAY.search(controls) or CONVERSATION_ATTENTION_RE.search(controls)
                or CONVERSATION_PICKER_RE.search(controls)):
            return None
        return _agy_body(lines, top, bottom, controls)

    lines = screen.rstrip().splitlines()
    if len(lines) < 4 or not re.fullmatch(r"[─━]{3,}", lines[-2].strip()):
        return None
    status = lines[-1].strip()
    rule = lines[-2].strip()
    bottom = len(lines) - 2
    # Shell jobs and child agents share a ruled panel below the composer.
    # Never skip unrecognised rows, including selection or approval controls.
    counts = _AGY_CHILD_COUNT.findall(status)
    if counts or _AGY_JOB.fullmatch(lines[bottom - 1].strip()):
        if not agy_model_status(status) or len(counts) > 1:
            return None
        children = 0
        while bottom > 0:
            bottom -= 1
            row = lines[bottom].strip()
            if row == rule:
                break
            if _AGY_CHILD.fullmatch(row):
                children += 1
            elif not _AGY_JOB.fullmatch(row):
                return None
        if not bottom or children != (int(counts[0]) if counts else 0):
            return None
    for i in range(bottom - 2, -1, -1):
        if lines[i].strip() == rule:
            return _agy_body(lines, i, bottom, status)
    return None


def agy_composer(screen: str, cursor: PaneCursor | None = None) -> tuple[list[str], str] | None:
    frame = agy_frame(screen, cursor)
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


def agy_file_picker(screen: str) -> bool:
    """Recognize the active empty @ menu, never a quote in a transcript or draft."""
    if "Type to search workspace files" not in screen:
        return False
    rows = [s.strip() for s in screen.rstrip().splitlines()[-8:] if s.strip()]
    if rows and rows[-1].startswith("Gemini") and agy_model_status(rows[-1]):
        rows.pop()
    if len(rows) < 3 or not re.fullmatch(r"[─━]{3,}", rows[-3]):
        return False
    if not re.fullmatch(r">\s+Type to search workspace files(?:\.\.\.|…)\s+File\s+"
                        r"Keep typing to filter files or directories", rows[-2]):
        return False
    # CLI versions vary in the optional Tab/Esc hints and right-hand model label.
    footer = rows[-1].split("Gemini ", 1)[0].strip()
    return bool(re.fullmatch(r"[↑↓/ ]*Navigate\s+·\s+enter Select(?:\s+·\s+(?:esc|tab) [\w -]+)*", footer, re.I))


def _agy_state(screen: str, native_busy: bool = False, cursor: PaneCursor | None = None) -> str:
    if agy_file_picker(screen):
        # Still block submission. Enter would select a file, not send the message.
        return "attention"
    box = agy_composer(screen, cursor)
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


def claude_folded_busy(screen: str) -> int | None:
    """A folded multiline paste temporarily replaces Claude's interrupt hint."""
    tail = [line.strip() for line in screen.rstrip().splitlines()[-7:]]
    if len(tail) < 5 or tail[-1] != "paste again to expand":
        return None
    if not all(re.fullmatch("─{3,}", tail[i]) for i in (-4, -2)):
        return None
    match = re.fullmatch(r"❯\s+\[Pasted text #\d+ \+([\d,]+) lines?\]", tail[-3])
    if not match or not any(re.match(r"[·✢✳✽✶✻]\s+[A-Za-z]+ing…", line) for line in tail[-7:-4]):
        return None
    count = match[1].replace(",", "")
    return int(count) if 0 < len(count) <= 6 else None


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
    if CONVERSATION_BUSY_RE.search(footer) or (agent == "claude" and claude_folded_busy(footer)):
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
               screen: bool = True, screen_hash: str = "", ansi: bool = False, ansi_hash: str = "") -> dict:
    """Messages are paged (see transcripts.page). The screen is omitted when not wanted or unchanged."""
    p = await pane_info(pane)
    tr = transcript_for(p)
    styled = ansi and screen and before is None
    scr, colors = await _terminal_snapshot(pane) if styled else (await capture(pane), None)
    h = hashlib.md5(scr.encode()).hexdigest()[:12]
    out = {"session": p, "state": screen_state(scr), "screen_hash": h,
           "screen": scr if (screen and h != screen_hash) or not tr else None,
           "title": tr.title if tr else None, "transcript": str(tr.path) if tr else None, "messages": None}
    if styled:
        # Color-only changes, e.g. a moving selection, leave the plain hash intact.
        version = hashlib.sha256((colors or scr).encode()).hexdigest()[:16]
        out["ansi_hash"] = version
        out["screen_ansi"] = colors if version != ansi_hash or out["screen"] is not None else None
    if tr:
        out.update(tr.page(since=since, before=before, limit=limit))
    if p["agent"] == "agy":
        out["state"] = _agy_state(scr, p.get("native_busy", False))
        if out["state"] == "attention" and before is None:
            if agy_file_picker(scr):
                out["file_picker"] = True
            elif question := agy_question(scr):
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
    if p.get("native_side"):
        out["state"] = "busy"
    return out


async def send(pane: str, text: str, submit: bool = True) -> None:
    """Paste text as one bracketed paste (keeps newlines inside the prompt), then press Enter."""
    agent = (await run("display-message", "-p", "-t", pane, "#{@aihub_agent}")).strip() if text else ""
    if agent in ("agy", "codex", "claude"):
        screen = await capture(pane, 0)
        if side_cards.visible(agent, screen):
            raise ValueError("Leave the native side chat before sending to the main chat.")
        if agent == "agy" and _agy_state(screen) in {"attention", "starting"}:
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
    # A full-width IME space is a visible column gap, but fails str.isprintable().
    if not isinstance(text, str) or not 1 <= len(text) <= 4096 or not text.replace("\u3000", " ").isprintable():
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
    # agy resumes with the saved profile. Switching agents in the TUI can fork
    # the conversation, so only select our managed profile for a new chat.
    if agent == "agy" and node == "mac" and "--conversation" in argv and "--agent" in argv:
        index = argv.index("--agent")
        if index + 1 < len(argv) and re.fullmatch(agent_settings.AGY_PROGRESS_NAME, argv[index + 1]):
            del argv[index:index + 2]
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
    if node == "mac" and agent == "claude":
        env += ["-e", "CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY=1"]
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
