"""Offline release and failure-path tests for the server bootstrap."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bootstrap as b
from sites import ROOT


class Bootstrap(unittest.TestCase):
    def setUp(self):
        machine = patch("platform.machine", return_value="aarch64")
        machine.start()
        self.addCleanup(machine.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.layout = b.ServerLayout(self.root / "host")
        self.tag = "v0.5.0"
        self.data = {"version": self.tag, "platform": "linux/arm64", "hosting": "a" * 40,
                     "website": b.website_lock.update(ROOT),
                     "images": {name: f"ghcr.io/vsteshenko/drogular-hosting/{name}@sha256:" + "b" * 64
                                for name in b.TARGETS}}
        self.metadata = self.root / "release.json"
        self.metadata.write_text(json.dumps(self.data))
        self.archive = self.root / f"drogular-hosting-{self.tag}.tar.gz"
        self.pack()
        env = patch.dict(os.environ, {"SERVER_ROOT": str(self.layout.base), "VERSION": self.tag,
                                      "RELEASE_DIR": str(self.root), "BOOTSTRAP_TEST": "0"})
        env.start()
        self.addCleanup(env.stop)
        for name, result in (("check_host", []), ("containers", ""), ("pull", None)):
            mock = patch.object(b, name, return_value=result)
            mock.start()
            self.addCleanup(mock.stop)

    def pack(self, extra=None):
        prefix = f"drogular-hosting-{self.tag}/"
        with tarfile.open(self.archive, "w:gz", pax_headers={"comment": self.data["hosting"]}) as tar:
            for name in (*b.website_lock.EXAMPLES, "website.lock", "compose.yaml",
                         "compose.multisite.yaml", "sites"):
                tar.add(ROOT / name, prefix + name)
            if extra:
                tar.addfile(extra)
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        Path(str(self.archive) + ".sha256").write_text(f"{digest}  {self.archive.name}\n")

    def test_plan_is_read_only(self):
        result = b.bootstrap("server-plan")
        self.assertTrue(result["ready"])
        self.assertEqual(result["release"], self.data)
        self.assertFalse(self.layout.base.exists())
        b.pull.assert_not_called()

    def test_domain_plan_never_activates(self):
        self.layout.initialize()
        path = self.layout.config / "ingress.json"
        path.write_text('{"domains":{"website":"web.example.org"}}')
        plan = b.bootstrap("server-plan")
        self.assertEqual(plan["ingress"]["mode"], "private")
        self.assertEqual(plan["ingress"]["domains"], {"website": "web.example.org"})
        self.assertFalse((self.layout.state / "ingress.yaml").exists())
        path.write_text('{"domains":{"missing":"web.example.org"}}')
        self.assertIn("invalid ingress configuration", b.bootstrap("server-plan")["blockers"])
        b.pull.assert_not_called()

    def test_plan_probes_secret_without_exposing_it(self):
        b.check_host.side_effect = lambda sandbox: []
        self.layout.initialize()
        path = self.layout.sites / "website.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), secret_files=["AUTH_FILE"])))
        self.assertIn("missing or unsafe secret files", b.bootstrap("server-plan")["blockers"])
        b.site_secrets.store(self.layout.config / "secrets", "website", "AUTH_FILE", b"private-fixture")
        plan = b.bootstrap("server-plan")
        self.assertTrue(plan["ready"])
        self.assertNotIn("private-fixture", json.dumps(plan))

    def test_invalid_metadata(self):
        for key, value in (("version", "v0.6.0"), ("platform", "linux/amd64"),
                           ("hosting", "d" * 40), ("website", "d" * 40),
                           ("images", {**self.data["images"], "website": "foreign:latest"})):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.metadata.write_text(json.dumps({**self.data, key: value}))
                b.bootstrap("server-up")
        b.pull.assert_not_called()

    @patch("platform.machine", return_value="x86_64")
    def test_amd64_release(self, machine):
        with self.assertRaisesRegex(ValueError, "does not support"):
            b.bootstrap("server-up")
        b.pull.assert_not_called()
        metadata = self.data.copy()
        arm = metadata.pop("images")
        del metadata["platform"]
        amd = {k: v[:-64] + "c"*64 for k, v in arm.items()}
        metadata["platforms"] = {"linux/arm64": arm, "linux/amd64": amd}
        self.metadata.write_text(json.dumps(metadata))
        plan = b.bootstrap("server-plan")
        self.assertEqual(plan["release"]["images"], amd)
        self.assertEqual(plan["release"]["platform"], "linux/amd64")

    def test_checksum(self):
        self.archive.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "checksum"):
            b.bootstrap("server-up")

    def test_archive_escape_and_symlink(self):
        link = tarfile.TarInfo("drogular-hosting-v0.5.0/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "/tmp"
        for item in (tarfile.TarInfo("drogular-hosting-v0.5.0/../escape"), link):
            self.pack(item)
            with self.assertRaisesRegex(ValueError, "Unsafe"):
                b.bootstrap("server-plan")

    def test_conflicting_pin(self):
        self.layout.initialize()
        pin = self.layout.state / "deployments/website.json"
        pin.write_text('{"target":"website","current":{}}')
        with self.assertRaisesRegex(ValueError, "conflicts"):
            b.bootstrap("server-up")
        b.pull.assert_not_called()

    def test_existing_project(self):
        b.containers.return_value = "1234"
        self.assertFalse(b.bootstrap("server-plan")["ready"])
        with self.assertRaisesRegex(ValueError, "existing project"):
            b.bootstrap("server-up")
        b.pull.assert_not_called()

    def test_failed_pull(self):
        b.pull.side_effect = subprocess.CalledProcessError(1, ["docker", "pull"])
        with self.assertRaises(subprocess.CalledProcessError):
            b.bootstrap("server-up")
        self.assertFalse(self.layout.base.exists())

    def test_blocked_host(self):
        b.check_host.return_value = ["engine_platform"]
        with self.assertRaisesRegex(ValueError, "engine_platform"):
            b.bootstrap("server-up")
        b.pull.assert_not_called()

    def test_status_before_install(self):
        self.assertFalse(b.bootstrap("server-status")["installed"])
        self.assertFalse(self.layout.base.exists())

    def test_test_mode_never_uses_root(self):
        with self.assertRaises(ValueError):
            b.project(b.ServerLayout("/"), True)

    def test_health_failure_restores_files(self):
        self.layout.initialize()
        state = self.layout.state
        (state / "hosts").write_text("previous")
        services = {name: {"image": ref} for name, ref in self.data["images"].items()}
        services["nginx"] = {"image": "nginx@sha256:" + "c" * 64}
        with patch.object(b, "run") as run, patch.object(b, "status", return_value={"healthy": False}), \
                patch.object(b.deploy, "command", return_value=json.dumps({"services": services})):
            with self.assertRaisesRegex(ValueError, "health"):
                b.bootstrap("server-up")
            self.assertEqual(run.call_args.args[-1], "down")
        self.assertEqual((state / "hosts").read_text(), "previous")
        self.assertFalse((state / "compose.json").exists())
        self.assertFalse(list((state / "deployments").glob("*.json")))
        self.assertFalse((self.layout.code / "current").is_symlink())
        self.assertFalse((self.layout.code / "releases" / self.tag).exists())


if __name__ == "__main__":
    unittest.main()
