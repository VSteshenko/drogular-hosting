"""Exercise the public Make targets in an isolated checkout and server tree."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Layout(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "checkout"
        self.prefix = self.root / "test server"
        self.state = self.prefix / "var/lib/drogular-hosting"
        self.config = self.prefix / "etc/drogular-hosting"
        self.code = self.prefix / "opt/drogular-hosting"
        self.repo.mkdir()
        for name in ("Makefile", "website.lock", "compose.yaml", "compose.multisite.yaml",
                     ".env.example", ".env.production.example", ".env.staging.example"):
            shutil.copy(ROOT / name, self.repo)
        for name in ("sites", "scripts"):
            shutil.copytree(ROOT / name, self.repo / name)
        self.env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR") if k in os.environ}
        # Simulate an empty project without contacting the user's Docker daemon.
        docker = self.root / "docker"
        docker.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$LOG"\n')
        docker.chmod(0o700)
        self.log = self.root / "args"
        self.env.update(LOG=str(self.log), PATH=str(self.root) + ":" + self.env["PATH"])

    def make(self, *args, server=True, fail=False):
        options = [f"SERVER_ROOT={self.prefix}", "LAYOUT=server"] if server else []
        proc = subprocess.run(["make", "-s", "--no-print-directory", *options, *args],
                              cwd=self.repo, env=self.env, text=True, capture_output=True)
        self.assertEqual(proc.returncode != 0, fail, proc.stderr)
        return proc.stderr if fail else proc.stdout.strip()

    def test_preview_and_initialization(self):
        plan = json.loads(self.make("server-layout"))
        self.assertFalse(self.prefix.exists())
        self.assertEqual(plan, json.loads(self.make("server-init")))
        for folder in plan["directories"]:
            self.assertTrue(Path(folder).is_dir())
            self.assertEqual(Path(folder).stat().st_mode & 0o077, 0)
        self.assertTrue((self.code / "releases").is_dir())
        self.assertFalse((self.code / "current").exists())
        self.assertEqual((self.config / "hosting.env").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.make("site-list"), self.make("site-list", server=False))

    def test_legacy_layout_and_acme_permissions(self):
        self.make("server-init")
        acme = self.state / "acme"
        acme.rmdir()
        self.make("ingress-plan")
        self.make("server-init")
        self.assertEqual(acme.stat().st_mode & 0o777, 0o700)
        acme.chmod(0o755)
        self.make("server-init", fail=True)
        acme.rmdir()
        acme.symlink_to(self.state / "tls")
        self.make("server-init", fail=True)

    def test_rerun_preserves_data(self):
        self.make("server-init")
        site = self.config / "sites/website.json"
        site.unlink()
        for path in (self.config / "hosting.env", self.config / "secrets/token",
                     self.state / "tls/key.pem", self.state / "volumes/data",
                     self.state / "deployments/old.json"):
            path.write_text("custom")
        self.make("server-init")
        self.assertFalse(site.exists())
        self.assertEqual((self.config / "hosting.env").read_text(), "custom")
        self.assertEqual((self.state / "deployments/old.json").read_text(), "custom")
        self.assertNotIn("website", self.make("site-list"))

    def test_no_fallback(self):
        self.assertIn("server-init", self.make("multi-config", fail=True))
        self.assertFalse(self.prefix.exists())
        self.assertFalse((self.repo / ".multisite").exists())
        self.make("server-init", "SERVER_ROOT=relative", fail=True)
        self.make("server-init", "SERVER_ROOT=/a/../b", fail=True)
        self.make("site-list", "LAYOUT=typo", fail=True)

    def test_failed_seed_can_be_retried(self):
        site = self.repo / "sites/website.json"
        original = site.read_bytes()
        site.write_text("invalid")
        self.make("server-init", fail=True)
        self.assertFalse((self.config / "sites").exists())
        site.write_bytes(original)
        self.make("server-init")
        self.assertEqual((self.config / "sites/website.json").read_bytes(), original)

    def test_unsafe_paths(self):
        self.make("server-init")
        (self.config / "hosting.env").chmod(0o644)
        self.make("server-init", fail=True)
        (self.config / "hosting.env").chmod(0o600)
        (self.state / "backups").rmdir()
        (self.state / "backups").symlink_to(self.repo)
        self.make("backup", fail=True)
        self.make("server-init", fail=True)
        self.assertFalse(list(self.repo.glob("hosting-*.json")))

    def test_compose_and_local_defaults(self):
        self.make("server-init")
        (self.config / "sites/website.json").unlink()
        self.make("multi-status")
        args = self.log.read_text().splitlines()
        self.assertIn("drogular-hosting-server", args)
        self.assertIn(str(self.config / "hosting.env"), args)
        self.assertIn(str(self.state / "compose.json"), args)
        self.assertNotIn("website", json.loads((self.state / "compose.json").read_text())["services"])
        self.assertFalse((self.repo / ".multisite").exists())
        self.make("multi-down", server=False)
        args = self.log.read_text().splitlines()
        self.assertIn("drogular-hosting-multi", args)
        self.assertNotIn(str(self.config / "hosting.env"), args)
        self.assertIn("website", json.loads((self.repo / ".multisite/compose.json").read_text())["services"])
        self.assertEqual(Path(self.make("backup", server=False)).parent, self.repo / "backups")

    def test_backup_restore_and_isolation(self):
        self.make("server-init")
        local = self.repo / "ingress.json"
        local.write_text('{"domains":{"website":"local.example.org"}}')
        routes = self.config / "ingress.json"
        routes.write_text('{"domains":{"website":"server.example.org"}}')
        snapshot = Path(self.make("backup"))
        self.assertNotIn("local.example.org", snapshot.read_text())
        self.assertEqual(snapshot.parent, self.state / "backups")
        self.make("backup-watch", "COUNT=1")
        self.assertEqual(len(list((self.state / "backups/automatic").glob("*.json"))), 1)
        routes.unlink()
        site = self.config / "sites/website.json"
        expected = json.loads(site.read_text())
        site.unlink()
        source = f"BACKUP={snapshot}"
        plan = json.loads(self.make("restore-plan", source))
        self.assertEqual(plan["changes"], {"sites/website.json": "add", "config/ingress.json": "add"})
        confirm = "CONFIRM=" + plan["confirm"]
        self.make("restore", source, confirm, server=False, fail=True)
        self.make("restore", source, confirm)
        self.assertEqual(json.loads(site.read_text()), expected)
        self.assertIn("server.example.org", routes.read_text())
        self.assertIn("local.example.org", local.read_text())
        self.assertEqual(len(list(snapshot.parent.glob("before-restore-*"))), 1)
        self.assertFalse((self.repo / "backups").exists())
        self.assertFalse((self.repo / ".multisite").exists())

    def test_monitoring(self):
        self.make("server-init")
        self.make("multi-config")
        sample = json.loads(self.make("monitor-watch", "COUNT=1"))
        self.assertEqual(json.loads(self.make("monitor-history")), [sample])
        self.assertTrue((self.state / "monitoring/history.sqlite3").is_file())
        self.assertEqual(self.make("monitor-history", server=False), "[]")


if __name__ == "__main__":
    unittest.main()
