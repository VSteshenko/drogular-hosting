"""Portable service lifecycle and maintenance tests. Never call host systemctl."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import maintenance
import services
from layout import ServerLayout
from sites import load, route_id


class Services(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.layout = ServerLayout(Path(temp.name).resolve())
        self.folder = services.directory(self.layout)
        env = patch.dict(os.environ, {"SERVICE_USER": "operator", "UPDATE_SITES": ""})
        env.start()
        self.addCleanup(env.stop)
        ctl = patch.object(services, "ctl", side_effect=AssertionError("Touched live manager"))
        ctl.start()
        self.addCleanup(ctl.stop)

    def test_plan_and_schedule(self):
        plan = services.manage("plan", self.layout)
        self.assertFalse(self.folder.exists())
        self.assertEqual(len(plan["units"]), 7)
        self.assertNotIn(services.UPDATE, plan["enable"])
        self.assertIn("Restart=always", plan["units"][services.MONITOR])
        self.assertIn("Wants=docker.service", plan["units"][services.MONITOR])
        self.assertIn("backup-watch COUNT=1 KEEP=7", plan["units"]["drogular-backup.service"])
        for name, content in plan["units"].items():
            if name.endswith(".timer"):
                self.assertIn("Persistent=true", content)
            else:
                self.assertIn("User=operator", content)
                self.assertIn("LAYOUT=server", content)
                self.assertNotIn("multi-up", content)

    def test_staged_lifecycle(self):
        self.layout.initialize()
        original = self.layout.sites / "website.json"
        services.manage("install", self.layout)
        self.assertEqual(services.manage("install", self.layout)["changed"], [])
        state = services.manage("status", self.layout)
        self.assertTrue(all(info["installed"] for info in state["units"].values()))
        other = self.folder / "other.service"
        other.touch()
        services.manage("uninstall", self.layout)
        self.assertEqual(list(self.folder.iterdir()), [other])
        self.assertTrue(original.exists())
        self.assertEqual(services.manage("uninstall", self.layout)["removed"], [])

    def test_updates_opt_in(self):
        self.layout.initialize()
        os.environ["UPDATE_SITES"] = "website,mini-store"
        enabled = services.manage("install", self.layout)
        self.assertIn(services.UPDATE, enabled["enable"])
        self.assertIn("UPDATE_SITES=website,mini-store", (self.folder / "drogular-update.service").read_text())
        os.environ["UPDATE_SITES"] = "missing"
        with self.assertRaises(ValueError):
            services.manage("install", self.layout)
        os.environ["UPDATE_SITES"] = ""
        self.assertNotIn(services.UPDATE, services.manage("install", self.layout)["enable"])

    def test_reject_unsafe_values(self):
        for user, sites in [("root", []), ("name\nExecStart=bad", []),
                            ("user", ["bad name"]), ("user", ["website", "website"])]:
            with self.assertRaises(ValueError):
                services.generate(user, sites)

    def test_refuse_modified_files_and_symlinks(self):
        self.layout.initialize()
        services.manage("install", self.layout)
        path = self.folder / services.MONITOR
        path.write_text(path.read_text() + "# user edit\n")
        for action in ("install", "uninstall"):
            with self.assertRaises(ValueError):
                services.manage(action, self.layout)
        path.unlink()
        path.symlink_to(self.layout.env)
        with self.assertRaises(ValueError):
            services.manage("uninstall", self.layout)
        self.assertTrue(self.layout.env.is_file())

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("systemd-analyze"), "Linux systemd tools")
    def test_systemd_parser(self):
        for sites in ([], ["website", "mini-store"]):
            units = services.generate("operator", sites)
            services.write_units(self.folder, units)
            subprocess.run(["systemd-analyze", "verify", *map(str, self.folder.iterdir())], check=True)

    def test_update_selection(self):
        self.layout.initialize()
        catalog = load(self.layout.sites)
        with patch("maintenance.deploy.reconcile") as run:
            with self.assertRaises(ValueError):
                maintenance.updates([], catalog)
            run.assert_not_called()
            os.environ["UPDATE_SITES"] = "website"
            maintenance.updates(["compose"], catalog)
            run.assert_called_once_with("site-watch", ["compose"])
            self.assertEqual(os.environ["SITE"], "website")

    def test_tls_stopped_proxy(self):
        with patch("maintenance.deploy.running", return_value=""), redirect_stdout(io.StringIO()):
            maintenance.renew([], self.layout.state, {})
        self.assertFalse(self.layout.state.exists())

    def test_tls_rollback(self):
        self.layout.initialize()
        catalog = load(self.layout.sites)
        tls = self.layout.state / "tls"
        names = ("key.pem", "cert.pem")
        for name in names:
            (tls / name).write_text("original")
        def generate(*args, **kwargs):
            for name in names:
                (Path(kwargs["env"]["MULTI_DIR"]) / "tls" / name).write_text("new")
        info = {"Config": {"Labels": {maintenance.ROUTE_LABEL: route_id(catalog)}}}
        with patch("maintenance.deploy.running", return_value="proxy"), \
                patch("maintenance.deploy.inspect", return_value=info), \
                patch("maintenance.subprocess.run", side_effect=generate), \
                patch("maintenance.reload_proxy") as reload, \
                patch("maintenance.check_certificate", side_effect=ValueError("TLS failure")):
            with self.assertRaisesRegex(ValueError, "TLS failure"):
                maintenance.renew([], self.layout.state, catalog)
        self.assertEqual(reload.call_count, 2)
        for name in names:
            self.assertEqual((tls / name).read_text(), "original")


if __name__ == "__main__":
    unittest.main()
