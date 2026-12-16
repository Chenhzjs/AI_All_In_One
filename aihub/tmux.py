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
import uuid
from pathlib import Path

from . import transcripts

AGENT_RE = re.compile(r"(?:^|[/\\\s])(claude|codex|gemini|aider|opencode|cursor-agent|qwen|amp)(?:\.exe|\.js|\.cmd)?(?:\s|$)")
FMT = "#{pane_id}\t#{session_name}\t#{window_index}\t#{pane_index}\t#{pane_pid}\t#{pane_current_path}\t#{pane_current_command}\t#{session_attached}\t#{window_activity}\t#{@aihub_agent}\t#{@aihub_transcript}\t#{pane_dead}"
_LINUX_PROC = Path("/proc")

# tmux key names accepted from the web app (anything else is rejected)
ALLOWED_KEYS = {"Enter", "Escape", "Tab", "BTab", "Up", "Down", "Left", "Right", "C-c", "C-d", "C-o", "C-r", "C-t",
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
    for line in out.splitlines():
        f = line.split("\t")
        if len(f) < 12:
            if verify_conversations:
                raise RuntimeError("Could not verify the tmux pane list")
            continue
        pane_id, sess, win, idx, pid, cwd, cmd, attached, activity, agent, tpath, dead = f[:12]
        live_agent = _detect_agent(int(pid), table) if verify_conversations or not agent or not tpath else None
        agent = agent or live_agent
        if not tpath and dead == "0" and live_agent == agent and agent in ("codex", "claude") and _LINUX_PROC.is_dir():
            tpath = await asyncio.to_thread(_live_transcript, pane_id, int(pid), agent, table)
        panes.append({
            "id": "tmux:" + pane_id, "kind": "tmux", "pane": pane_id,
            "name": f"{sess}:{win}.{idx}", "agent": agent or cmd, "is_agent": bool(agent),
            "cwd": cwd, "attached": attached != "0",
            "activity": int(activity or 0), "transcript": tpath or None,
        })
        if verify_conversations:
            panes[-1]["conversation_alive"] = bool(tpath and dead == "0" and live_agent and live_agent == agent)
            panes[-1]["conversation_state"] = "stopped"
    # live status for agent panes from the bottom of their screens (cheap: ~25 lines each)
    agents = [p for p in panes if p["is_agent"] and (not verify_conversations or p["conversation_alive"])]
    screens = await asyncio.gather(*(capture(p["pane"], 0 if verify_conversations else 25) for p in agents),
                                   return_exceptions=True)
    for p, scr in zip(agents, screens):
        p["state"] = screen_state(scr) if isinstance(scr, str) else None
        if verify_conversations:
            p["conversation_state"] = conversation_terminal_state(p["agent"], scr if isinstance(scr, str) else "")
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
CONVERSATION_PICKER_RE = re.compile(
    r"^[ \t│╭┌─]*\b(?:resume (?:a |an )?(?:previous |saved )?(?:session|conversation|thread)|"
    r"(?:select|choose|search) (?:a |for )?(?:session|conversation)s?)"
    r"(?:[ \t]+\([^)\n]+\))?[ \t│─╮┐]*$",
    re.I | re.M,
)
CONVERSATION_ATTENTION_RE = re.compile(
    r"^[ \t│]*(?:[❯›][ \t]+\d+\.[ \t]+\S|"
    r"(?:do you want to|would you like to) (?:trust|run|allow|execute|proceed)\b|"
    r"(?:press )?enter to (?:select|confirm)\b|yes, i trust\b)",
    re.I | re.M,
)
CONVERSATION_BUSY_RE = re.compile(
    r"\b(?:esc|ctrl\+c) to interrupt\b|[·•] \d+ shells?\b|"
    r"^[ \t│]*[·•✶✻✳✽][ \t]+(?:working|thinking)(?:[ \t]*(?:…|\(|$))",
    re.I | re.M,
)
CONVERSATION_PROMPTS = {"claude": "❯", "codex": "›"}


def conversation_terminal_state(agent: str, screen: str) -> str:
    """Classify only the visible provider pane. Unknown frames are never ready."""
    marker = CONVERSATION_PROMPTS.get(agent)
    if not marker:
        return "starting"
    footer = "\n".join(screen.splitlines()[-12:])
    if CONVERSATION_PICKER_RE.search(screen) or CONVERSATION_ATTENTION_RE.search(footer):
        return "attention"
    if CONVERSATION_BUSY_RE.search(footer):
        return "busy"
    if any(line.lstrip(" \t│").split(maxsplit=1)[:1] == [marker] for line in footer.splitlines()):
        return "idle"
    return "starting"


def screen_state(screen: str) -> str:
    """Rough status from the bottom of the screen: 'attention' (agent is asking), 'busy', or 'idle'."""
    tail = "\n".join(screen.splitlines()[-25:])
    if ATTENTION_RE.search(tail):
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
    return out


async def send(pane: str, text: str, submit: bool = True) -> None:
    """Paste text as one bracketed paste (keeps newlines inside the prompt), then press Enter."""
    if text:
        buf = f"aihub-{uuid.uuid4().hex[:8]}"
        await run("load-buffer", "-b", buf, "-", stdin=text.encode())
        await run("paste-buffer", "-p", "-d", "-b", buf, "-t", pane)
        await asyncio.sleep(0.4 + min(len(text) / 20000, 1.5))  # let the TUI finish ingesting the paste
    if submit:
        await run("send-keys", "-t", pane, "Enter")


async def keys(pane: str, names: list[str]) -> None:
    bad = [k for k in names if k not in ALLOWED_KEYS]
    if bad:
        raise ValueError(f"key not allowed: {bad}")
    for k in names:
        await run("send-keys", "-t", pane, k)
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
    if prompt and agent in ("claude", "codex"):
        argv.append(prompt)  # both accept an initial prompt and stay interactive
        prompt = ""
    name = re.sub(r"[^A-Za-z0-9_-]", "-", name or f"{agent}-{time.strftime('%m%d-%H%M%S')}")
    env = ["-e", f"AIHUB_CALLER={node}/{name}"] if node else []  # lets MCP clients identify this agent to the hub
    env += ["-e", f"PATH={os.environ.get('PATH', '')}"]  # the node's PATH (incl. nvm etc.), not the tmux server's
    pane = (await run("new-session", "-d", "-P", "-F", "#{pane_id}", "-s", name, "-c", cwd, *env,
                      "-x", "200", "-y", "50", shlex.join(argv))).strip()
    await run("set-option", "-p", "-t", pane, "@aihub_agent", agent)
    if tpath:
        await run("set-option", "-p", "-t", pane, "@aihub_transcript", tpath)
    if prompt:  # generic TUI: wait for it to draw, then type
        await asyncio.sleep(4)
        await send(pane, prompt)
    return await pane_info(pane)


async def kill(pane: str) -> None:
    await run("kill-pane", "-t", pane)
