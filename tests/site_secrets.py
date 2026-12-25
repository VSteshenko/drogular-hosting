"""Use only synthetic values, including in the real Make/Compose interface."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import operations
import site_secrets as secrets
import sites

TOKEN = b"private-$-fixture-12345"
KEY = "API_TOKEN_FILE"


class SecretTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "state"
        self.catalog = self.root / "sites"
        self.catalog.mkdir()
        self.site = dict(host="demo.localhost", target="website", port=8080, secret_files=[KEY])
        self.file = self.catalog / "demo.json"
        self.file.write_text(json.dumps(self.site))
        self.folder = self.output / "secrets"
        self.path = self.folder / ("demo." + KEY)

    def cli(self, target, *args, data=b"", success=True, server=False):
        params = (["LAYOUT=server", "SERVER_ROOT=" + str(self.root)] if server else
                  ["LAYOUT=local", "MULTI_DIR=" + str(self.output), "SITES_DIR=" + str(self.catalog)])
        result = subprocess.run(["make", "-s", "--no-print-directory", target, *params, *args],
                                cwd=sites.ROOT, input=data, capture_output=True)
        self.assertNotIn(TOKEN, result.stdout + result.stderr)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result.stdout

    def test_local_rotation(self):
        params = ["SITE=demo", "KEY=" + KEY]
        self.cli("secrets-check", success=False)
        self.cli("secret-set", "SITE=demo", "KEY=UNKNOWN_FILE", data=TOKEN, success=False)
        self.cli("secret-set", *params, data=TOKEN)
        self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o444)
        self.assertEqual(self.path.read_bytes(), TOKEN)
        self.cli("secrets-check")
        self.cli("multi-config")
        config = (self.output / "compose.json").read_bytes()
        self.assertNotIn(TOKEN, config)
        service = json.loads(config)["services"]["demo"]
        self.assertEqual(service["environment"][KEY], "/run/secrets/" + KEY)
        self.cli("site-logs", "SITE=demo", success=False)
        for data in (b"", b"x" * 65537):
            self.cli("secret-set", *params, data=data, success=False)
            self.assertEqual(self.path.read_bytes(), TOKEN)
        with self.path.open("rb") as old:
            self.cli("secret-set", *params, data=b"new")
            self.assertEqual(old.read(), TOKEN)
            self.assertEqual(self.path.read_bytes(), b"new")

    def test_server(self):
        self.cli("server-init", server=True)
        config = self.root / "etc/drogular-hosting"
        (config / "sites/demo.json").write_bytes(self.file.read_bytes())
        self.cli("secret-set", "SITE=demo", "KEY=" + KEY, data=TOKEN, server=True)
        self.cli("secrets-check", server=True)
        self.cli("multi-config", server=True)
        self.assertEqual((config / "secrets" / self.path.name).read_bytes(), TOKEN)
        rendered = (self.root / "var/lib/drogular-hosting/compose.json").read_bytes()
        self.assertNotIn(TOKEN, rendered)
        self.assertIn(str(config / "secrets").encode(), rendered)

    def test_reject_unsafe_sources(self):
        secrets.store(self.folder, "demo", KEY, TOKEN)
        self.folder.chmod(0o755)
        with self.assertRaises(ValueError):
            secrets.check({"demo": self.site}, self.folder)
        self.folder.chmod(0o700)
        self.path.chmod(0o666)
        with self.assertRaises(ValueError):
            secrets.check({"demo": self.site}, self.folder)
        self.path.chmod(0o444)
        other = self.root / "other"
        os.link(self.path, other)
        with self.assertRaises(ValueError):
            secrets.store(self.folder, "demo", KEY, b"new")
        self.path.unlink()
        self.path.symlink_to(other)
        with self.assertRaises(ValueError):
            secrets.store(self.folder, "demo", KEY, b"new")
        self.assertEqual(other.read_bytes(), TOKEN)

    def test_deployment_metadata_cannot_carry_extra_values(self):
        records = self.output / "deployments"
        records.mkdir(parents=True)
        (records / "demo.failed.json").write_text(json.dumps({"token": TOKEN.decode()}))
        with self.assertRaises(ValueError):
            operations.backup(self.output, self.catalog, self.root / "backups")

    def test_invalid_references(self):
        for keys in (["../FOO_FILE"], ["TOKEN"], [KEY, KEY], [1], {KEY: TOKEN.decode()}):
            with self.assertRaises(ValueError):
                sites.validate("demo", dict(self.site, secret_files=keys))

    def test_no_plaintext_backups(self):
        secrets.store(self.folder, "demo", KEY, TOKEN)
        dest = self.root / "backups"
        for automatic in (True, False):
            path = operations.backup(self.output, self.catalog, dest, automatic=automatic)
            self.assertNotIn(TOKEN, path.read_bytes())
            self.assertEqual(operations.verify(path)["sites"]["demo"], self.site)
        for name in ("PASSWORD", "CUSTOM", "MINISTORE_DEMO_SESSION_TTL_SECONDS"):
            self.file.write_text(json.dumps(dict(self.site, environment={name: TOKEN.decode()})))
            with self.assertRaises(ValueError):
                operations.backup(self.output, self.catalog, dest)
            self.cli("multi-config", success=False)
        self.assertEqual(len(list(dest.iterdir())), 2)


if __name__ == "__main__":
    unittest.main()
