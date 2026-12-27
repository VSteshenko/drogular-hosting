"""Rehearse routing against real applications, without public DNS or a CA."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ingress_nginx as nginx
import ingress_preview as preview
import sites

WEB = "www.example.org"
STORE = "store.example.org"
DOMAINS = {"website": WEB, "mini-store": STORE}


class Routing(unittest.TestCase):
    def test_bindings(self):
        for address in ("127.0.0.1", "0.0.0.0", "::", "invalid"):
            with self.assertRaises(ValueError):
                nginx.ports(address)
        bindings = nginx.ports("10.0.0.2")
        for mapping in ("127.0.0.1:80:8081", "127.0.0.1:443:8443",
                        "10.0.0.2:80:9081", "10.0.0.2:443:9443"):
            self.assertIn(mapping, bindings)

    def rejected(self, stage, host):
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            preview.request(stage, host, "/", "/dev/null", "-k", "--no-show-error")
        self.assertEqual(failure.exception.returncode, 35)

    @patch.object(nginx, "ports", return_value=nginx.ports(ephemeral=True))
    def test_preview(self, _ports):
        with tempfile.TemporaryDirectory(prefix="ingress-test-") as tmp:
            root = Path(tmp)
            catalog = sites.load(sites.ROOT / "sites")
            try:
                preview.enable(root, catalog, DOMAINS, set())
                self.rejected(preview.active(root), WEB)
                self.assertEqual(preview.request(preview.active(root), WEB, "/.well-known/acme-challenge/missing",
                                                None, "-o", "/dev/null", "-w", "%{http_code}"), "404")
                preview.enable(root, catalog, DOMAINS, set(DOMAINS))
                live = preview.active(root)

                def status(host, path, *options):
                    name = "website" if host == WEB else "mini-store"
                    cert = live / "tls" / name / "cert.pem"
                    return preview.request(live, host, path, cert, "-o", "/dev/null",
                                           "-w", "%{http_code}", *options)

                for host in (WEB, STORE):
                    for path in ("/healthz", "/health/ready", "/__drogular/diagnostics"):
                        self.assertEqual(status(host, path), "404")
                self.assertEqual(status(WEB, "/", "-H", "Host: " + STORE), "421")
                self.assertEqual(status(STORE, "/__drogular/assets/ui.css"), "200")
                self.assertEqual(status(WEB, "/__drogular/assets/ui.css"), "404")
                for origin, expected in ((STORE, "302"), (WEB, "403")):
                    self.assertEqual(status(STORE, "/demo/start", "-X", "POST", "-H",
                                            "Origin: https://" + origin), expected)
                for unknown in ("unknown.example.org", "website.localhost"):
                    self.rejected(live, unknown)
                    self.assertEqual(preview.request(live, unknown, "/", None, "-o", "/dev/null",
                                                     "-w", "%{http_code}"), "404")
                # Fail after Compose has switched. Rollback must serve the old certificate.
                verify = preview.verify

                def fail_candidate(stage):
                    if stage != live:
                        raise ValueError("forced probe failure")
                    verify(stage)

                with patch.object(preview, "verify", fail_candidate):
                    with self.assertRaisesRegex(ValueError, "forced probe failure"):
                        preview.enable(root, catalog, {"website": WEB}, {"website"})
                self.assertEqual(preview.active(root), live)
                self.assertEqual(status(STORE, "/demo"), "200")
                preview.enable(root, catalog, {"website": WEB}, {"website"})
                self.rejected(preview.active(root), STORE)
                self.assertEqual(preview.request(preview.active(root), STORE, "/", None, "-o", "/dev/null",
                                                 "-w", "%{http_code}"), "404")
            finally:
                preview.disable(root)
            self.assertIsNone(preview.active(root))


if __name__ == "__main__":
    unittest.main()
