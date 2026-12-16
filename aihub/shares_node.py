"""Shared spaces on a node: share a folder of this machine and mount other machines' spaces, as the hub asks.

Sharing runs `rclone serve webdav` on the machine's VPN address (on WSL: the Windows rclone.exe, because WSL's own
network does not accept connections from other machines, and Windows reads its own folders faster anyway).
Mounting runs `rclone mount` (Linux/WSL, FUSE) or `rclone nfsmount` (macOS, no driver needed) at ~/aihub-spaces/<space>.
rclone comes from the hub. The node only runs rclone, with arguments built here; the hub sends data, not commands.
"""
from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

AIHUB_DIR = Path.home() / ".aihub"
RUN = AIHUB_DIR / "run"
MOUNT_ROOT = Path.home() / "aihub-spaces"  # not ~/aihub: that is often a checkout of AIHub itself
SPACE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
FUSE_HELP = "FUSE is missing on this machine. Run once there: sudo apt install fuse3"
SYNC_INTERVAL = 10  # seconds between two-way syncs (rclone bisync) of a synced space


def is_wsl() -> bool:
    return Path("/proc/sys/fs/binfmt_misc/WSLInterop").exists() or "microsoft" in platform.release().lower()


def local_target() -> str:
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "amd64"
    return ("osx" if sys.platform == "darwin" else "linux") + "-" + arch


def _run(argv: list[str], timeout: float = 20, **kw) -> str:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, **kw).stdout.strip()


def windows_path(path: str) -> str:
    """WSL path -> the path Windows uses for it (/mnt/d/x -> D:\\x, /home/u -> \\\\wsl.localhost\\<distro>\\home\\u)."""
    return _run(["wslpath", "-w", path])


def _windows_home() -> Path:
    """%LOCALAPPDATA%\\AIHub, seen from WSL."""
    local = _run(["cmd.exe", "/d", "/c", "echo %LOCALAPPDATA%"], cwd="/mnt/c")
    return Path(_run(["wslpath", "-u", local])) / "AIHub"


def _unzip_rclone(archive: Path, dest: Path) -> None:
    import zipfile
    with zipfile.ZipFile(archive) as z:
        member = next(m for m in z.namelist() if m.endswith("/" + dest.name))
        tmp = dest.with_name(dest.name + ".part")
        tmp.write_bytes(z.read(member))
    tmp.chmod(0o755)
    os.replace(tmp, dest)
    archive.unlink(missing_ok=True)


def _tail(path: Path, lines: int = 6) -> str:
    try:
        return "\n".join(path.read_text(errors="replace").strip().splitlines()[-lines:])
    except OSError:
        return ""


async def _listening(host: str, port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 2)
        writer.close()
        return True
    except (OSError, asyncio.TimeoutError):
        return False


def _mounted(path: Path) -> bool:
    """In the mount table (also when the FUSE process died and the mount point is broken)."""
    try:
        table = Path("/proc/mounts").read_text() if Path("/proc/mounts").exists() else _run(["mount"])
    except (OSError, subprocess.SubprocessError):
        return False
    target = str(path).replace(" ", "\\040")  # /proc/mounts escapes spaces
    return any(line.split(" ")[1:2] == [target] or f" on {path} (" in line for line in table.splitlines())


def _works(path: Path) -> bool:
    try:
        os.listdir(path)
        return True
    except OSError:
        return False


def list_dirs(path: str = "") -> dict:
    """Folder picker: starting points, or the subfolders of `path`."""
    home = Path.home()
    roots = [{"label": "Home", "path": str(home)}]
    if is_wsl():
        roots += [{"label": f"{d.name.upper()}: (Windows)", "path": str(d)} for d in sorted(Path("/mnt").glob("?"))
                  if d.is_dir() and _works(d)]
    elif sys.platform == "darwin":
        roots += [{"label": v.name, "path": str(v)} for v in sorted(Path("/Volumes").glob("*")) if v.is_dir()]
    else:
        roots += [{"label": "/", "path": "/"}]
    if not path:
        return {"path": "", "parent": "", "dirs": [], "roots": roots}
    folder = Path(path).expanduser()
    if not folder.is_absolute() or not folder.is_dir():
        raise ValueError(f"No such folder: {path}")
    folder = folder.resolve()
    try:
        dirs = sorted((c.name for c in folder.iterdir() if not c.name.startswith(".") and c.is_dir()), key=str.lower)
    except PermissionError:
        dirs = []
    shown = windows_path(str(folder)) if is_wsl() and str(folder).startswith("/mnt/") else str(folder)
    return {"path": str(folder), "shown": shown, "parent": str(folder.parent) if folder.parent != folder else "",
            "dirs": dirs[:500], "roots": roots}


class Shares:
    def __init__(self, fetch):
        self.fetch = fetch          # async (hub path, local file) -> None, with this node's token
        self.state_file = RUN / "shares.json"
        self.lock = asyncio.Lock()
        self.progress: dict | None = None  # {label, done, total} while working (node rpc_spaces_progress)
        self.syncs: dict[str, asyncio.Task] = {}      # space id -> its sync loop
        self.sync_config: dict[str, dict] = {}
        self.sync_state: dict[str, dict] = {}         # space id -> {state, detail, path, synced_at, progress?}

    # ---- rclone binaries (from the hub) ----
    async def rclone(self, windows: bool = False) -> str:
        if windows:
            dest, target = await asyncio.to_thread(_windows_home), "windows-amd64"
            dest = dest / "rclone.exe"
        else:
            dest, target = AIHUB_DIR / "bin" / "rclone", local_target()
        if not dest.exists():  # the hub sends the official zip (a third of the binary's size)
            dest.parent.mkdir(parents=True, exist_ok=True)
            archive = dest.with_name(f"rclone-{target}.zip")
            label = "Downloading rclone" + (" for Windows" if windows else "")
            self.progress = {"label": label, "done": 0, "total": 0}
            try:
                await self.fetch(f"/node/rclone/{target}", archive,
                                 lambda done, total: self.progress.update(done=done, total=total))
                self.progress = {"label": "Unpacking rclone", "done": 0, "total": 0}
                await asyncio.to_thread(_unzip_rclone, archive, dest)
            finally:
                self.progress = None
        return str(dest)

    def _load(self) -> dict:
        try:
            return json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return {"serve": {}, "mounts": {}}

    def _save(self, state: dict) -> None:
        RUN.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(state))

    @staticmethod
    def _start(argv: list[str], env: dict, log: Path) -> subprocess.Popen:
        RUN.mkdir(parents=True, exist_ok=True)
        with log.open("ab") as out:  # its own session: survives node restarts (auto-update re-execs the node)
            return subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    start_new_session=True)

    @staticmethod
    def _kill_pidfile(pidfile: Path) -> None:
        try:
            os.kill(int(pidfile.read_text()), signal.SIGTERM)
        except (OSError, ValueError):
            pass
        pidfile.unlink(missing_ok=True)

    # ---- sharing a folder of this machine ----
    async def serve(self, s: dict) -> dict:
        sid, host, port = s["id"], s["address"], int(s["port"])
        if not Path(s["path"]).is_dir():
            return {"state": "error", "detail": f"The folder {s['path']} does not exist on this machine."}
        wsl = is_wsl()
        if await _listening(host, port):
            return {"state": "serving", **(await self._firewall_hint() if wsl else {})}
        exe = await self.rclone(windows=wsl)
        env = {**os.environ, "RCLONE_USER": s["user"], "RCLONE_PASS": s["password"]}
        target = s["path"]
        if wsl:  # the Windows rclone serves it on the Windows side (reachable from the VPN)
            target = await asyncio.to_thread(windows_path, s["path"])
            env["WSLENV"] = ":".join(filter(None, [env.get("WSLENV", ""), "RCLONE_USER", "RCLONE_PASS"]))
        log = RUN / f"serve-{sid}.log"
        # Short listing cache: files changed on this machine show on the others within seconds (default: 5 minutes).
        proc = self._start([exe, "serve", "webdav", target, "--addr", f"{host}:{port}", "--dir-cache-time", "2s"],
                           env, log)
        (RUN / f"serve-{sid}.pid").write_text(str(proc.pid))
        for _ in range(40):
            if await _listening(host, port):
                return {"state": "serving", **(await self._firewall_hint() if wsl else {})}
            if proc.poll() is not None:
                break
            await asyncio.sleep(0.25)
        return {"state": "error", "detail": "Sharing did not start: " + (_tail(log) or "no output")}

    async def _firewall_hint(self) -> dict:
        exe = await asyncio.to_thread(windows_path, await self.rclone(windows=True))
        return {"firewall": f'New-NetFirewallRule -DisplayName "AIHub shared spaces" -Direction Inbound '
                            f'-Program "{exe}" -Action Allow -Profile Any'}

    async def stop_serve(self, sid: str, info: dict) -> None:
        self._kill_pidfile(RUN / f"serve-{sid}.pid")
        if is_wsl():  # stopping the WSL-side launcher does not always stop the Windows process
            await asyncio.to_thread(_run, ["powershell.exe", "-NoProfile", "-Command",
                                           "Get-CimInstance Win32_Process -Filter \"Name='rclone.exe'\" | "
                                           f"Where-Object {{ $_.CommandLine -like '*:{int(info['port'])}*' }} | "
                                           "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"], 30, cwd="/mnt/c")

    # ---- mounting another machine's space ----
    async def mount(self, m: dict) -> dict:
        mp = MOUNT_ROOT / m["id"]
        if _mounted(mp):
            if _works(mp):
                return {"state": "mounted", "path": str(mp)}
            await self.unmount(m["id"])  # the mount process died: clear the broken mount point first
        if sys.platform != "darwin" and not (shutil.which("fusermount3") or shutil.which("fusermount")):
            return {"state": "error", "detail": FUSE_HELP, "path": str(mp)}
        exe = await self.rclone()
        self.progress = {"label": f"Mounting {m.get('name') or m['id']}", "done": 0, "total": 0}
        try:
            return await self._mount(m, mp, exe)
        finally:
            self.progress = None

    @staticmethod
    async def _webdav_env(exe: str, m: dict) -> dict:
        obscured = await asyncio.to_thread(lambda: subprocess.run([exe, "obscure", "-"], input=m["password"],
                                                                   capture_output=True, text=True, timeout=20).stdout.strip())
        return {**os.environ, "RCLONE_WEBDAV_URL": m["url"], "RCLONE_WEBDAV_VENDOR": "rclone",
                "RCLONE_WEBDAV_USER": m["user"], "RCLONE_WEBDAV_PASS": obscured}

    @staticmethod
    def _move_aside(mp: Path) -> None:
        """A folder with files where a mount must go (e.g. the copy of a space that was synced before) is renamed
        to <space>.local-copy[-N], never deleted."""
        try:
            if _mounted(mp) or not mp.is_dir() or not any(mp.iterdir()):
                return
        except OSError:
            return
        n, target = 1, mp.with_name(mp.name + ".local-copy")
        while target.exists():
            n += 1
            target = mp.with_name(f"{mp.name}.local-copy-{n}")
        mp.rename(target)

    async def _mount(self, m: dict, mp: Path, exe: str) -> dict:
        self._move_aside(mp)
        mp.mkdir(parents=True, exist_ok=True)
        env = await self._webdav_env(exe, m)
        log = RUN / f"mount-{m['id']}.log"
        # Short directory cache: WebDAV has no change notifications, so other machines' edits show within seconds.
        proc = self._start([exe, "nfsmount" if sys.platform == "darwin" else "mount", ":webdav:", str(mp),
                            # read cache on disk (files read once come from disk while unchanged), writes kept until
                            # uploaded (also across restarts); fail within seconds when the owner is unreachable
                            "--vfs-cache-mode", "full", "--vfs-cache-max-size", "5G", "--vfs-cache-max-age", "168h",
                            "--vfs-write-back", "1s", "--dir-cache-time", "5s", "--contimeout", "5s", "--timeout", "30s",
                            "--low-level-retries", "3", "--volname", m.get("name") or m["id"]],
                           env, log)
        (RUN / f"mount-{m['id']}.pid").write_text(str(proc.pid))
        for _ in range(60):
            if _mounted(mp) and _works(mp):
                return {"state": "mounted", "path": str(mp)}
            if proc.poll() is not None:
                break
            await asyncio.sleep(0.25)
        detail = _tail(log) or "no output"
        if "fusermount" in detail and "not found" in detail:
            detail = FUSE_HELP
        return {"state": "error", "detail": "Mounting failed: " + detail, "path": str(mp)}

    async def unmount(self, sid: str) -> None:
        mp = MOUNT_ROOT / sid
        if _mounted(mp):
            if sys.platform == "darwin":
                argv = ["umount", str(mp)]
            else:
                argv = [shutil.which("fusermount3") or shutil.which("fusermount") or "fusermount", "-uz", str(mp)]
            await asyncio.to_thread(subprocess.run, argv, capture_output=True, timeout=30)
        self._kill_pidfile(RUN / f"mount-{sid}.pid")
        try:
            mp.rmdir()  # only if empty: never delete files
        except OSError:
            pass

    # ---- syncing another machine's space (a local copy, two-way) ----
    async def start_sync(self, m: dict) -> dict:
        sid, mp = m["id"], MOUNT_ROOT / m["id"]
        task = self.syncs.get(sid)
        if task and not task.done() and self.sync_config.get(sid) == m:
            return self.sync_state.get(sid, {"state": "syncing", "path": str(mp)})
        await self.stop_sync(sid)
        if _mounted(mp):  # switching from a live mount
            await self.unmount(sid)
        mp.mkdir(parents=True, exist_ok=True)
        self.sync_config[sid] = m
        self.sync_state[sid] = {"state": "syncing", "path": str(mp), "detail": ""}
        self.syncs[sid] = asyncio.create_task(self._sync_loop(m, mp))
        return self.sync_state[sid]

    async def stop_sync(self, sid: str) -> None:
        """Stop syncing; the local copy stays where it is."""
        task = self.syncs.pop(sid, None)
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.sync_config.pop(sid, None)
        self.sync_state.pop(sid, None)

    async def _sync_loop(self, m: dict, mp: Path) -> None:
        sid = m["id"]
        exe = await self.rclone()
        env = await self._webdav_env(exe, m)
        workdir = RUN / f"bisync-{sid}"
        workdir.mkdir(parents=True, exist_ok=True)
        first = not any(workdir.glob("*.lst"))  # no listings from an earlier run: start with --resync
        while True:
            ok, detail = await self._bisync(exe, env, m, mp, workdir, resync=first)
            if not ok and not first and "--resync" in detail:  # bisync lost its listings: rebuild them
                ok, detail = await self._bisync(exe, env, m, mp, workdir, resync=True)
            if ok:
                first = False
            previous = self.sync_state.get(sid, {})
            self.sync_state[sid] = {"state": "synced" if ok else "error", "path": str(mp), "detail": "" if ok else detail,
                                    "synced_at": time.time() if ok else previous.get("synced_at", 0)}
            await asyncio.sleep(SYNC_INTERVAL)

    async def _bisync(self, exe: str, env: dict, m: dict, mp: Path, workdir: Path, resync: bool) -> tuple[bool, str]:
        """One two-way sync run. Conflicts keep both versions (the older one as name.conflict1); rclone refuses
        runs that would delete more than half of the files (--max-delete default) instead of deleting them."""
        sid = m["id"]
        argv = [exe, "bisync", str(mp), ":webdav:", "--workdir", str(workdir), "--resilient", "--recover",
                "--max-lock", "2m", "--conflict-resolve", "newer", "--conflict-loser", "num", "--create-empty-src-dirs",
                "--compare", "size,modtime", "--contimeout", "5s", "--timeout", "60s", "--exclude", ".aihub-setup/**",
                "--use-json-log", "-v", "--stats", "1s"]
        if resync:
            argv += ["--resync", "--resync-mode", "newer"]
        proc = await asyncio.create_subprocess_exec(*argv, env=env, stdin=subprocess.DEVNULL,
                                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        messages: list[str] = []
        label = ("First sync of " if resync else "Syncing ") + (m.get("name") or sid)
        try:
            async for raw in proc.stdout:
                try:
                    entry = json.loads(raw)
                except ValueError:
                    messages.append(raw.decode(errors="replace").strip())
                    continue
                stats = entry.get("stats")
                if stats and stats.get("totalBytes"):
                    self.sync_state.setdefault(sid, {})["progress"] = {
                        "label": label, "done": stats.get("bytes", 0), "total": stats.get("totalBytes", 0)}
                elif (entry.get("level") in ("error", "critical", "warning", "notice") and entry.get("msg")
                      and "Config file" not in entry["msg"]):  # rclone's note that it runs without a config file
                    messages.append(str(entry["msg"]).strip())
            await proc.wait()
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            self.sync_state.get(sid, {}).pop("progress", None)
        text = "\n".join(messages[-6:])
        if proc.returncode and re.search(r"connection refused|dial tcp|no route to host|i/o timeout|couldn't connect", text, re.I):
            text = "The owner can't be reached right now; this copy keeps working and syncs when it is back."
        return proc.returncode == 0, text

    async def watch(self, interval: float = 30) -> None:
        """Repair what died since the last apply: a stopped share or a broken mount is started again."""
        while True:
            await asyncio.sleep(interval)
            if self.lock.locked() or not getattr(self, "last", None):
                continue
            broken = [s for s in self.last["serve"] if not await _listening(s["address"], int(s["port"]))]
            broken_mounts = [m for m in self.last["mounts"] if m.get("mode", "mount") == "mount"
                             and not (_mounted(MOUNT_ROOT / m["id"]) and _works(MOUNT_ROOT / m["id"]))]
            stopped_syncs = [m for m in self.last["mounts"] if m.get("mode") == "sync"
                             and (m["id"] not in self.syncs or self.syncs[m["id"]].done())]
            if broken or broken_mounts or stopped_syncs:
                async with self.lock:
                    for s in broken:
                        await self._safe(self.serve(s))
                    for m in broken_mounts:
                        await self._safe(self.mount(m))
                    for m in stopped_syncs:
                        self.syncs.pop(m["id"], None)
                        await self._safe(self.start_sync(m))

    # ---- reconcile with what the hub wants ----
    async def apply(self, serve: list[dict], mounts: list[dict]) -> dict:
        for item in [*serve, *mounts]:
            if not SPACE_ID.fullmatch(str(item.get("id", ""))):
                raise ValueError("invalid space id")
        async with self.lock:
            state = self._load()
            wanted = {s["id"]: s for s in serve}
            for sid, info in list(state["serve"].items()):
                if sid not in wanted or (info["address"], info["port"], info["path"]) != (
                        wanted[sid]["address"], wanted[sid]["port"], wanted[sid]["path"]):
                    await self.stop_serve(sid, info)
                    del state["serve"][sid]
            if isinstance(state["mounts"], list):  # older state file: all live mounts
                state["mounts"] = {sid: "mount" for sid in state["mounts"]}
            modes = {m["id"]: m.get("mode", "mount") for m in mounts}
            for sid, mode in list(state["mounts"].items()):
                if modes.get(sid) != mode:  # no longer wanted, or switched between mount and sync
                    if mode == "sync":
                        await self.stop_sync(sid)
                    else:
                        await self.unmount(sid)
                    del state["mounts"][sid]
            result = {"serve": {}, "mounts": {}}
            for s in serve:
                result["serve"][s["id"]] = await self._safe(self.serve(s))
                state["serve"][s["id"]] = {k: s[k] for k in ("address", "port", "path")}
            for m in mounts:
                sync = m.get("mode") == "sync"
                result["mounts"][m["id"]] = {**await self._safe(self.start_sync(m) if sync else self.mount(m)),
                                             "mode": m.get("mode", "mount")}
                state["mounts"][m["id"]] = m.get("mode", "mount")
            self._save(state)
            self.last = {"serve": serve, "mounts": mounts}  # for watch()
            return result

    @staticmethod
    async def _safe(coro) -> dict:
        try:
            return await coro
        except Exception as error:  # noqa: BLE001 - reported per space on the Setup page
            return {"state": "error", "detail": f"{type(error).__name__}: {error}".rstrip(": ")}
