"""Connecting a new machine without an agent's help: find it, install the node on it, give it its own token.

1. scan()     ping every address of the hub's private subnet and say which ones already run a node
2. Pairings   a one-time code bound to the chosen IP (10 minutes). The machine fetches /install/<code>, a shell
              script that installs the node from the hub itself (/install/<code>/aihub.tar.gz), writes node.toml with
              a token issued for this machine only, and sets up autostart. Paste the command, or let the hub run it
              over SSH (ssh_install).
3. NodeTokens per-machine tokens in a private file next to hub.toml; a node token works only for /ws/node (as that
              node's name) and for downloading attachments, and can be revoked on the Setup page.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import ipaddress
import json
import os
import re
import secrets
import shlex
import shutil
import stat
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

PAIR_SECONDS = 600
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}")
PLATFORMS = {"linux": "Linux", "macos": "macOS", "wsl": "Windows (WSL)"}
PACKAGE_ROOT = Path(__file__).resolve().parent.parent  # the repo / install the hub runs from


class NodeTokens:
    """{token: {name, ip, created}} in a 0600 JSON file outside the workspace."""

    def __init__(self, path: Path | None):
        self.path = path
        self.items: dict[str, dict] = {}
        if path and path.exists():
            try:
                self.items = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                self.items = {}

    def _save(self) -> None:
        if not self.path:
            return
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, indent=1), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def issue(self, name: str, ip: str) -> str:
        self.revoke(name)  # one token per node name
        token = "node_" + secrets.token_urlsafe(24)
        self.items[token] = {"name": name, "ip": ip, "created": int(time.time())}
        self._save()
        return token

    def name_for(self, token: str) -> str | None:
        item = self.items.get(token)
        return item["name"] if item else None

    def revoke(self, name: str) -> bool:
        stale = [t for t, item in self.items.items() if item["name"] == name]
        for t in stale:
            del self.items[t]
        if stale:
            self._save()
        return bool(stale)

    def names(self) -> dict[str, dict]:
        return {item["name"]: {"ip": item["ip"], "created": item["created"]} for item in self.items.values()}


@dataclass
class Pairing:
    code: str
    ip: str
    name: str
    platform: str
    workspace: str
    expires: float
    token: str = ""
    fetched: float = 0          # when the machine downloaded the install script
    packaged: float = 0         # when it downloaded the package
    ssh: dict = field(default_factory=dict)   # {"state": running|done|failed, "log": "..."}
    update: str = ""            # updating an existing node: the code version it must come back with

    def public(self) -> dict:
        return {"code": self.code, "ip": self.ip, "name": self.name, "platform": self.platform,
                "workspace": self.workspace, "expires": self.expires, "fetched": bool(self.fetched),
                "packaged": bool(self.packaged), "ssh": self.ssh or None, "update": bool(self.update)}


def validate_pairing(ip: str, name: str, platform: str, workspace: str) -> None:
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        raise ValueError("Choose a valid IP address.") from None
    if not address.is_private:
        raise ValueError("Only machines on your private network can be connected.")
    if not NAME_RE.fullmatch(name or ""):
        raise ValueError("Use 1-40 letters, digits, '-', '_' or '.' for the machine name.")
    if platform not in PLATFORMS:
        raise ValueError("Choose Linux, macOS or Windows (WSL).")
    if workspace and ("\n" in workspace or "'" in workspace or len(workspace) > 500):
        raise ValueError("Enter the workspace mount as a plain path.")


def subnet_of(listen_host: str) -> ipaddress.IPv4Network | None:
    """The /24 around the hub's listen address, if that is a private IPv4 address."""
    try:
        address = ipaddress.ip_address(listen_host)
    except ValueError:
        return None
    if address.version != 4 or not address.is_private or address.is_loopback:
        return None
    return ipaddress.ip_network(f"{address}/24", strict=False)


async def _ping(ip: str) -> bool:
    proc = await asyncio.create_subprocess_exec("ping", "-c", "1", "-W", "1", ip,
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    return await proc.wait() == 0


async def _port_open(ip: str, port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), 1.0)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    return True


async def scan(network: ipaddress.IPv4Network, hub_ip: str) -> list[dict]:
    """Reachable addresses in the subnet, with whether they accept SSH (for 'Install over SSH')."""
    limit = asyncio.Semaphore(64)

    async def probe(ip: str):
        async with limit:
            if ip != hub_ip and not await _ping(ip):
                return None
            return {"ip": ip, "hub": ip == hub_ip, "ssh": ip != hub_ip and await _port_open(ip, 22)}

    found = await asyncio.gather(*(probe(str(h)) for h in network.hosts()))
    return [f for f in found if f]


def code_version(package_dir: Path | None = None) -> str:
    """A short hash of the aihub Python code: the hub (from the files it would ship) and each node (from its
    installed copy) compute the same value when they run the same code, so Setup can flag outdated nodes."""
    root = Path(package_dir or Path(__file__).resolve().parent)
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" not in path.parts:
            digest.update(path.relative_to(root).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()[:12]


def install_package(data: bytes, package_dir: Path, version: str) -> None:
    """Replace an installed aihub package (site-packages/aihub) with the one in `data` (package()'s tar.gz).
    The new code is unpacked beside it and must hash to `version` before it is swapped in, so a broken or
    unexpected download never replaces working code."""
    package_dir = Path(package_dir)
    staging = Path(tempfile.mkdtemp(prefix=".aihub-update-", dir=package_dir.parent))
    old = package_dir.with_name(".aihub-old")
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            members = [m for m in tar.getmembers() if m.name.startswith("aihub/aihub/")]
            for m in members:
                if not (m.isfile() or m.isdir()) or ".." in Path(m.name).parts:
                    raise ValueError(f"unexpected entry in the update: {m.name}")
                m.name = m.name[len("aihub/"):]
            tar.extractall(staging, members=members)
        new = staging / "aihub"
        if code_version(new) != version:
            raise ValueError("the downloaded update does not match the hub's version")
        shutil.rmtree(old, ignore_errors=True)
        os.rename(package_dir, old)
        os.rename(new, package_dir)
        shutil.rmtree(old, ignore_errors=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def platform_of(hello: dict) -> str:
    """The installer platform (wsl | linux | macos) of a connected node."""
    if hello.get("os") == "macos":
        return "macos"
    return "wsl" if re.search(r"microsoft|wsl", str(hello.get("platform", "")), re.I) else "linux"


def package() -> bytes:
    """aihub as a pip-installable tar.gz (pyproject + the aihub package, without caches). Without web/: only the hub
    serves the web app, so a node update stays around 150 KB."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        tar.add(PACKAGE_ROOT / "pyproject.toml", arcname="aihub/pyproject.toml")
        for path in sorted((PACKAGE_ROOT / "aihub").rglob("*")):
            rel = path.relative_to(PACKAGE_ROOT / "aihub")
            if path.is_file() and rel.parts[0] != "web" and "__pycache__" not in path.parts and not path.name.endswith(".pyc"):
                tar.add(path, arcname="aihub/" + path.relative_to(PACKAGE_ROOT).as_posix())
    return buf.getvalue()


# ---- everything the installer downloads comes from the hub ---------------------------------------
# Machines may not reach GitHub / PyPI reliably (firewalls, flaky HTTP/2), but they always reach the hub over the
# VPN. The hub fetches uv, Python and the wheels once, caches them, and serves them under /install/<code>/.
TARGETS = {  # uv / python-build-standalone target -> pip platform tags for the wheels
    "x86_64-unknown-linux-gnu": ["manylinux_2_17_x86_64", "manylinux2014_x86_64"],
    "aarch64-unknown-linux-gnu": ["manylinux_2_17_aarch64", "manylinux2014_aarch64"],
    "aarch64-apple-darwin": ["macosx_11_0_arm64"],
    "x86_64-apple-darwin": ["macosx_10_13_x86_64", "macosx_10_9_x86_64"],
}
PYTHON_VERSION = "3.12"
UV_URL = "https://github.com/astral-sh/uv/releases/latest/download/uv-{target}.tar.gz"
PYTHON_URL = "https://github.com/astral-sh/python-build-standalone/releases/download/{tag}/{file}"
PYTHON_TAG = re.compile(r"[0-9]{8}")
PYTHON_FILE = re.compile(r"cpython-[0-9.]+(\+[0-9]{8})?-[A-Za-z0-9_]+-[A-Za-z0-9_.-]+\.tar\.(gz|zst)")


REFRESH_SECONDS = 7 * 86400  # uv and the wheels are re-fetched weekly; Python builds never change under one name


def _fresh(path: Path, max_age: float | None) -> bool:
    return path.exists() and (max_age is None or time.time() - path.stat().st_mtime < max_age)


def _download(url: str, dest: Path, attempts: int = 4, max_age: float | None = None) -> Path:
    """Fetch url into dest (atomically), retrying. A cached copy is reused while fresh, and also when a refresh
    fails, so an outage upstream never breaks installs that the cache can still serve."""
    import urllib.request
    if _fresh(dest, max_age):
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    for attempt in range(attempts):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "aihub-hub"})  # some mirrors refuse urllib's
            with urllib.request.urlopen(request, timeout=60) as response, tmp.open("wb") as out:
                while chunk := response.read(1 << 20):
                    out.write(chunk)
            os.replace(tmp, dest)
            return dest
        except OSError:
            tmp.unlink(missing_ok=True)
            if attempt == attempts - 1:
                if dest.exists():
                    return dest  # stale but working
                raise
            time.sleep(2 * (attempt + 1))
    return dest


class Bootstrap:
    """Cache of the installer's downloads (default ~/.cache/aihub/bootstrap)."""

    def __init__(self, root: Path | None = None):
        self.root = root or Path.home() / ".cache" / "aihub" / "bootstrap"
        self._locks: dict[str, asyncio.Lock] = {}

    async def _once(self, key: str, fn, *args):
        async with self._locks.setdefault(key, asyncio.Lock()):
            return await asyncio.to_thread(fn, *args)

    async def uv(self, target: str) -> Path:
        if target not in TARGETS:
            raise FileNotFoundError(target)
        return await self._once("uv-" + target, _download, UV_URL.format(target=target),
                                self.root / "uv" / f"uv-{target}.tar.gz", 4, REFRESH_SECONDS)

    async def python(self, tag: str, file: str) -> Path:
        if not PYTHON_TAG.fullmatch(tag) or not PYTHON_FILE.fullmatch(file):
            raise FileNotFoundError(file)
        return await self._once(f"py-{tag}-{file}", _download, PYTHON_URL.format(tag=tag, file=file),
                                self.root / "python" / tag / file)

    def _wheels(self, target: str) -> Path:
        import subprocess
        import sys
        folder = self.root / "wheels" / target
        if _fresh(folder / ".done", REFRESH_SECONDS):
            return folder
        # Build the new set next to the old one and swap, so a failed refresh keeps the working set.
        fresh = self.root / "wheels" / f".{target}.new"
        shutil.rmtree(fresh, ignore_errors=True)
        fresh.mkdir(parents=True)
        platforms = [arg for tag in TARGETS[target] for arg in ("--platform", tag)]
        abi = "cp" + PYTHON_VERSION.replace(".", "")
        try:
            subprocess.run([sys.executable, "-m", "pip", "download", "-q", "aiohttp>=3.9", "setuptools>=68",
                            "typing-extensions>=4.4",  # conditional deps: markers are judged on the hub's Python
                            "--only-binary=:all:", *platforms, "--python-version", PYTHON_VERSION, "--implementation",
                            "cp", "--abi", abi, "--abi", "abi3", "--abi", "none", "-d", str(fresh)],
                           timeout=600, capture_output=True)
        except subprocess.SubprocessError:
            pass  # handled below: no aiohttp wheel means the download failed
        if not any(fresh.glob("aiohttp-*.whl")):
            shutil.rmtree(fresh, ignore_errors=True)
            if (folder / ".done").exists():
                return folder  # stale but working
            raise OSError(f"could not download the packages for {target}")
        (fresh / ".done").touch()
        old = self.root / "wheels" / f".{target}.old"
        shutil.rmtree(old, ignore_errors=True)
        if folder.exists():
            folder.rename(old)
        fresh.rename(folder)
        shutil.rmtree(old, ignore_errors=True)
        return folder

    async def wheels(self, target: str) -> Path:
        if target not in TARGETS:
            raise FileNotFoundError(target)
        return await self._once("wheels-" + target, self._wheels, target)

    async def rclone(self, target: str) -> Path:
        """The official rclone zip for a platform (nodes unpack it; the hub also unpacks its own for tests)."""
        if target not in RCLONE_TARGETS:
            raise FileNotFoundError(target)
        await self._once("rclone-" + target, _rclone, self.root, target)
        return self.root / "rclone" / f"rclone-{target}.zip"

    async def prepare(self, targets: list[str]) -> None:
        """Warm the cache when a link is created, so the install is fast and problems show early."""
        for target in targets:
            try:
                await asyncio.gather(self.uv(target), self.wheels(target))
            except Exception as error:  # reported again when the machine asks for the file
                import logging
                logging.getLogger("aihub.provision").warning("could not prepare %s: %s", target, error)


RCLONE_URL = "https://downloads.rclone.org/rclone-current-{target}.zip"
RCLONE_TARGETS = ("linux-amd64", "linux-arm64", "osx-amd64", "osx-arm64", "windows-amd64")


def _rclone(root: Path, target: str) -> Path:
    """The rclone binary for a platform, unpacked from the official zip (refreshed weekly like uv)."""
    import zipfile
    folder = root / "rclone"
    archive = _download(RCLONE_URL.format(target=target), folder / f"rclone-{target}.zip", 4, REFRESH_SECONDS)
    name = "rclone.exe" if target.startswith("windows") else "rclone"
    binary = folder / target / name
    if not binary.exists() or binary.stat().st_mtime < archive.stat().st_mtime:
        binary.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive) as z:
            member = next(m for m in z.namelist() if m.endswith("/" + name))
            tmp = binary.with_suffix(".tmp")
            tmp.write_bytes(z.read(member))
            tmp.chmod(0o755)
            os.replace(tmp, binary)
    return binary


def likely_targets(platform: str) -> list[str]:
    return ["x86_64-unknown-linux-gnu"] if platform in ("wsl", "linux") else ["aarch64-apple-darwin"]


def install_command(hub_url: str, pairing: Pairing) -> str:
    url = f"{hub_url}/install/{pairing.code}"
    if pairing.platform == "wsl":  # run from PowerShell; the node lives in WSL (tmux, terminal agents)
        return f'wsl bash -lc "curl -fsSL {url} | sh"'
    return f"curl -fsSL {url} | sh"


def install_script(hub_url: str, pairing: Pairing, workspace_id: str = "") -> str:
    """POSIX sh: install the node into ~/.aihub, find the shared workspace, configure it, start it now and at login,
    and end with a summary of what is left to do."""
    q = shlex.quote
    return f"""#!/bin/sh
# AIHub node installer for {pairing.name} ({pairing.ip}). One-time link; expires in a few minutes.
set -e
HUB={q(hub_url)}
CODE={q(pairing.code)}
NAME={q(pairing.name)}
DIR="$HOME/.aihub"
say() {{ printf '\\033[1m%s\\033[0m\\n' "$*"; }}
fail() {{ printf '\\033[31m%s\\033[0m\\n' "$*" >&2; exit 1; }}

command -v tmux >/dev/null 2>&1 || say "Note: tmux is not installed; terminal agents need it (Ubuntu/WSL: sudo apt install tmux, macOS: brew install tmux)."

case "$(uname -s)-$(uname -m)" in
  Linux-x86_64) TARGET=x86_64-unknown-linux-gnu ;;
  Linux-aarch64|Linux-arm64) TARGET=aarch64-unknown-linux-gnu ;;
  Darwin-arm64) TARGET=aarch64-apple-darwin ;;
  Darwin-x86_64) TARGET=x86_64-apple-darwin ;;
  *) fail "This system ($(uname -s) $(uname -m)) is not supported by the installer." ;;
esac

# Everything comes from the hub (it caches uv, Python and the packages): HTTP/1.1, retries, and resume after a
# dropped connection. Each download shows a progress bar; uv shows its own for Python and the packages.
RETRY="--retry 6 --retry-delay 2 --connect-timeout 15"
curl --help all 2>/dev/null | grep -q -- "--retry-all-errors" && RETRY="$RETRY --retry-all-errors"
BAR="--progress-bar"
[ -t 2 ] || BAR="-sS"  # no terminal (e.g. SSH install log): no bar, errors only
step() {{ printf '\033[1m[%s/6] %s\033[0m\n' "$1" "$2"; }}
fetch() {{  # fetch URL FILE
  rm -f "$2"
  curl -fL --http1.1 $RETRY $BAR -C - -o "$2" "$1" \
    || fail "Could not download $1 from the hub. Check the VPN and run the command again."
}}

detach() {{  # start a program that outlives this terminal (setsid -f forks it out of the session)
  if command -v setsid >/dev/null 2>&1; then setsid -f "$@" >>"$DIR/node.log" 2>&1 </dev/null
  else nohup "$@" >>"$DIR/node.log" 2>&1 </dev/null & fi
}}

say "Installing the AIHub node for $NAME into $DIR"
mkdir -p "$DIR/bin"
step 1 "Downloading the AIHub node"
fetch "$HUB/install/$CODE/aihub.tar.gz" "$DIR/aihub.tar.gz"
rm -rf "$DIR/src" && mkdir -p "$DIR/src" && tar -xzf "$DIR/aihub.tar.gz" -C "$DIR/src"
# Updating or reinstalling: uv, Python, the environment and the packages already here are reused, so only the
# node's own code (about 150 KB) is downloaded again.
UV="$DIR/bin/uv"
if "$UV" --version >/dev/null 2>&1; then
  step 2 "uv (Python environment manager): already installed"
else
  step 2 "Downloading uv (Python environment manager)"
  fetch "$HUB/install/$CODE/uv/$TARGET" "$DIR/uv.tar.gz"
  tar -xzf "$DIR/uv.tar.gz" -C "$DIR/bin" --strip-components=1
  rm -f "$DIR/uv.tar.gz"
fi

# A private Python {PYTHON_VERSION} (uv downloads it through the hub's mirror) and the node's packages from the hub.
export UV_PYTHON_INSTALL_MIRROR="$HUB/install/$CODE/python" UV_PYTHON_INSTALL_DIR="$DIR/python"
export UV_CACHE_DIR="$DIR/cache" UV_HTTP_TIMEOUT=300 UV_HTTP_RETRIES=6
if "$DIR/venv/bin/python" -c 'import sys; sys.exit(sys.version_info[:2] != ({PYTHON_VERSION.replace(".", ", ")}))' 2>/dev/null; then
  step 3 "Python {PYTHON_VERSION}: already installed"
else
  step 3 "Python {PYTHON_VERSION} (about 30 MB the first time)"
  rm -rf "$DIR/venv"
  "$UV" python install {PYTHON_VERSION} \
    || fail "Could not download Python. Run the command again; if it repeats, send the output above."
  "$UV" venv -q --python {PYTHON_VERSION} --python-preference only-managed "$DIR/venv" \
    || fail "Could not create the Python environment. Run the command again; if it repeats, send the output above."
fi
step 4 "Installing the node's packages"
# Dependencies already installed (or in uv's cache) are not downloaded again; the node itself is always replaced.
"$UV" pip install --python "$DIR/venv/bin/python" --no-index --find-links "$HUB/install/$CODE/wheels/$TARGET/" \
  --reinstall-package aihub "$DIR/src/aihub" || fail "Could not install the AIHub node packages. Run the command again."
[ -x "$DIR/venv/bin/aihub" ] || fail "The installation did not finish. Run the command again; if it repeats, send the output above."

step 5 "Finding the shared workspace"
# The hub's workspace holds a marker file; look for it at the given path (Windows paths work in WSL), its
# subfolders and the usual mount places (Mountain Duck, /mnt, /Volumes).
PYV="$DIR/venv/bin/python"
FOUND=$("$PYV" -m aihub.setup_probe find {q(workspace_id)} {q(pairing.workspace)} 2>/dev/null || echo '{{}}')
field() {{ printf '%s' "$FOUND" | "$PYV" -c 'import json,sys; d=json.load(sys.stdin); v=d.get(sys.argv[1], ""); print(chr(10).join(v) if isinstance(v, list) else v)' "$1"; }}
WS=$(field path)
WS_NOTE=""
if [ -n "$WS" ]; then
  say "  Found it: $WS"
elif [ -n "$(field windows)" ]; then
  WS_NOTE="The workspace is at $(field windows) on Windows, but WSL cannot see it yet. Run once:
$(field mount)
then click Find it on this machine's card in AIHub Setup."
  say "  It is on the Windows side ($(field windows)); WSL needs a mount (see the summary)."
else
  WS_NOTE="The shared workspace was not found on this machine. Mount it with Mountain Duck (SFTP {hub_url.split('//')[-1].split(':')[0]}, folder of the hub workspace), then click Find it on this machine's card in AIHub Setup."
  say "  Not found (see the summary)."
fi

step 6 "Configuring and starting the node"
CONF="${{XDG_CONFIG_HOME:-$HOME/.config}}/aihub"
mkdir -p "$CONF"
umask 077
if [ -f "$CONF/node.toml" ] && grep -q '^name = "{pairing.name}"' "$CONF/node.toml"; then
  # Updating (or reinstalling) this node: keep its presets and options, replace only hub, token and a found workspace.
  "$PYV" - "$CONF/node.toml" {q(hub_url)} {q(pairing.token)} "$WS" <<'PY'
import json, re, sys
path, hub, token, ws = sys.argv[1:5]
text = open(path, encoding="utf-8").read()
for key, value in (("hub", hub), ("token", token)) + ((("workspace", ws),) if ws else ()):
    line = f"{{key}} = {{json.dumps(value)}}"
    pattern = re.compile(rf"^{{key}}\\s*=.*$", re.M)
    text = pattern.sub(lambda m: line, text, count=1) if pattern.search(text) else line + "\\n" + text
open(path, "w", encoding="utf-8").write(text)
PY
  say "  Kept the existing node.toml (presets and options); updated its hub, token and workspace."
else
  cat > "$CONF/node.toml" <<'TOML'
# Written by the AIHub installer. See `aihub init node` for every option.
name = "{pairing.name}"
hub = "{hub_url}"
token = "{pairing.token}"
TOML
  "$PYV" -c 'import json,sys; print("workspace = " + json.dumps(sys.argv[1]))' "$WS" >> "$CONF/node.toml"
  cat >> "$CONF/node.toml" <<'TOML'
auto_presets = true   # add the agent CLIs found on PATH (claude, codex, gemini, ...) as presets

[presets]
TOML
fi

if [ -n "$AIHUB_NO_AUTOSTART" ]; then
  detach "$DIR/venv/bin/aihub" node
  say "Started in the background (AIHUB_NO_AUTOSTART: no login autostart)."
elif [ "$(uname)" = "Darwin" ]; then
  PLIST="$HOME/Library/LaunchAgents/com.aihub.node.plist"
  mkdir -p "$HOME/Library/LaunchAgents"
  cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.aihub.node</string>
  <key>ProgramArguments</key><array><string>$DIR/venv/bin/aihub</string><string>node</string></array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>$PATH</string></dict>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
  <key>StandardErrorPath</key><string>$DIR/node.log</string>
</dict></plist>
PLIST
  launchctl unload "$PLIST" 2>/dev/null || true
  launchctl load "$PLIST"
  say "Started; it starts again at login (launchd)."
elif grep -qi microsoft /proc/version 2>/dev/null && command -v wslpath >/dev/null 2>&1 && command -v cmd.exe >/dev/null 2>&1; then
  # WSL stops soon after its last Windows-side process exits, so start the node from Windows: a hidden launcher in
  # the user's Startup folder (no admin needed) that runs it at login, and the same launcher right now.
  APPDATA_WIN=$(cd /mnt/c 2>/dev/null; cmd.exe /c "echo %APPDATA%" 2>/dev/null | tr -d '\\r')
  STARTUP="$(wslpath -u "$APPDATA_WIN")/Microsoft/Windows/Start Menu/Programs/Startup"
  [ -d "$STARTUP" ] || fail "Could not find the Windows Startup folder ($STARTUP)."
  pkill -f "$DIR/venv/bin/aihub node" 2>/dev/null || true
  cat > "$STARTUP/aihub-node.vbs" <<VBS
' AIHub node in WSL ($WSL_DISTRO_NAME): started hidden at Windows login. Delete this file to stop autostart.
CreateObject(\"WScript.Shell\").Run \"wsl.exe -d $WSL_DISTRO_NAME --cd ~ --exec sh -c \"\"exec $DIR/venv/bin/aihub node >> $DIR/node.log 2>&1\"\"\", 0, False
VBS
  wscript.exe "$(wslpath -w "$STARTUP/aihub-node.vbs")"
  say "Started; it starts again when you log in to Windows (Startup folder: aihub-node.vbs)."
elif command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
  UNIT="${{XDG_CONFIG_HOME:-$HOME/.config}}/systemd/user/aihub-node.service"
  mkdir -p "$(dirname "$UNIT")"
  cat > "$UNIT" <<UNIT
[Unit]
Description=AIHub node
After=network-online.target
[Service]
ExecStart=$DIR/venv/bin/aihub node
Environment=PATH=$PATH
Environment=PYTHONUNBUFFERED=1
KillMode=process
Restart=always
RestartSec=3
[Install]
WantedBy=default.target
UNIT
  systemctl --user daemon-reload
  systemctl --user enable --now aihub-node >/dev/null
  systemctl --user restart aihub-node
  loginctl enable-linger "$USER" 2>/dev/null || true
  say "Started; it starts again at boot (systemd --user)."
else
  pkill -f "$DIR/venv/bin/aihub node" 2>/dev/null || true
  detach "$DIR/venv/bin/aihub" node
  say "Started in the background. No systemd here, so start it again after a reboot: $DIR/venv/bin/aihub node"
fi
printf '\n\033[1mSummary for %s\033[0m\n' "$NAME"
printf '  ✓ node installed and running\n'
if [ -n "$WS" ]; then printf '  ✓ shared workspace: %s\n' "$WS"; else printf '  ! %s\n' "$WS_NOTE"; fi
command -v tmux >/dev/null 2>&1 || printf '  ! tmux is missing; agents run in tmux. Install: sudo apt install tmux (macOS: brew install tmux)\n'
"$PYV" -m aihub.agent_settings || true
say "Done. Go back to AIHub: the checks finish there."
"""


async def ssh_install(ip: str, user: str, port: int, password: str, command: str, log: dict) -> None:
    """Run the install command on the machine over SSH (key auth, or the given password via SSH_ASKPASS)."""
    env = dict(os.environ)
    askpass = None
    if password:
        fd, askpass = tempfile.mkstemp(prefix="aihub-askpass-")
        with os.fdopen(fd, "w") as f:
            f.write('#!/bin/sh\nprintf "%s\\n" "$AIHUB_SSH_PASSWORD"\n')
        os.chmod(askpass, stat.S_IRWXU)
        env.update(SSH_ASKPASS=askpass, SSH_ASKPASS_REQUIRE="force", AIHUB_SSH_PASSWORD=password, DISPLAY=":0")
    argv = ["ssh", "-p", str(port), "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10",
            "-o", "NumberOfPasswordPrompts=1", "-o", f"BatchMode={'no' if password else 'yes'}", f"{user}@{ip}", command]
    log.update(state="running", log="")
    try:
        proc = await asyncio.create_subprocess_exec(*argv, env=env, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        async def pump():
            async for line in proc.stdout:
                log["log"] = (log["log"] + re.sub(r"\x1b\[[0-9;]*m", "", line.decode(errors="replace")))[-8000:]
        await asyncio.wait_for(asyncio.gather(pump(), proc.wait()), 900)
        log["state"] = "done" if proc.returncode == 0 else "failed"
    except (OSError, asyncio.TimeoutError) as error:
        log.update(state="failed", log=log.get("log", "") + f"\n{error}")
    finally:
        if askpass:
            os.unlink(askpass)


def new_pairing(ip: str, name: str, platform: str, workspace: str, update: str = "") -> Pairing:
    validate_pairing(ip, name, platform, workspace)
    return Pairing(secrets.token_urlsafe(12), ip, name, platform, workspace.strip(), time.time() + PAIR_SECONDS,
                   update=update)
