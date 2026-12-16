import tempfile
import unittest
from pathlib import Path

from aihub import shares
from aihub.shares_node import list_dirs


class Spaces(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "hub.spaces.json"
        self.s = shares.Shares(self.path)

    def test_create_mount_desired(self):
        a = self.s.create("Papers", "pc", "/mnt/d/papers")
        b = self.s.create("Notes", "mac", "/Users/me/notes")
        self.assertEqual((a["id"], a["port"], b["port"]), ("papers", shares.PORT_BASE, shares.PORT_BASE + 1))
        self.s.set_mount("papers", "vps", True)
        self.s.set_mount("notes", "vps", True)
        with self.assertRaises(ValueError):
            self.s.set_mount("papers", "pc", True)  # the owner uses the folder itself
        online = {"pc": "10.0.0.2", "vps": "10.0.0.1"}
        serve, mounts, waiting = self.s.desired("vps", lambda n: online.get(n, ""))
        self.assertEqual(serve, [])
        self.assertEqual([m["url"] for m in mounts], [f"http://10.0.0.2:{shares.PORT_BASE}"])
        self.assertEqual(waiting, ["notes"])  # mac is offline
        serve, _, _ = self.s.desired("pc", lambda n: online.get(n, ""))
        self.assertEqual((serve[0]["address"], serve[0]["path"]), ("10.0.0.2", "/mnt/d/papers"))

    def test_persisted_privately_and_public_view_hides_passwords(self):
        self.s.create("Papers", "pc", "/data/papers")
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        again = shares.Shares(self.path)
        self.assertIn("papers", again.spaces)
        self.assertNotIn("password", again.public()[0])

    def test_remove_returns_nodes_to_update(self):
        self.s.create("Papers", "pc", "/data/papers")
        self.s.set_mount("papers", "vps", True)
        self.assertEqual(sorted(self.s.remove("papers")), ["pc", "vps"])
        self.assertEqual(self.s.desired("vps", lambda n: "x")[1], [])

    def test_sync_mode_and_offline_owner(self):
        self.s.create("Papers", "pc", "/data/papers")
        self.s.set_mount("papers", "vps", True, "sync")
        with self.assertRaises(ValueError):
            self.s.set_mount("papers", "mac", True, "copy")
        self.assertEqual(self.s.public()[0]["modes"], {"vps": "sync"})
        _, mounts, waiting = self.s.desired("vps", lambda n: "")
        self.assertEqual((mounts, waiting), ([], ["papers"]))  # owner never seen: nothing to connect to
        self.s.remember_address("papers", "10.0.0.2")
        _, mounts, waiting = self.s.desired("vps", lambda n: "")  # owner offline now: last address, keep syncing
        self.assertEqual(([m["mode"] for m in mounts], [m["url"] for m in mounts], waiting),
                         (["sync"], [f"http://10.0.0.2:{shares.PORT_BASE}"], []))
        self.assertNotIn("address", self.s.public()[0])

    def test_validation(self):
        for name, path in (("", "/x"), ("ok", "relative/path"), ("x" * 61, "/x")):
            with self.assertRaises(ValueError):
                self.s.create(name, "pc", path)

    def test_list_dirs(self):
        root = Path(tempfile.mkdtemp())
        (root / "b").mkdir()
        (root / "A").mkdir()
        (root / ".hidden").mkdir()
        (root / "file.txt").write_text("x")
        d = list_dirs(str(root))
        self.assertEqual(d["dirs"], ["A", "b"])
        self.assertTrue(d["roots"])
        with self.assertRaises(ValueError):
            list_dirs(str(root / "missing"))


if __name__ == "__main__":
    unittest.main()
