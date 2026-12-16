"""Prove that two machines see the same shared folder.

One side writes a random challenge into `<mount>/.aihub-setup/<id>.challenge`, the other side copies it into
`<id>.reply`, and the first side reads the reply back. Only these generated files are ever touched.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

PROBE_TOKEN = re.compile(r"[0-9a-f]{32}")
SPACE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
PROPAGATION_TIMEOUT = 5.0  # SFTP mounts (Mountain Duck) show new files with a delay
ACTIONS = ("create", "respond", "check", "remove")


def probe_workspace(root: Path, probe_id: str, action: str, value: str | None = None) -> dict:
    if not isinstance(probe_id, str) or not PROBE_TOKEN.fullmatch(probe_id) or action not in ACTIONS:
        raise ValueError("Invalid workspace probe request.")
    folder = Path(root).expanduser().resolve(strict=True) / ".aihub-setup"
    challenge, reply = folder / f"{probe_id}.challenge", folder / f"{probe_id}.reply"
    if action == "create":
        if not isinstance(value, str) or not PROBE_TOKEN.fullmatch(value):
            raise ValueError("Invalid workspace probe challenge.")
        folder.mkdir(exist_ok=True)
        challenge.write_text(value, encoding="ascii")
    elif action == "respond":
        reply.write_text(_read_token(challenge), encoding="ascii")
    elif action == "check":
        return {"ok": True, "value": _read_token(reply)}
    else:
        challenge.unlink(missing_ok=True)
        reply.unlink(missing_ok=True)
    return {"ok": True}


def _read_token(path: Path) -> str:
    value = path.read_text(encoding="ascii", errors="replace")[:33]
    if not PROBE_TOKEN.fullmatch(value):
        raise ValueError("The workspace probe file contains an invalid challenge.")
    return value


async def async_probe_workspace(root: Path, probe_id: str, action: str, value: str | None = None) -> dict:
    """Like probe_workspace, but wait a little for the other side's file to appear."""
    deadline = asyncio.get_running_loop().time() + PROPAGATION_TIMEOUT
    while True:
        try:
            return await asyncio.to_thread(probe_workspace, root, probe_id, action, value)
        except FileNotFoundError:
            if action not in ("respond", "check") or asyncio.get_running_loop().time() > deadline:
                raise
            await asyncio.sleep(0.2)


# ---- finding the hub workspace on a machine ------------------------------------------------------------------
# The hub keeps a marker file (.aihub-workspace, containing its id) in the workspace root. A folder is the hub's
# workspace on this machine exactly when it contains that marker, wherever Mountain Duck / sshfs mounted it.
MARKER = ".aihub-workspace"


def is_workspace(path: Path, marker_id: str) -> bool:
    try:
        return marker_id in (Path(path) / MARKER).read_text(encoding="utf-8", errors="replace")[:200]
    except OSError:
        return False


def windows_to_wsl(path: str) -> str:
    """G:\\x or C:/Users/... -> /mnt/g/x (WSL's view of Windows drives); other paths unchanged."""
    m = re.fullmatch(r"([A-Za-z]):[\\/]?(.*)", path.strip())
    if not m:
        return path
    rest = m[2].replace("\\", "/").strip("/")
    return f"/mnt/{m[1].lower()}" + (f"/{rest}" if rest else "")


def _candidates(hint: str):
    """Likely mount points, most specific first: the hint and its children, then the usual mount locations."""
    import glob
    home = str(Path.home())
    pats = []
    if hint:
        pats += [hint, f"{hint}/*"]
    pats += [f"{home}/Mountain Duck/*", "/mnt/c/Users/*/Mountain Duck/*", "/Volumes/*", "/Volumes/*/*",
             "/mnt/*", "/mnt/*/*", "/media/*/*", f"{home}/*", f"{home}/*/*"]
    seen = set()
    for pat in pats:
        for found in sorted(glob.glob(pat)):
            if found not in seen:
                seen.add(found)
                yield found


def _windows_search(marker_id: str) -> str:
    """From WSL: look on the Windows side (drive letters, Mountain Duck folder) for the marker; WSL may not
    see network/virtual drives until they are mounted. Returns the Windows path, or ""."""
    import shutil
    import subprocess
    if not shutil.which("cmd.exe"):
        return ""
    script = ("@echo off & for %d in (D E F G H I J K L M N O P Q R S T U V W X Y Z) do "
              "@if exist %d:\\" + MARKER + " echo %d:\\ & "
              "for /d %f in (\"%USERPROFILE%\\Mountain Duck\\*\") do @if exist \"%f\\" + MARKER + "\" echo %f")
    try:
        out = subprocess.run(["cmd.exe", "/d", "/c", script], capture_output=True, text=True, timeout=20,
                             cwd="/mnt/c" if Path("/mnt/c").is_dir() else None).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    for line in out.splitlines():
        candidate = line.strip()
        if not candidate:
            continue
        try:
            check = subprocess.run(["cmd.exe", "/d", "/c", f'type "{candidate.rstrip(chr(92))}\\{MARKER}"'],
                                   capture_output=True, text=True, timeout=10,
                                   cwd="/mnt/c" if Path("/mnt/c").is_dir() else None).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        if marker_id in check:
            return candidate
    return ""


def find_workspace(marker_id: str, hint: str = "") -> dict:
    """{"path": where this machine sees the hub workspace, or "",
        "windows": a Windows path holding it that WSL cannot see yet (needs mounting), or ""}"""
    hint = windows_to_wsl(hint) if Path("/mnt/c").is_dir() else hint
    for candidate in _candidates(hint.rstrip("/")):
        try:
            if Path(candidate).is_dir() and is_workspace(Path(candidate), marker_id):
                return {"path": candidate, "windows": ""}
        except OSError:  # e.g. C:\DumpStack.log.tmp: Windows refuses even a stat
            continue
    return {"path": "", "windows": _windows_search(marker_id) if Path("/proc/sys/fs/binfmt_misc/WSLInterop").exists()
            or Path("/mnt/c/Windows").is_dir() else ""}


def wsl_mount_commands(windows_path: str) -> list[str]:
    """Shell lines that make a Windows folder/drive visible in WSL now and after reboots (needs sudo once)."""
    target = "/mnt/aihub"
    source = windows_path.rstrip("\\")
    source = source + "\\" if re.fullmatch(r"[A-Za-z]:", source) else source
    fstab = source.replace("\\", "\\134").replace(" ", "\\040")  # fstab's octal escapes (getmntent)
    return [f"sudo mkdir -p {target}",
            f"sudo mount -t drvfs '{source}' {target}",
            f"printf '%s\\n' '{fstab} {target} drvfs defaults,nofail 0 0' | sudo tee -a /etc/fstab >/dev/null"]


if __name__ == "__main__":  # used by the installer: python -m aihub.setup_probe find <marker id> [hint]
    import json
    import sys
    if len(sys.argv) >= 3 and sys.argv[1] == "find":
        result = find_workspace(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "")
        if result["windows"]:
            result["mount"] = wsl_mount_commands(result["windows"])
        print(json.dumps(result))
