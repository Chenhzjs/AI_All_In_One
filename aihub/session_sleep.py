"""Close a verified, detached task CLI. Never parse an arbitrary shell command or send exit keys."""
from __future__ import annotations

import asyncio
from pathlib import Path
import os
import re
import shlex
import shutil
import time

from . import followups, tmux, transcripts

IDLE_SECONDS = 24 * 60 * 60
# window_activity includes automatic TUI repaints, even on an untouched detached pane.
_STAMP = ("#{pane_id}|#{session_name}|#{@aihub_agent}|#{session_windows}|#{window_panes}|"
          "#{session_attached}|#{window_linked}|#{pane_dead}|#{pane_in_mode}|#{pane_synchronized}|"
          "#{pane_pid}|#{session_created}|#{session_activity}|#{cursor_x}")
_WORK = re.compile(r"\b[1-9]\d* (?:background )?(?:shell|terminal|agent|subagent|job|task)s?\b|"
                   r"\b(?:shells?|terminals?|jobs?) still running\b|●\s+\[\d\d:\d\d:\d\d\].+ running\b", re.I)


async def _snapshot(ref, agent, name, automatic=False):
    stamp = (await tmux.run("display-message", "-p", "-t", ref, _STAMP)).rstrip("\n")
    fields = stamp.split("|")
    if (len(fields) != 14 or fields[:10] != [ref, name, agent, "1", "1", "0", "0", "0", "0", "0"]
            or not all(re.fullmatch("[0-9]+", v) for v in fields[10:]) or not all(map(int, fields[10:13]))):
        raise ValueError("Sleep requires a detached, single-pane AIHub session outside copy mode.")
    if automatic and max(map(int, fields[11:13])) > time.time() - IDLE_SECONDS:
        raise ValueError("This terminal was recently started or used.")
    caller = await tmux.run("show-environment", "-t", name, "AIHUB_CALLER")
    if caller.rstrip("\n") != f"AIHUB_CALLER=mac/{name}":
        raise ValueError("Cannot confirm that AIHub started this session.")
    return stamp


async def _close(ref, stamp):
    # -F evaluates a tmux format, not a shell command. Compare again inside the server
    # so a replaced pane, a new attachment or a split window invalidates the close.
    if not re.fullmatch(r"%[0-9]+", ref) or not re.fullmatch(r"%[0-9]+\|[a-zA-Z0-9_|-]+", stamp):
        raise ValueError("Invalid terminal identity.")
    result = await tmux.run("if-shell", "-F", "-t", ref, "#{==:" + _STAMP + "," + stamp + "}",
                            f"kill-pane -t {ref}", "display-message -p changed")
    if result.strip():
        raise ValueError("The terminal changed while checking whether it was safe to sleep.")


def _check_input(agent, screen, cursor):
    footer = "\n".join(screen.splitlines()[-12:])
    if _WORK.search(footer):
        raise ValueError("Wait for background work to finish before sleeping this agent.")
    if (tmux.conversation_terminal_state(agent, screen) != "idle"
            or followups.composer_state(screen, agent, "", cursor=cursor) != "empty"):
        raise ValueError("Check the terminal for a draft, queued message or pending prompt.")


async def sleep(node, session, conversation, automatic):
    agent, thread = transcripts.conversation_parts(conversation)
    meta = await asyncio.to_thread(transcripts.resolve_conversation, conversation)
    preset = node._preset_for(agent)
    if (meta["agent"] != agent or meta["conversation"] != conversation or not node._can_resume(meta, preset)
            or not shutil.which(shlex.split(preset)[0])):
        raise ValueError("Check the CLI executable and original working directory before sleeping.")
    log = Path(meta["path"])
    stat = log.stat()
    if not stat.st_size or (automatic and not 0 < stat.st_mtime <= time.time() - IDLE_SECONDS):
        raise ValueError("The conversation is empty or recently active.")
    for record in getattr(node, "_delivery_receipts", {}).values():
        if (record.session == session and not record.confirmed
                and time.monotonic() - record.start < record.lifetime and record.observe() != "delivered"):
            raise ValueError("Wait for pending deliveries before sleeping this agent.")
    pane = await node._conversation_pane(meta)
    if (not pane or pane["id"] != session or pane["agent"] != agent or pane.get("attached") is not False
            or pane.get("conversation", conversation) != conversation or not pane.get("conversation_alive")
            or pane.get("conversation_state") != "idle" or pane.get("native_busy")
            or (pane.get("pin_only") and not pane.get("resume_verified"))
            or os.path.realpath(pane["cwd"]) != os.path.realpath(meta["cwd"])):
        raise ValueError("Only the original idle, detached task terminal can sleep.")
    ref = pane["pane"]
    name = pane["name"].partition(":")[0]
    if (session != "tmux:" + ref or (name != f"{agent}-resume-{thread}"
            and not re.fullmatch(rf"t-\d+-{agent}-(?:[a-f0-9]{{4}}|[a-f0-9]{{16}})", name)
            and not re.fullmatch(rf"{agent}-\d{{4}}-\d{{6}}-[a-f0-9]{{8}}", name))):
        raise ValueError("Choose an AIHub-managed task or resumed conversation.")
    stamp = await _snapshot(ref, agent, name, automatic)
    await tmux.check_restart(pane)
    _check_input(agent, await tmux.capture(ref, 0), int(stamp.rpartition("|")[2]))
    current = log.stat()
    if (not os.path.samestat(stat, current) or stat.st_mtime_ns != current.st_mtime_ns
            or stat.st_size != current.st_size):
        raise ValueError("This conversation changed while checking the terminal.")
    await _close(ref, stamp)
