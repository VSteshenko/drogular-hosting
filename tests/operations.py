from contextlib import redirect_stdout
import fcntl
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import operations
from operations import ROOT, backup, verify


class Monitoring(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        env = patch.dict("os.environ", {"INTERVAL": "1", "KEEP": "2", "COUNT": "3", "LIMIT": "20"})
        env.start()
        self.addCleanup(env.stop)

    def read(self):
        out = io.StringIO()
        with redirect_stdout(out):
            operations.history(self.root)
        return json.loads(out.getvalue())

    @patch("operations.time.sleep")
    def test_retention_and_recovery(self, sleep):
        self.assertEqual(self.read(), [])
        out = io.StringIO()
        with patch("operations.collect", side_effect=[
                {"nginx": {"healthy": True}}, {"nginx": {"healthy": False}},
                {"nginx": {"healthy": True}}]), redirect_stdout(out):
            operations.watch([], self.root, ROOT / "sites")
        records = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(len(records), 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(self.read(), records[:0:-1])
        with patch.dict("os.environ", LIMIT="1"):
            self.assertEqual(self.read(), [records[-1]])

    def test_single_writer(self):
        folder = self.root / "monitor"
        folder.mkdir()
        with (folder / "writer.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, "already running"):
                operations.watch([], self.root, ROOT / "sites")

    def test_invalid_settings(self):
        for key in ("INTERVAL", "KEEP", "COUNT", "LIMIT"):
            with patch.dict("os.environ", {key: "-1"}), self.assertRaises(ValueError):
                if key == "LIMIT":
                    self.read()
                else:
                    operations.watch([], self.root, ROOT / "sites")

    def test_bad_catalog(self):
        record = operations.sample([], self.root, self.root)
        self.assertFalse(record["healthy"])
        self.assertIn("error", record)

    @patch("operations.running", side_effect=OSError("Docker unavailable"))
    def test_docker_failure(self, running):
        record = operations.sample([], self.root, ROOT / "sites")
        self.assertFalse(record["healthy"])
        self.assertIn("error", record["services"]["nginx"])

    @patch("operations.subprocess.check_output", side_effect=OSError("stats unavailable"))
    def test_stats_failure_preserves_health(self, stats):
        report = {"nginx": {"healthy": True, "resources": None}}
        operations.resources({"abc": "nginx"}, report)
        self.assertTrue(report["nginx"]["healthy"])
        self.assertIsNone(report["nginx"]["resources"])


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
