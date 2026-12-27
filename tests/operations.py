from contextlib import redirect_stderr, redirect_stdout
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

    def schedule(self, count=1, keep=2):
        with patch.dict("os.environ", COUNT=str(count), KEEP=str(keep), INTERVAL="1"), \
                patch("operations.time.sleep"), redirect_stdout(io.StringIO()):
            return operations.backup_watch(self.root, self.sites, self.root / "backups")

    def test_ingress_manual_and_scheduled(self):
        routes = self.root / "ingress.json"
        routes.write_text('{"domains":{"website":"WWW.EXAMPLE.ORG"}}')
        self.assertEqual(self.schedule(), 0)
        auto, = (self.root / "backups/automatic").glob("*.json")
        for path in (auto, self.save()):
            data = verify(path)
            self.assertEqual(data["format"], 2)
            self.assertEqual(data["ingress"], {"domains": {"website": "www.example.org"}})
        routes.write_text('{"domains":{"website":"a.org","website":"b.org"}}')
        with self.assertRaises(ValueError):
            self.save()
        routes.unlink()
        routes.symlink_to("missing")
        with self.assertRaises(ValueError):
            self.save()

    def test_rotation_across_runs(self):
        manual = self.save()
        folder = manual.parent / "automatic"
        self.assertEqual(self.schedule(count=3), 0)
        files = sorted(folder.glob("*.json"))
        self.assertEqual(len(files), 2)
        files[0].write_text("broken")
        other = folder / "notes.json"
        other.write_text("untouched")
        link = folder / "hosting-auto-link.json"
        link.symlink_to(manual)
        with redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(self.schedule(keep=1), 0)
        self.assertIn("Keeping invalid snapshot", errors.getvalue())
        self.assertEqual(files[0].read_text(), "broken")
        self.assertFalse(files[1].exists())
        self.assertEqual(other.read_text(), "untouched")
        self.assertTrue(link.is_symlink())
        verify(manual)
        remaining = set(folder.glob("*.json")) - {link, other, files[0]}
        self.assertEqual(len(remaining), 1)
        self.assertTrue(verify(remaining.pop())["automatic"])

    def test_failed_cycle_retries_without_pruning(self):
        self.assertEqual(self.schedule(count=2), 0)
        folder = self.root / "backups/automatic"
        before = set(folder.glob("*.json"))
        with (self.records / "update.lock").open("a") as lock, redirect_stderr(io.StringIO()):
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.schedule(keep=1), 1)
        self.assertEqual(set(folder.glob("*.json")), before)
        with patch("operations.load", side_effect=[ValueError("bad catalog"), operations.load(self.sites)]), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(self.schedule(count=2, keep=1), 1)
        self.assertEqual(len(list(folder.glob("*.json"))), 1)

    def test_verification_failure(self):
        self.assertEqual(self.schedule(count=2), 0)
        folder = self.root / "backups/automatic"
        before = set(folder.glob("*.json"))
        with patch("operations.verify", side_effect=ValueError("bad checksum")), redirect_stderr(io.StringIO()):
            self.assertEqual(self.schedule(keep=1), 1)
        self.assertEqual(set(folder.glob("*.json")), before)

    def test_scheduler_lock_and_options(self):
        with self.assertRaises(ValueError):
            self.schedule(keep=0)
        folder = self.root / "backups/automatic"
        folder.mkdir(parents=True)
        with (folder / "writer.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, "already running"):
                self.schedule()

    def test_round_trip(self):
        (self.root / "tls").mkdir()
        (self.root / "tls/key.pem").write_text("private-key")
        pin = {"version": "v0.4.0", "website": "a"*40, "hosting": "b"*40,
               "image": "ghcr.io/vsteshenko/drogular-hosting/website@sha256:" + "c"*64}
        state = {"target": "website", "current": pin, "previous": None}
        (self.records / "website.json").write_text(json.dumps(state))
        (self.records / "website.failed.json").write_text(json.dumps(pin))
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
