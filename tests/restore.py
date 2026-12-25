from contextlib import redirect_stderr
import fcntl
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import restore
from operations import ROOT, backup, checksum
from website_lock import EXAMPLES


class Restore(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for filename in (*EXAMPLES, "compose.yaml", "website.lock"):
            shutil.copy(ROOT / filename, self.root)
        self.sites = self.root / "sites"
        self.sites.mkdir()
        self.site = self.sites / "website.json"
        shutil.copy(ROOT / "sites/website.json", self.site)
        output = self.root / ".multisite"
        self.records = output / "deployments"
        self.records.mkdir(parents=True)
        self.state = self.records / "website.json"
        pin = {"version": "v0.4.0", "website": "a"*40, "hosting": "b"*40,
               "image": "ghcr.io/vsteshenko/drogular-hosting/website@sha256:" + "c"*64}
        previous = {"image": "drogular-website:git-" + "a"*40, "image_id": "sha256:" + "d"*64}
        self.state.write_text(json.dumps({"target": "website", "current": pin, "previous": previous}))
        self.source = backup(output, self.sites, self.root / "backups", automatic=True)
        self.state.unlink()
        self.site.write_bytes(b"broken")
        self.extra = self.sites / "other.json"
        self.extra.write_text("{}")

    def run_restore(self, confirm=None):
        with redirect_stderr(io.StringIO()):
            return restore.restore(self.root, self.source, confirm)

    def test_round_trip(self):
        result = self.run_restore()
        self.assertEqual(result["changes"], {"sites/website.json": "replace", "sites/other.json": "remove",
                                             "deployments/website.json": "add"})
        self.assertEqual(self.site.read_bytes(), b"broken")
        self.assertFalse(self.state.exists())
        self.run_restore(result["confirm"])
        self.assertEqual(self.run_restore()["changes"], {})
        self.assertFalse(self.extra.exists())
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
        recovery, = (self.root / "backups").glob("before-restore-*")
        self.assertEqual((recovery / "sites/website.json").read_bytes(), b"broken")

    def test_restore_keeps_rotated_secret(self):
        import site_secrets
        output = self.root / ".multisite"
        site = {"host": "website.localhost", "target": "website", "port": 8080,
                "secret_files": ["TOKEN_FILE"]}
        self.extra.unlink()
        self.site.write_text(json.dumps(site))
        site_secrets.store(output / "secrets", "website", "TOKEN_FILE", b"private-original")
        self.source = backup(output, self.sites, self.root / "backups")
        self.site.unlink()
        site_secrets.store(output / "secrets", "website", "TOKEN_FILE", b"private-rotated")
        plan = self.run_restore()
        self.assertNotIn("private-", json.dumps(plan) + self.source.read_text())
        self.run_restore(plan["confirm"])
        self.assertEqual(json.loads(self.site.read_text()), site)
        self.assertEqual((output / "secrets/website.TOKEN_FILE").read_bytes(), b"private-rotated")

    def test_rollback(self):
        token = self.run_restore()["confirm"]
        write = restore.replace

        def fail(path, content):
            if path == self.site and content != b"broken":
                raise OSError("injected failure")
            write(path, content)

        with patch("restore.replace", side_effect=fail), self.assertRaises(OSError):
            self.run_restore(token)
        self.assertEqual(self.run_restore()["confirm"], token)
        self.assertTrue(self.extra.exists())
        self.assertFalse(self.state.exists())

    def test_stale_plan(self):
        token = self.run_restore()["confirm"]
        self.site.write_text("changed")
        for value in ("", token):
            with self.assertRaises(ValueError):
                self.run_restore(value)
        self.assertEqual(self.site.read_text(), "changed")

    def test_legacy_inline_credentials_block_recovery_copy(self):
        old = {"host": "website.localhost", "target": "website", "port": 8080,
               "environment": {"PASSWORD": "legacy-fixture"}}
        self.site.write_text(json.dumps(old))
        plan = self.run_restore()
        self.assertNotIn("legacy-fixture", json.dumps(plan))
        with self.assertRaisesRegex(ValueError, "secret_files"):
            self.run_restore(plan["confirm"])
        self.assertFalse(list((self.root / "backups").glob("before-restore-*")))

    def test_locked(self):
        with (self.records / "update.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.run_restore(self.run_restore()["confirm"])

    def test_symlink(self):
        self.extra.unlink()
        self.extra.symlink_to(self.source)
        with self.assertRaises(ValueError):
            self.run_restore()

    def test_tampered(self):
        self.source.write_text(self.source.read_text().replace("v0.4.0", "v0.4.1"))
        with self.assertRaises(ValueError):
            self.run_restore()

    def test_recomputed_checksum_is_not_enough(self):
        raw = self.source.read_text()
        for change in (
                lambda d: d.update(website_lock="other"),
                lambda d: d["sites"].update({"../outside": d["sites"]["website"]}),
                lambda d: d["deployments"].update({"../escape.json": {}}),
                lambda d: d["deployments"]["website.json"]["current"].update(image="wrong:tag"),
                lambda d: d["sites"]["website"].update(environment={"TOKEN": "legacy"}),
                lambda d: d["sites"]["website"].update(port=0)):
            data = json.loads(raw)["data"]
            change(data)
            self.source.write_text(json.dumps({"data": data, "sha256": checksum(data)}))
            with self.assertRaises(ValueError):
                self.run_restore()


if __name__ == "__main__":
    unittest.main()
