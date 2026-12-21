"""Prepare the local service from the tested relocatable Python 3.12 runtime."""
import importlib.metadata
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import sysconfig

SOURCE = Path(__file__).resolve().parents[2]
ROOT = Path.home() / "Library" / "Application Support" / "AIHub"
LAUNCH = Path.home() / "Library" / "LaunchAgents"
SERVICE = "com.aihub.service"
legacy = f"com.{Path.home().name}.aihub"
if not (LAUNCH / f"{SERVICE}.plist").exists() and (LAUNCH / f"{legacy}.plist").is_file():
    SERVICE = legacy
DNS = SERVICE + ".local"


def jobs():
    env = {"PATH": str(Path.home() / ".local/bin") + ":/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
           "SHELL": "/bin/zsh", "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8", "HOME": str(Path.home())}
    common = {"KeepAlive": True, "RunAtLoad": True, "ThrottleInterval": 10, "LimitLoadToSessionType": "Aqua",
              "WorkingDirectory": str(ROOT), "Umask": 0o077, "EnvironmentVariables": env}
    return {
        SERVICE: dict(common, Label=SERVICE, ProgramArguments=[
            str(ROOT / "runtime/bin/python3.12"), "-I", "-m", "aihub.local_mac", "serve"],
            StandardErrorPath=str(ROOT / "service.log"), AbandonProcessGroup=True),
        **{label: dict(common, Label=label, ProgramArguments=[
            "/usr/bin/dns-sd", "-lo", "-P", title, "_http._tcp", "local.", "8765", "aihub.local.", address])
           for label, title, address in [(DNS, "AIHub", "127.0.0.1"), (DNS + "6", "AIHub IPv6", "::1")]},
    }


def stage(dest):
    if sys.version_info[:2] != (3, 12) or sys.prefix == sys.base_prefix:
        raise SystemExit("Use the tested Python 3.12 virtual environment with aiohttp installed.")
    python = dest / "runtime/bin/python3.12"
    lib = dest / "runtime/lib/python3.12"
    packages = lib / "site-packages"
    if not python.exists():
        python.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(sys.executable).resolve(), python)
        shutil.copytree(sysconfig.get_path("stdlib"), lib, ignore=shutil.ignore_patterns(
            "site-packages", "__pycache__", "test", "idlelib", "ensurepip", "turtledemo"))
        packages.mkdir()
        for distname in ["aiohttp", "aiohappyeyeballs", "aiosignal", "attrs", "frozenlist", "idna",
                         "multidict", "propcache", "typing_extensions", "yarl"]:
            dist = importlib.metadata.distribution(distname)
            for path in dist.files or ():
                if ".." in path.parts or "__pycache__" in path.parts or path.is_absolute():
                    continue
                to = packages / path
                to.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dist.locate_file(path), to)
    shutil.copytree(SOURCE / "aihub", packages / "aihub", dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(Path(__file__).with_name("AIHub.command"), dest / "AIHub.command")
    for name, plist in jobs().items():
        (dest / (name + ".plist")).write_bytes(plistlib.dumps(plist))
    subprocess.run([python, "-I", "-c", "import aiohttp,sys,aihub.local_mac;print(sys.prefix, aiohttp.__version__)"],
                   cwd=dest, check=True)


if __name__ == "__main__":
    stage(Path(sys.argv[1]).resolve())
