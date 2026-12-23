import fcntl
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from operations import ROOT, backup, verify


class Snapshots(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.records = self.root / "deployments"
        self.records.mkdir()
        self.sites = self.root / "sites"
        self.sites.mkdir()
        (self.sites / "website.json").write_bytes((ROOT / "sites/website.json").read_bytes())

    def save(self):
        return backup(self.root, self.sites, self.root / "backups")

    def test_round_trip(self):
        (self.root / "tls").mkdir()
        (self.root / "tls/key.pem").write_text("private-key")
        (self.records / "website.json").write_text('{"target":"website"}')
        (self.records / "website.failed.json").write_text('{"version":"v0.4.0"}')
        (self.records / "removed.json").write_text("invalid")
        path = self.save()
        self.assertNotEqual(path, self.save())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        verify(path)
        self.assertNotIn("private-key", path.read_text())
        data = json.loads(path.read_text())["data"]
        self.assertEqual(set(data["deployments"]), {"website.json", "website.failed.json"})
        self.assertEqual(data["website_lock"], (ROOT / "website.lock").read_text())
        self.assertEqual(data["sites"]["website"]["target"], "website")
        path.write_text(path.read_text().replace("v0.4.0", "v0.4.1"))
        with self.assertRaises(ValueError):
            verify(path)

    def test_busy(self):
        with (self.records / "update.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.save()

    def test_symlink(self):
        (self.records / "website.json").symlink_to(ROOT / "sites/website.json")
        with self.assertRaises(ValueError):
            self.save()


if __name__ == "__main__":
    unittest.main()
