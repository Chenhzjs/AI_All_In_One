"""Request-level token counters from one verified local conversation log."""
from __future__ import annotations

import json
import os
import re
import stat
from datetime import datetime
from pathlib import Path

# Only expose short model identifiers. Paths, URLs, credential-like strings and
# generic free text must not leak into the usage dashboard as model labels.
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+\[\]:-]{0,79}")
_PRIVATE = re.compile(r"(?i)\.\.|token|password|secret|bearer|api[_.-]?key|credential|"
                      r"sk[-_]|gh[pousr]_|github_pat_|AIza|AKIA|xox[baprs]-|eyJ[A-Za-z0-9_-]+\.|"
                      r"[a-z0-9]{24}|[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-")
_MAX = 2**53 - 1


def _timestamp(value):
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo:
                return stamp.timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return None


def _row(ts, model, usage, *, read="cached_input_tokens", write=None):
    if ts is None or not isinstance(usage, dict):
        return None
    total, cached, output = usage.get("input_tokens"), usage.get(read), usage.get("output_tokens")
    created = usage.get(write, 0) if write else 0
    if total is None or created is None:
        return None
    if any(type(n) is not int or not 0 <= n <= _MAX for n in (total, created, cached, output) if n is not None):
        return None
    # Codex already includes cache reads in input_tokens. Claude reports
    # fresh, written and read tokens separately; Gemini separates reads.
    if read != "cached_input_tokens":
        total += created + (cached or 0)
    if total > _MAX or (cached or 0) > total or not (total or output):
        return None
    if not isinstance(model, str) or not _MODEL.fullmatch(model) or _PRIVATE.search(model):
        model = ""
    return dict(ts=ts, model=model, input=total, cached=cached, output=output)


def _records(stream, markers):
    for line in stream:
        if not any(key in line for key in markers):
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict):
            yield event


def _codex(stream):
    records, legacy = {}, {}
    model = ""
    for event in _records(stream, (b'"token_usage_record"', b'"token_count"', b'"turn_context"')):
        kind, p = event.get("type"), event.get("payload")
        if not isinstance(p, dict):
            continue
        if kind == "turn_context":
            model = p.get("model")
            continue
        ts = _timestamp(event.get("timestamp"))
        if kind == "token_usage_record":
            row = _row(ts, p.get("model") or model, p.get("usage"))
            if row:
                rid = p.get("response_id")
                records[rid if isinstance(rid, str) and rid else len(records)] = row
        elif kind == "event_msg" and p.get("type") == "token_count":
            # Older rollouts only have snapshots. Rate-limit events can
            # repeat the same snapshot. Cumulative totals can include
            # unrelated turns before resume; count only the last request.
            info = p.get("info")
            if records or not isinstance(info, dict):
                continue
            row = _row(ts, model, info.get("last_token_usage"))
            if row:
                total = info.get("total_token_usage")
                fields = ("input_tokens", "output_tokens", "total_tokens")
                key = tuple(total.get(k) for k in fields) if isinstance(total, dict) else ()
                if not any(key) or any(type(n) is not int for n in key if n is not None):
                    key = (ts, row["input"], row["output"], row["cached"])
                legacy.setdefault(key, row)
    # The native per-response ledger is authoritative when present. Summing
    # both streams counts calls twice, and snapshots omit some compactions.
    return (records or legacy).values()


def _claude(stream):
    records = {}
    for event in _records(stream, (b'"usage"',)):
        message = event.get("message")
        if event.get("type") != "assistant" or not isinstance(message, dict):
            continue
        row = _row(_timestamp(event.get("timestamp")), message.get("model"), message.get("usage"),
                   read="cache_read_input_tokens", write="cache_creation_input_tokens")
        if row:
            # Several assistant blocks can share a single billed response.
            rid = event.get("requestId") or message.get("id")
            records[rid if isinstance(rid, str) and rid else len(records)] = row
    return records.values()


def _gemini(stream):
    records = {}
    for event in _records(stream, (b'"step_index"',)):
        index = event.get("step_index")
        if type(index) is not int or index < 0:
            continue
        # The native log can rewrite a step. Keep only its latest final state.
        records.pop(index, None)
        if event.get("status") != "DONE" or (event.get("type"), event.get("source")) not in (
                ("PLANNER_RESPONSE", "MODEL"), ("CHECKPOINT", "SYSTEM")):
            continue
        row = _row(_timestamp(event.get("created_at")), event.get("model"), event, read="cache_read_tokens")
        if row:
            records[index] = row
    return records.values()


def parse_usage(path: Path, agent: str) -> list[dict]:
    """Read a single log, retaining only counts, request times and model identifiers."""
    parser = {"codex": _codex, "codex_desktop": _codex, "claude": _claude, "agy": _gemini}.get(agent)
    if not parser:
        return []
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return []
        return sorted(parser(stream), key=lambda row: row["ts"])
