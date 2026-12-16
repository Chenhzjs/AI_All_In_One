"""Unit tests for connecting machines: pairing validation, node tokens, the installer script and the package."""
import io
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

from aihub import provision as P


class Provision(unittest.TestCase):
    def test_validation(self):
        P.validate_pairing("10.0.0.3", "win-desktop", "wsl", "/mnt/g")
        for bad in (("8.8.8.8", "a", "linux", ""), ("10.0.0.2", "bad name", "linux", ""),
                    ("10.0.0.2", "a", "windows", ""), ("10.0.0.2", "a", "linux", "x'y")):
            with self.assertRaises(ValueError):
                P.validate_pairing(*bad)
        self.assertEqual(str(P.subnet_of("10.0.0.1")), "10.0.0.0/24")
        self.assertIsNone(P.subnet_of("127.0.0.1"))
        self.assertIsNone(P.subnet_of("176.126.114.18"))

    def test_node_tokens(self):
        path = Path(tempfile.mkdtemp()) / "hub.nodes.json"
        tokens = P.NodeTokens(path)
        first = tokens.issue("mac", "10.0.0.5")
        second = tokens.issue("mac", "10.0.0.5")  # reissuing replaces the old token
        self.assertIsNone(tokens.name_for(first))
        self.assertEqual(P.NodeTokens(path).name_for(second), "mac")
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
        self.assertTrue(tokens.revoke("mac"))
        self.assertIsNone(P.NodeTokens(path).name_for(second))

    def test_installer(self):
        p = P.new_pairing("10.0.0.3", "win-desktop", "wsl", "/mnt/g")
        p.token = "node_abc"
        self.assertTrue(P.install_command("http://10.0.0.1:8765", p).startswith('wsl bash -lc "curl -fsSL '))
        script = Path(tempfile.mkdtemp()) / "install.sh"
        script.write_text(P.install_script("http://10.0.0.1:8765", p, "wsid"))
        subprocess.run(["sh", "-n", str(script)], check=True)
        text = script.read_text()
        self.assertIn('token = "node_abc"', text)
        self.assertIn("setup_probe find wsid /mnt/g", text)  # the given path is a hint; the installer searches
        self.assertIn("auto_presets = true", text)

    def test_package(self):
        with tarfile.open(fileobj=io.BytesIO(P.package())) as tar:
            names = tar.getnames()
        self.assertIn("aihub/pyproject.toml", names)
        self.assertIn("aihub/aihub/node.py", names)
        self.assertFalse(any("__pycache__" in n for n in names))


class Cache(unittest.TestCase):
    def test_refresh_falls_back_to_stale_copy(self):
        from unittest import mock
        dest = Path(tempfile.mkdtemp()) / "uv.tar.gz"
        dest.write_bytes(b"old")
        os.utime(dest, (0, 0))  # very old: due for a refresh
        with mock.patch("urllib.request.urlopen", side_effect=OSError("offline")), mock.patch("time.sleep"):
            self.assertEqual(P._download("http://x/uv", dest, max_age=60), dest)  # refresh failed: keep serving
        self.assertEqual(dest.read_bytes(), b"old")
        with mock.patch("urllib.request.urlopen", side_effect=OSError("offline")), mock.patch("time.sleep"):
            with self.assertRaises(OSError):
                P._download("http://x/new", dest.with_name("missing"), max_age=60)

    def test_python_mirror_names(self):
        self.assertTrue(P.PYTHON_FILE.fullmatch("cpython-3.12.16+20261201-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"))
        self.assertFalse(P.PYTHON_FILE.fullmatch("../../etc/passwd"))


class Update(unittest.TestCase):
    def test_code_version_follows_the_code(self):
        root = Path(tempfile.mkdtemp())
        (root / "a.py").write_text("x = 1")
        v1 = P.code_version(root)
        self.assertEqual(v1, P.code_version(root))
        (root / "a.py").write_text("x = 2")
        self.assertNotEqual(v1, P.code_version(root))

    def test_platform_of(self):
        self.assertEqual(P.platform_of({"os": "linux", "platform": "Linux-5.15.167.4-microsoft-standard-WSL2-x86_64"}), "wsl")
        self.assertEqual(P.platform_of({"os": "linux", "platform": "Linux-6.12-amd64-x86_64"}), "linux")
        self.assertEqual(P.platform_of({"os": "macos"}), "macos")

    def test_update_keeps_node_toml(self):
        import re
        import subprocess
        import sys
        p = P.new_pairing("10.0.0.5", "pc", "wsl", "", update="v")
        p.token = "node_NEW"
        script = P.install_script("http://10.0.0.1:8765", p, "ws")
        self.assertIn("grep -q '^name = \"pc\"'", script)
        updater = re.search(r"<<'PY'\n(.*?)\nPY\n", script, re.S)[1]
        conf = Path(tempfile.mkdtemp()) / "node.toml"
        conf.write_text('name = "pc"\nhub = "http://old"\ntoken = "node_OLD"\n\n[presets]\nmine = "codex --x"\n')
        subprocess.run([sys.executable, "-c", updater, str(conf), "http://10.0.0.1:8765", "node_NEW", "/mnt/g"], check=True)
        text = conf.read_text()
        self.assertIn('token = "node_NEW"', text)
        self.assertIn('hub = "http://10.0.0.1:8765"', text)
        self.assertIn('workspace = "/mnt/g"', text)
        self.assertIn('mine = "codex --x"', text)
        self.assertNotIn("node_OLD", text)

    def test_install_package_checks_the_version(self):
        site = Path(tempfile.mkdtemp()) / "site-packages"
        target = site / "aihub"
        target.mkdir(parents=True)
        (target / "old.py").write_text("x = 1")
        data = P.package()
        with self.assertRaises(ValueError):  # not the announced version: the installed code stays
            P.install_package(data, target, "000000000000")
        self.assertTrue((target / "old.py").exists())
        P.install_package(data, target, P.code_version())
        self.assertFalse((target / "old.py").exists())
        self.assertTrue((target / "node.py").exists())
        self.assertEqual(P.code_version(target), P.code_version())
        self.assertEqual(sorted(p.name for p in site.iterdir()), ["aihub"])  # no staging leftovers


if __name__ == "__main__":
    unittest.main()
