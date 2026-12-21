"""Codex picker metadata. Only model names, IDs, reasoning levels and Fast choices leave the node."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from functools import lru_cache
import json
import os
import re
import signal
import tomllib

from . import __version__
from .transcripts import codex_home


def signature() -> tuple:
    """Notice local catalog, configuration or sign-in changes without reading any credentials."""
    home, stamps = codex_home(), []
    for file in ("models_cache.json", "config.toml", "auth.json"):
        try:
            stamps.append((home / file).stat().st_mtime_ns)
        except OSError:
            stamps.append(None)
    return tuple(stamps)


async def _query(binary: str) -> tuple[list, dict]:
    """Run a short-lived stdio client. No threads, turns or listening sockets are opened."""
    proc = await asyncio.create_subprocess_exec(
        binary, "app-server", "--listen", "stdio://", stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=4 * 1024 * 1024,
        start_new_session=os.name == "posix")
    ident = 0

    async def call(method, params):
        nonlocal ident
        ident += 1
        request = {"method": method, "id": ident, "params": params}
        proc.stdin.write(json.dumps(request).encode() + b"\n")
        await proc.stdin.drain()
        while line := await proc.stdout.readline():
            response = json.loads(line)
            if response.get("id") == ident:
                return response.get("result") or {}
        raise EOFError

    try:
        async with asyncio.timeout(8):
            await call("initialize", {"clientInfo": {"name": "aihub", "title": "AIHub", "version": __version__}})
            proc.stdin.write(b'{"method":"initialized"}\n')
            models, params = [], {"includeHidden": False, "limit": 100}
            while True:
                page = await call("model/list", params)
                models.extend(page["data"])
                if not page.get("nextCursor"):
                    break
                params["cursor"] = page["nextCursor"]
            cfg = (await call("config/read", {"includeLayers": False})).get("config") or {}
            return models, cfg if isinstance(cfg, dict) else {}
    finally:
        # EOF normally closes the server. Bound cleanup even for npm launchers with inherited pipes.
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 0.5)
        except TimeoutError:
            with suppress(ProcessLookupError):
                if os.name == "posix":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            with suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), 1)


def _cached() -> tuple[list, dict]:
    """Older/offline CLIs may still have a useful local catalog. Only include picker-visible rows."""
    home = codex_home()
    try:
        records = json.loads((home / "models_cache.json").read_text(encoding="utf-8")).get("models")
    except (OSError, ValueError, AttributeError):
        return [], {}
    try:
        cfg = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    return [m for m in (records if isinstance(records, list) else [])
            if isinstance(m, dict) and m.get("visibility") == "list"], cfg


def _valid(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,79}", value))


def _supports_fast(row: dict) -> bool:
    """App-server uses camelCase, models_cache.json uses snake_case. Older CLIs only list speed tiers."""
    tiers = row.get("serviceTiers", row.get("service_tiers"))
    speeds = row.get("additionalSpeedTiers", row.get("additional_speed_tiers"))
    return (isinstance(tiers, list) and any(isinstance(t, dict) and t.get("id") == "priority" for t in tiers)
            or isinstance(speeds, list) and "fast" in speeds)


@lru_cache(maxsize=8)
def catalog(binary: str) -> dict:
    # Called in the node's hello worker. Rescan invalidates this cache after CLI/account changes.
    cached = False
    try:
        rows, cfg = asyncio.run(_query(binary))
    except (OSError, ValueError, EOFError, KeyError, TypeError, AttributeError, NotImplementedError):
        cached = True
        rows, cfg = _cached()
    labels, levels, recommended = {}, {}, {}
    fast_models, default_tiers = [], {}
    default = ""
    for row in rows:
        if not isinstance(row, dict) or row.get("hidden"):
            continue
        model = row.get("model") or row.get("id") or row.get("slug")
        if not _valid(model) or model in labels:
            continue
        name = row.get("displayName") or row.get("display_name")
        labels[model] = name if isinstance(name, str) and name.isprintable() and len(name) <= 100 else model
        if _supports_fast(row):
            fast_models.append(model)
            default_tiers[model] = row.get("defaultServiceTier", row.get("default_service_tier"))
        entries = row.get("supportedReasoningEfforts", row.get("supported_reasoning_levels"))
        if isinstance(entries, list):
            efforts = (e.get("reasoningEffort") or e.get("effort") for e in entries if isinstance(e, dict))
            levels[model] = list(dict.fromkeys(e for e in efforts if _valid(e)))
        effort = row.get("defaultReasoningEffort") or row.get("default_reasoning_level")
        if effort in levels.get(model, []):
            recommended[model] = effort
        if row.get("isDefault"):
            default = model
    if _valid(cfg.get("model")) and cfg["model"] in labels:
        default = cfg["model"]
    effort = cfg.get("model_reasoning_effort")
    tier = cfg.get("service_tier") or default_tiers.get(default)
    return {"catalog_cached": cached, "model_labels": labels, "efforts_by_model": levels, "recommended_efforts": recommended,
            "fast_models": fast_models, "default_fast": tier in ("priority", "fast"),
            "default_model": default, "default_effort": effort if _valid(effort) else ""}


def choices(binary: str, configured: dict) -> dict | None:
    data = catalog(binary)
    if not data["model_labels"]:
        return None  # no catalog available, use the legacy fallback
    models = [m for m in configured.get("models") or [] if _valid(m)] or list(data["model_labels"])
    levels = {m: data["efforts_by_model"][m] for m in models if m in data["efforts_by_model"]}
    efforts = [e for e in configured.get("efforts") or [] if _valid(e)]
    if efforts:
        levels = {m: [e for e in efforts if e in supported] for m, supported in levels.items()}
    else:
        efforts = list(dict.fromkeys(e for values in levels.values() for e in values))
    return {**data, "agent": "codex", "models": models, "efforts": efforts, "efforts_by_model": levels,
            "fast_models": [m for m in models if m in data["fast_models"]]}


def resolve(opts: dict, model: str, effort: str, defaults: dict | None = None) -> tuple[str, str]:
    """Reject invalid explicit pairs before any restart. Ignore stale saved preferences."""
    defaults = defaults or {}
    agent = opts.get("agent")
    levels = opts.get("efforts_by_model") or {}
    if agent in ("codex", "claude"):
        if any(v and not _valid(v) for v in (model, effort)):
            raise ValueError(f"Invalid {agent.capitalize()} model or reasoning effort.")
        # Display labels alone aren't a catalog. Legacy Claude presets allow custom model aliases.
        strict = levels if agent == "claude" else opts.get("model_labels")
        models = opts.get("models") or []
        if strict and model and model not in models:
            raise ValueError("This model is no longer available. Choose a model from the current list.")
        previous = defaults.get("model")
        if previous and (not _valid(previous) or (strict and previous not in models)):
            defaults = {}  # keep the saved preference in case the account switches back
    model = model or defaults.get("model") or ""
    if agent == "claude":
        # Claude has a separate default entry keyed by "". Only a native catalog is authoritative.
        allowed = levels.get(model, []) if levels else None
        if effort and allowed is not None and effort not in allowed:
            raise ValueError(f"{model or 'The default Claude model'} does not support {effort} effort.")
        saved = defaults.get("effort", "")
        return model, effort or (saved if _valid(saved) and (allowed is None or saved in allowed) else "")
    active = model or opts.get("default_model", "")
    allowed = levels.get(active)
    if allowed is not None:
        if effort and effort not in allowed:
            raise ValueError(f"{active} does not support {effort} reasoning. Choose another effort.")
        inherited = defaults.get("effort") or opts.get("default_effort")
        if not effort and inherited and inherited not in allowed:
            return model, opts.get("recommended_efforts", {}).get(active, "")
    return model, effort or defaults.get("effort", "")


def resolve_fast(opts: dict, model: str, fast: bool | None, defaults: dict | None = None) -> bool | None:
    """Resolve after model selection. Only explicitly selected, supported tiers override native CLI behavior."""
    defaults = defaults or {}
    if defaults.get("model") and defaults["model"] not in opts.get("models", []):
        defaults = {}
    active = model or defaults.get("model") or opts.get("default_model")
    supported = opts.get("agent") == "codex" and active in opts.get("fast_models", [])
    if fast is None:
        return defaults["fast"] if supported and type(defaults.get("fast")) is bool else None
    if type(fast) is not bool:
        raise ValueError("Fast must be a boolean or null.")
    if not supported:
        raise ValueError("Choose a Codex model that supports Fast.")
    return fast


def with_defaults(opts: dict, defaults: dict | None) -> dict:
    """Annotate launch controls, keeping the node's unmodified CLI defaults for Setup."""
    if opts.get("agent") == "claude" and defaults:
        model, effort = resolve(opts, "", "", defaults)
        return {**opts, "cli_default_model": "", "cli_default_effort": "",
                "default_model": model, "default_effort": effort}
    if not (opts.get("efforts_by_model") or opts.get("fast_models")) or not defaults:
        return opts
    if defaults.get("model") and defaults["model"] not in opts["models"]:
        return opts
    return {**opts, "cli_default_model": opts.get("default_model", ""),
            "cli_default_effort": opts.get("default_effort", ""),
            "cli_default_fast": opts.get("default_fast", False),
            "default_fast": defaults["fast"] if type(defaults.get("fast")) is bool else opts.get("default_fast", False),
            "default_model": defaults.get("model") or opts.get("default_model", ""),
            "default_effort": defaults.get("effort") or opts.get("default_effort", "")}
