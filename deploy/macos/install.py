"""Install a staged service for this user. Keep all state separate from replaceable program files."""
from pathlib import Path
import os
import plistlib
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path.home() / "Library" / "Application Support" / "AIHub"
LAUNCH = Path.home() / "Library" / "LaunchAgents"
SERVICE = "com.aihub.service"
legacy = f"com.{Path.home().name}.aihub"
if not (LAUNCH / f"{SERVICE}.plist").exists() and (LAUNCH / f"{legacy}.plist").is_file():
    SERVICE = legacy
LABELS = (SERVICE + ".local", SERVICE + ".local6", SERVICE)
DOMAIN = f"gui/{os.getuid()}"


def install(stage: Path, previous: Path | None):
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if ROOT.is_symlink() or ROOT.stat().st_uid != os.getuid():
        raise SystemExit("Unexpected AIHub application directory")
    ROOT.chmod(0o700)
    LAUNCH.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in LABELS:
        target = LAUNCH / (name + ".plist")
        job = plistlib.loads((stage / target.name).read_bytes())
        if job["Label"] != name or job["WorkingDirectory"] != str(ROOT):
            raise SystemExit("Stage the launch agents under the current macOS account first")
        if target.exists() and plistlib.loads(target.read_bytes()).get("WorkingDirectory") != str(ROOT):
            raise SystemExit(f"Unrelated launch agent already exists: {name}")
    data = ROOT / "data"
    if previous and not data.exists():
        shutil.copytree(previous, data, symlinks=True, ignore=shutil.ignore_patterns("run", "tickets"))
    data.mkdir(mode=0o700, exist_ok=True)
    data.chmod(0o700)
    with TemporaryDirectory(dir=ROOT) as tmp:
        runtime = Path(tmp) / "runtime"
        shutil.copytree(stage / "runtime", runtime, ignore=shutil.ignore_patterns("__pycache__"))
        subprocess.run([runtime / "bin/python3.12", "-I", "-B", "-c",
                        "import aihub.local_mac, sys;assert sys.prefix == sys.argv[1]", str(runtime)], check=True)
        for name in LABELS:
            key = DOMAIN + "/" + name
            if subprocess.run(["/bin/launchctl", "print", key], capture_output=True).returncode == 0:
                subprocess.run(["/bin/launchctl", "bootout", key], check=True)
        if (ROOT / "runtime").exists():
            (ROOT / "runtime").rename(Path(tmp) / "previous-runtime")
        runtime.rename(ROOT / "runtime")
        shutil.copy2(stage / "AIHub.command", ROOT / "AIHub.command")
        for name in LABELS:
            target = LAUNCH / (name + ".plist")
            shutil.copy2(stage / target.name, target)
            target.chmod(0o600)
    print("Installed runtime, launch definitions and persistent data directory.")


def start():
    for name in LABELS:
        target = LAUNCH / (name + ".plist")
        if subprocess.run(["/bin/launchctl", "print", DOMAIN + "/" + name], capture_output=True).returncode:
            subprocess.run(["/bin/launchctl", "bootstrap", DOMAIN, target], check=True)
        print("Loaded", name)


if __name__ == "__main__":
    if sys.argv[1] == "start":
        start()
    elif sys.argv[1] == "install":
        install(Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else None)
    else:
        raise SystemExit("Pass install <stage> [<existing data>] or start")
