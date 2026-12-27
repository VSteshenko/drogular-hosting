"""Restic integration with synthetic data, separate host roots and a disposable repository."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import offsite as dr
import restore
import ingress_monitor
import sites
from layout import ServerLayout
from operations import backup, backup_watch, verify


class Offsite(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.host = ServerLayout(self.root / "source")
        self.host.initialize()
        self.disk = self.root / "disk"
        self.disk.mkdir()
        self.password = self.root / "password"
        self.password.write_text("test-only-password")
        self.password.chmod(0o600)
        self.settings = self.host.config / "offsite.json"
        self.settings.write_text(json.dumps(dict(mount=str(self.disk), name="fixture",
                                                data=True, password_file=str(self.password))))
        self.settings.chmod(0o600)
        self.export = self.host.state / "volumes/export"
        self.export.mkdir()
        (self.export / "sample").write_text("private-data-12345")
        self.domains = {"website": "www.example.org", "mini-store": "shop.example.org"}
        (self.host.config / "ingress.json").write_text(json.dumps({"domains": self.domains}))
        (self.host.acme / "account.key").write_text("private-acme-test")
        self.source = backup(self.host.state, self.host.sites, self.host.state / "backups")

    def test_refuse_local_directory_and_bad_key(self):
        with self.assertRaisesRegex(ValueError, "not mounted"):
            dr.Repository(self.settings)
        self.assertFalse(any(self.disk.iterdir()))
        self.password.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "private file"):
            dr.Repository(self.settings)

    def test_scheduler_preserves_local_snapshot_on_mount_failure(self):
        with patch.dict(os.environ, COUNT="1"), contextlib.redirect_stderr(io.StringIO()) as errors:
            result = backup_watch(self.host.state, self.host.sites, self.host.state / "backups", self.host)
        self.assertEqual(result, 1)
        self.assertIn("not mounted", errors.getvalue())
        path, = (self.host.state / "backups/automatic").glob("*.json")
        verify(path)

    @patch.object(Path, "is_mount", return_value=True)
    def test_unsafe_export(self, mounted):
        repo = dr.Repository(self.settings)
        (self.export / "link").symlink_to(self.password)
        with self.assertRaisesRegex(ValueError, "Links"):
            repo.publish(self.host.state, self.source)
        mounted.return_value = False
        with self.assertRaisesRegex(ValueError, "not mounted"):
            repo.run("init")

    @patch.object(Path, "is_mount", return_value=True)
    def test_failure_never_promotes_or_expires(self, mounted):
        repo = dr.Repository(self.settings)
        with patch.object(repo, "run", side_effect=[json.dumps({"snapshot_id": "a"*64}),
                                                    json.dumps([{"id": "a"*64}])]) as run, \
                patch.object(repo, "download", return_value={}), self.assertRaisesRegex(ValueError, "Readback"):
            repo.publish(self.host.state, self.source)
        self.assertEqual([x.args[0] for x in run.call_args_list], ["backup", "snapshots"])

    @patch.object(Path, "is_mount", return_value=True)
    def test_encrypted_recovery_and_retention(self, mounted):
        self.assertTrue(shutil.which("restic"), "Install restic to run make test-offsite")
        repo = dr.Repository(self.settings)
        with repo.locked():
            with self.assertRaises(BlockingIOError), repo.locked():
                self.fail("Concurrent writer acquired repository lock")
            repo.run("init")
        self.assertEqual(dr.KEEP, 14)
        with patch.object(dr, "KEEP", 1):
            with patch.dict(os.environ, COUNT="1"), contextlib.redirect_stdout(io.StringIO()) as out:
                status = backup_watch(self.host.state, self.host.sites, self.host.state / "backups", self.host)
            self.assertEqual(status, 0)
            self.assertEqual(json.loads(out.getvalue())["offsite"]["readback"], "verified")
            result = repo.publish(self.host.state, self.source)
        self.assertEqual(result["expired"], 1)
        self.assertEqual(len(repo.snapshots()), 1)
        for file in self.disk.rglob("*"):
            if file.is_file():
                self.assertNotIn(b"private-data-12345", file.read_bytes())
        self.password.write_text("wrong-password")
        with self.assertRaises(ValueError):
            repo.snapshots()
        self.password.write_text("test-only-password")
        other = ServerLayout(self.root / "fresh")
        other.initialize()
        with patch.dict(os.environ, SNAPSHOT=result["snapshot"]):
            def recover(action):
                return dr.recovery(action, repo, other.state, other, [])
            report = recover("dr-fetch")
            self.assertEqual(report["data"], "staged")
            self.assertFalse((other.state / "volumes/export").exists())
            source = Path(report["backup"])
            self.assertNotIn("private-acme-test", source.read_text())
            plan = restore.restore(sites.ROOT, source, layout=other)
            self.assertEqual(plan["changes"], {"config/ingress.json": "add"})
            self.assertFalse(plan["ingress"]["activate"])
            restore.restore(sites.ROOT, source, plan["confirm"], other)
            self.assertEqual(json.loads((other.config / "ingress.json").read_text())["domains"], self.domains)
            self.assertFalse(any(other.acme.iterdir()))
            self.assertFalse((other.state / "compose.json").exists())
            for address in ("1.1.1.1", "8.8.8.8"):
                with patch.dict(os.environ, PUBLIC_IPV4="8.8.8.8"), patch.object(
                        ingress_monitor.ingress_check, "resolve", side_effect=[[address], []] * 2):
                    status = ingress_monitor.collect("dns", sites.load(other.sites), other)
                    self.assertEqual(bool(status["critical"]), address != "8.8.8.8")
            recover("dr-data")
            self.assertEqual((other.state / "volumes/export/sample").read_text(), "private-data-12345")
            with self.assertRaises(ValueError):
                recover("dr-data")
            Path(report["backup"]).write_text("changed")
            with self.assertRaisesRegex(ValueError, "manifest"):
                recover("dr-verify")
        pack = next(file for file in (repo.path / "data").rglob("*") if file.is_file())
        pack.chmod(0o600)
        content = pack.read_bytes()
        pack.write_bytes(bytes([content[0] ^ 1]) + content[1:])
        with self.assertRaises(ValueError):
            repo.run("check", "--read-data")


if __name__ == "__main__":
    unittest.main()
