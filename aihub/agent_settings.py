"""Model and reasoning-effort settings of terminal agents, read from the installed CLIs and their logs.

* choices(): what the web app offers when starting a member. Claude Code lists its model aliases and effort levels
  in `--help`; models actually used recently come from the agents' own logs. [options.<preset>] in node.toml
  replaces the discovered lists.
* current(): what a running session uses now, from the last log record that names it (Claude Code writes
  `model`/`effort` on its entries, Codex a `turn_context` record), so a switch made inside the agent shows up too.
"""
from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
from datetime import datetime
from functools import lru_cache
from pathlib import Path
import os

from . import transcripts

FALLBACK = {
    "claude": {"models": ["opus", "sonnet", "haiku"], "efforts": ["low", "medium", "high", "xhigh", "max"]},
    "codex": {"models": [], "efforts": ["low", "medium", "high"]},
    "gemini": {"models": ["gemini-2.5-pro", "gemini-2.5-flash"], "efforts": []},
}
_TAIL = 256 * 1024
# Agent CLIs a node may add as presets by itself (auto_presets): name -> how to install it, shown when missing.
KNOWN_AGENTS = {
    "claude": "npm install -g @anthropic-ai/claude-code",
    "codex": "npm install -g @openai/codex",
    "gemini": "npm install -g @google/gemini-cli",
    "opencode": "npm install -g opencode-ai",
    "aider": "python3 -m pip install aider-install && aider-install",
    "qwen": "npm install -g @qwen-code/qwen-code",
}


@lru_cache(maxsize=16)
def _help_text(command: str) -> str:
    """`<agent binary> --help` (only the preset's own binary; cached for the node's lifetime)."""
    try:
        argv = shlex.split(command)[:1] + ["--help"]
        return subprocess.run(argv, capture_output=True, text=True, timeout=10).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


def _from_help(agent: str, command: str) -> dict:
    text = " ".join(_help_text(command).split())
    found = {}
    if agent == "claude":
        if m := re.search(r"--model <model>.*?\(e\.g\.([^)]*)\)", text):
            found["models"] = re.findall(r"'([\w.-]+)'", m[1])
        if m := re.search(r"--effort <level>[^(]*\(([^)]*)\)", text):
            found["efforts"] = [e.strip() for e in m[1].split(",") if re.fullmatch(r"[\w-]+", e.strip())]
    return found


def _tail_records(path: Path):
    """Parsed JSON records from the end of a log, newest first."""
    try:
        with path.open("rb") as f:
            size = f.seek(0, 2)
            f.seek(max(0, size - _TAIL))
            lines = f.read().splitlines()[1 if size > _TAIL else 0:]
    except OSError:
        return
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            yield record


def _settings_of(record: dict, agent: str) -> dict:
    if agent == "claude":
        message = record.get("message") if isinstance(record.get("message"), dict) else {}
        model = message.get("model") if record.get("type") == "assistant" else None
        return {k: v for k, v in (("model", model), ("effort", record.get("effort")))
                if isinstance(v, str) and v and not v.startswith("<")}
    if agent == "codex" and record.get("type") == "turn_context" and isinstance(record.get("payload"), dict):
        payload = record["payload"]
        effort = payload.get("effort") or payload.get("reasoning_effort")
        return {k: v for k, v in (("model", payload.get("model")), ("effort", effort)) if isinstance(v, str) and v}
    return {}


def _record_time(record: dict) -> float:
    stamp = record.get("timestamp")
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() if isinstance(stamp, str) else 0.0
    except ValueError:
        return 0.0


def _current(path: str, agent: str, _signature: tuple) -> dict:
    found = {}
    for record in _tail_records(Path(path)):
        settings = _settings_of(record, agent)
        if settings and "settings_seen_at" not in found:
            found["settings_seen_at"] = _record_time(record)  # when the agent last reported its settings
        for key, value in settings.items():
            found.setdefault(key, value)
        if "model" in found and "effort" in found:
            break
    return found


_current_cached = lru_cache(maxsize=256)(_current)


def current(path: str | None, agent: str | None) -> dict:
    """{model, effort, settings_seen_at} from the session's newest log records (any may be missing)."""
    if not path or agent not in ("claude", "codex"):
        return {}
    try:
        stat = Path(path).stat()
    except OSError:
        return {}
    return dict(_current_cached(path, agent, (stat.st_mtime_ns, stat.st_size)))


def _recent_models(agent: str, limit: int = 30) -> list[str]:
    root = transcripts.claude_home() / "projects" if agent == "claude" else transcripts.codex_home() / "sessions"
    pattern = "*/*.jsonl" if agent == "claude" else "*/*/*/rollout-*.jsonl"
    try:
        logs = sorted(root.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    except OSError:
        return []
    seen = []
    for log in logs:
        model = current(str(log), agent).get("model")
        if model and model not in seen:
            seen.append(model)
    return seen


def choices(agent: str, command: str, configured: dict | None = None) -> dict:
    """{agent, models, efforts} to offer for a preset; models ordered aliases first, then recently used."""
    configured = configured or {}
    discovered = _from_help(agent, command)
    fallback = FALLBACK.get(agent, {"models": [], "efforts": []})
    models = list(configured.get("models") or [])
    if not models:
        models = discovered.get("models") or list(fallback["models"])
        models += [m for m in _recent_models(agent) if m not in models] if agent in ("claude", "codex") else []
    efforts = list(configured.get("efforts") or discovered.get("efforts") or fallback["efforts"])
    return {"agent": agent, "models": models, "efforts": efforts}


def user_path() -> str:
    """PATH as the user's terminal has it. The node runs as a service or background job, which never reads
    ~/.bashrc / ~/.zshrc, where nvm, npm prefixes, Volta, Bun etc. put agent CLIs (codex, claude, ...)."""
    import glob
    seen, parts = set(), []

    def add(entries):
        for entry in entries:
            if entry and entry not in seen and Path(entry).is_dir():
                seen.add(entry)
                parts.append(entry)

    shell = os.environ.get("SHELL") or ("/bin/zsh" if Path("/bin/zsh").exists() and os.uname().sysname == "Darwin"
                                         else "/bin/bash")
    try:  # interactive login shell: the same startup files a terminal reads
        out = subprocess.run([shell, "-lic", 'printf "AIHUB_PATH=%s" "$PATH"'], capture_output=True, text=True,
                             timeout=15, stdin=subprocess.DEVNULL)
        add(out.stdout.rpartition("AIHUB_PATH=")[2].strip().split(":"))
    except (OSError, subprocess.SubprocessError):
        pass
    add(os.environ.get("PATH", "").split(":"))
    home = str(Path.home())
    add(sorted(glob.glob(f"{home}/.nvm/versions/node/*/bin"), reverse=True))  # newest Node first
    add([f"{home}/.local/bin", f"{home}/.npm-global/bin", f"{home}/.volta/bin", f"{home}/.bun/bin",
         f"{home}/.cargo/bin", "/opt/homebrew/bin", "/usr/local/bin"])
    return ":".join(parts)


def _shell_command_v(agent: str) -> str:
    """What the user's interactive shell runs for `agent`: a path, or the target of an alias."""
    shell = os.environ.get("SHELL") or "/bin/bash"
    try:
        out = subprocess.run([shell, "-lic", f"command -v {shlex.quote(agent)}"], capture_output=True, text=True,
                             timeout=15, stdin=subprocess.DEVNULL).stdout.strip().splitlines()
    except (OSError, subprocess.SubprocessError):
        return ""
    line = out[-1] if out else ""
    if line.startswith("alias "):  # alias codex='/home/me/tools/codex-x86_64-unknown-linux-musl --flag'
        target = line.partition("=")[2].strip().strip("'\"")
        line = os.path.expanduser(shlex.split(target)[0]) if target else ""
    return line if line.startswith("/") and os.access(line, os.X_OK) else ""


def link_agents(bin_dir: Path) -> list[str]:
    """Make agent CLIs installed under another name (release downloads like codex-x86_64-unknown-linux-musl, or
    shell aliases) available as plain `codex`, `claude`, … by linking them into bin_dir (put first on PATH)."""
    import glob
    linked = []
    home = str(Path.home())
    dirs = os.environ.get("PATH", "").split(":") + [f"{home}/.local/bin", f"{home}/bin", f"{home}/.codex",
                                                    f"{home}/.codex/bin", f"{home}/Downloads"]
    for agent in KNOWN_AGENTS:
        if shutil.which(agent):
            continue
        target = _shell_command_v(agent)
        if not target:
            matches = [m for d in dirs if d for m in sorted(glob.glob(f"{d}/{agent}-*"))
                       if os.path.isfile(m) and os.access(m, os.X_OK) and not m.endswith((".tar.gz", ".zip", ".sha256"))]
            target = matches[0] if matches else ""
        if target:
            bin_dir.mkdir(parents=True, exist_ok=True)
            link = bin_dir / agent
            if link.is_symlink() or link.exists():
                link.unlink()
            link.symlink_to(target)
            linked.append(f"{agent} -> {target}")
    return linked


def installed_agents() -> list[dict]:
    """Known agent CLIs on PATH, with their version line."""
    found = []
    for agent in KNOWN_AGENTS:
        path = shutil.which(agent)
        if not path:
            continue
        try:
            out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10)
            version = (out.stdout or out.stderr).strip().splitlines()[0][:80] if (out.stdout or out.stderr).strip() else ""
        except (OSError, subprocess.SubprocessError):
            version = ""
        found.append({"agent": agent, "path": path, "version": version})
    return found


if __name__ == "__main__":  # the installer's summary: which agent CLIs this machine has
    os.environ["PATH"] = user_path()
    links = Path.home() / ".aihub" / "bin" / "agents"
    os.environ["PATH"] = f"{links}:{os.environ['PATH']}"
    for line in link_agents(links):
        print(f"  (linked {line})")
    found = installed_agents()
    for item in found:
        print(f"  \u2713 {item['agent']:<9} {item['version']}")
    if not found:
        print("  ! No agent CLI found. Install one in this system, e.g.:")
        for agent in ("claude", "codex"):
            print(f"      {KNOWN_AGENTS[agent]}")
        print("    then click Rescan on this machine's card in AIHub Setup.")


# ---- connecting agents to AIHub (MCP) --------------------------------------------------------------------------
# Each agent keeps its MCP servers in its own config; the node writes an "aihub" entry pointing at the hub's /mcp
# with this machine's own token. Only these known config locations are touched.
MCP_NAME = "aihub"


def _json_file(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _codex_config() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"


def mcp_url_of(agent: str) -> str:
    """The URL of the agent's 'aihub' MCP server, or ""."""
    home = Path.home()
    if agent == "claude":
        server = (_json_file(home / ".claude.json").get("mcpServers") or {}).get(MCP_NAME) or {}
        return server.get("url", "")
    if agent == "codex":
        import tomllib
        try:
            config = tomllib.loads(_codex_config().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        return ((config.get("mcp_servers") or {}).get(MCP_NAME) or {}).get("url", "")
    if agent == "gemini":
        server = (_json_file(home / ".gemini" / "settings.json").get("mcpServers") or {}).get(MCP_NAME) or {}
        return server.get("httpUrl", "")
    return ""


def signed_in(agent: str) -> bool | None:
    """Best guess whether the agent has credentials on this machine (None = cannot tell)."""
    home = Path.home()
    if agent == "claude":
        return ((home / ".claude" / ".credentials.json").exists() or "oauthAccount" in _json_file(home / ".claude.json")
                or bool(os.environ.get("ANTHROPIC_API_KEY")))
    if agent == "codex":
        return (_codex_config().parent / "auth.json").exists() or bool(os.environ.get("OPENAI_API_KEY"))
    if agent == "gemini":
        return (home / ".gemini" / "oauth_creds.json").exists() or bool(os.environ.get("GEMINI_API_KEY"))
    return None


def connect_mcp(agent: str, url: str, token: str) -> None:
    """Register AIHub as the agent's 'aihub' MCP server (user-wide), replacing an older entry."""
    header = f"Bearer {token}"
    if agent == "claude":
        claude = shutil.which("claude")
        if not claude:
            raise ValueError("claude is not on PATH")
        subprocess.run([claude, "mcp", "remove", "--scope", "user", MCP_NAME], capture_output=True, timeout=30)
        done = subprocess.run([claude, "mcp", "add", "--transport", "http", "--scope", "user", MCP_NAME, url,
                               "--header", f"Authorization: {header}"], capture_output=True, text=True, timeout=30)
        if done.returncode != 0:
            raise ValueError((done.stderr or done.stdout).strip()[:300] or "claude mcp add failed")
    elif agent == "codex":
        path = _codex_config()
        path.parent.mkdir(parents=True, exist_ok=True)
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        block = (f"[mcp_servers.{MCP_NAME}]\nurl = {json.dumps(url)}\n"
                 f"http_headers = {{ Authorization = {json.dumps(header)} }}\n")
        # Drop an existing [mcp_servers.aihub] table (up to the next table header) and append the new one.
        text = re.sub(rf"(?ms)^\[mcp_servers\.{MCP_NAME}\][^\[]*", "", text).rstrip()
        path.write_text((text + "\n\n" if text else "") + block, encoding="utf-8")
        os.chmod(path, 0o600)
    elif agent == "gemini":
        path = Path.home() / ".gemini" / "settings.json"
        data = _json_file(path)
        data.setdefault("mcpServers", {})[MCP_NAME] = {"httpUrl": url, "headers": {"Authorization": header}}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.chmod(path, 0o600)
    else:
        raise ValueError(f"AIHub cannot set up MCP for {agent}; add http {url} with header 'Authorization: {header[:7]}…' "
                         "in its own settings")


def agent_status(hub_mcp_url: str, presets: dict) -> list[dict]:
    """Per installed agent: version, presets using it, signed in, connected to this hub's MCP."""
    out = []
    for item in installed_agents():
        agent = item["agent"]
        url = mcp_url_of(agent)
        out.append({**item, "presets": sorted(p for p, cmd in presets.items()
                                              if os.path.basename(shlex.split(cmd)[0]) == agent),
                    "signed_in": signed_in(agent), "mcp": url == hub_mcp_url, "mcp_url": url,
                    "mcp_supported": agent in ("claude", "codex", "gemini")})
    return out
