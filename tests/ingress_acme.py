"""Real local ACME orders plus fault injection. No public CA or DNS changes."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ingress_acme as acme
import ingress_preview as preview
import ingress_nginx
import ingress_monitor
import sites

DOMAINS = {"website": "www.example.org", "mini-store": "shop.example.org"}


class Lifecycle(unittest.TestCase):
    @patch.object(acme.time, "sleep")
    @patch.object(acme, "served")
    @patch.object(preview, "verify")
    def test_reload_requires_stable_routes(self, verify, served, sleep):
        handshake = subprocess.CalledProcessError(35, "curl")
        verify.side_effect = [None, handshake, preview.PendingRedirect(), None, None]
        acme.verify_reload(None, DOMAINS, "bundle")
        self.assertEqual(served.call_count, 5)
        verify.side_effect = handshake
        with self.assertRaises(subprocess.CalledProcessError):
            acme.verify_reload(None, DOMAINS, "bundle")

    def test_lock_and_timer(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            with preview.locked(root):
                with self.assertRaises(BlockingIOError), preview.locked(root):
                    self.fail("overlapping activation")
            units = acme.timer_plan(root)
            self.assertIn("FORCE=0 tls-renew", units["drogular-preview-acme.service"])
            self.assertIn("Persistent=true", units["drogular-preview-acme.timer"])
            if sys.platform == "linux" and shutil.which("systemd-analyze"):
                for name, text in units.items():
                    (root / name).write_text(text)
                subprocess.run(["systemd-analyze", "verify", *(root / n for n in units)], check=True)

    @patch.object(ingress_nginx, "ports", return_value=ingress_nginx.ports(ephemeral=True))
    @patch.object(acme.ingress, "mappings", return_value=DOMAINS)
    @patch.dict(os.environ, {"FORCE": "0", "SITES_DIR": str(sites.ROOT / "sites")})
    def test_orders(self, _domains, _ports):
        with tempfile.TemporaryDirectory(prefix="acme-test-") as tmp:
            root = Path(tmp).resolve()
            try:
                acme.manage(root, "tls-issue")
                stage = preview.active(root)
                link = stage / "tls/public"
                initial = acme.status(stage, DOMAINS)
                self.assertFalse(any(info["due"] for info in initial.values()))
                with patch.object(acme, "obtain", side_effect=AssertionError("premature renewal")):
                    acme.manage(root, "tls-renew")
                with patch.object(acme, "RENEW_BEFORE", 100 * 86400):
                    acme.manage(root, "tls-renew")
                renewed = acme.status(stage, DOMAINS)
                for host in DOMAINS.values():
                    self.assertNotEqual(initial[host]["serial"], renewed[host]["serial"])
                good = link.resolve()
                self.assertEqual(len(list(stage.glob("tls/bundle-*"))), 1)
                with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                    acme.validate(good / "website", "wrong.example.org", good / "root.pem")
                bad = root / "bad"
                bad.mkdir()
                shutil.copyfile(good / "website/cert.pem", bad / "cert.pem")
                shutil.copyfile(good / "mini-store/key.pem", bad / "key.pem")
                with self.assertRaisesRegex(ValueError, "key differ"):
                    acme.validate(bad, DOMAINS["website"], good / "root.pem")

                def copy_good(stage, candidate, domains, selected):
                    shutil.copytree(good, candidate, dirs_exist_ok=True)

                def fail_reload(stage):
                    if link.resolve() != good:
                        raise ValueError("forced reload error")
                    real_reload(stage)

                real_reload = acme.reload
                os.environ["FORCE"] = "1"
                with patch.object(acme, "obtain", copy_good), patch.object(acme, "reload", fail_reload):
                    with self.assertRaisesRegex(ValueError, "forced reload"):
                        acme.manage(root, "tls-renew")
                self.assertEqual(link.resolve(), good)
                preview.compose(stage, "stop", "pebble")
                with self.assertRaises(subprocess.CalledProcessError):
                    acme.manage(root, "tls-renew")
                self.assertEqual(link.resolve(), good)
                self.assertEqual(acme.status(stage, DOMAINS), renewed)
                events = ingress_monitor.history(root)
                self.assertEqual([event["outcome"] for event in events],
                                 ["failed", "failed", "ok", "ok"])
                with patch.object(preview, "active", return_value=stage):
                    report = ingress_monitor.collect("preview", sites.load(sites.ROOT / "sites"))
                self.assertFalse(report["critical"])
                self.assertIn("ingress.website.acme_failed", report["warnings"])
                self.assertEqual(report["sites"]["mini-store"]["http"], 200)
                acme.served(stage, DOMAINS, good)
                preview.verify(stage)
            finally:
                preview.disable(root)
            self.assertEqual(ingress_monitor.history(root), events)


if __name__ == "__main__":
    unittest.main()
