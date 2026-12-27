"""Offline domain planning against temporary catalogs."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from layout import ServerLayout
from sites import ROOT
from ingress import domain, plan


class IngressTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.layout = ServerLayout(temp.name)
        self.layout.initialize()
        self.path = self.layout.config / "ingress.json"

    def preview(self):
        return plan(self.layout.sites, self.path)

    def write(self, domains):
        self.path.write_text(json.dumps({"domains": domains}))

    def test_private_defaults(self):
        private = self.preview()
        self.assertFalse(self.path.exists())
        self.write({})
        self.assertEqual(private, self.preview())
        for site in private["sites"]:
            self.assertEqual(site["visibility"], "private")
            self.assertIsNone(site["public_host"])
            self.assertIsNone(site["https_origin"])

    def test_single_site(self):
        (self.layout.sites / "mini-store.json").unlink()
        self.write({"website": "drogular.org"})
        self.assertEqual([s["id"] for s in self.preview()["sites"]], ["website"])

    def test_mixed_and_full(self):
        self.write({"website": "Drogular.ORG"})
        store, website = self.preview()["sites"]
        self.assertEqual(store["visibility"], "private")
        self.assertEqual(website, {"id": "website", "local_host": "website.localhost",
                                  "visibility": "public", "public_host": "drogular.org",
                                  "https_origin": "https://drogular.org"})
        self.write({"website": "drogular.org", "mini-store": "store.drogular.org"})
        store, website = self.preview()["sites"]
        self.assertEqual(store["local_host"], "store.localhost")
        self.assertEqual(store["https_origin"], "https://store.drogular.org")

    def test_invalid_configuration(self):
        for raw in ('', '{', '[]', '{}', '{"domains":null}', '{"domains":[]}',
                    '{"domains":{},"extra":1}', '{"domains":{},"domains":{}}',
                    '{"domains":{"website":"a.org","website":"b.org"}}',
                    '{"domains":{"missing":"a.org"}}',
                    '{"domains":{"website":"a.org","mini-store":"A.ORG"}}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.path.write_text(raw)
                self.preview()

    def test_names(self):
        maximum = ".".join(["a"*63]*3 + ["b"*61])
        self.assertEqual(domain(maximum), maximum)
        self.assertEqual(domain("1-A.org"), "1-a.org")
        for value in (maximum+"a", "a"*64+".org", None, True, 1, [], "", "localhost",
                      "a.LOCALHOST", "127.0.0.1", "::1", "a.123", "a.org:80",
                      "https://a.org", "a.org/", "*.org", " a.org", "a.org\n",
                      "a..org", "-a.org", "a-.org", "a.org.", "a_b.org", "K.org"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                domain(value)

    def test_reject_symlink_and_invalid_catalog(self):
        self.path.symlink_to("missing")
        with self.assertRaises(ValueError):
            self.preview()
        self.path.unlink()
        (self.layout.sites / "website.json").write_text("{}")
        with self.assertRaises(ValueError):
            self.preview()

    def test_server_cli_read_only(self):
        def run():
            env = dict(os.environ, LAYOUT="server", SERVER_ROOT=str(self.layout.base),
                       MULTI_DIR=str(self.layout.state), SITES_DIR=str(self.layout.sites))
            return subprocess.run([sys.executable, "-B", ROOT / "scripts/ingress.py"],
                                  env=env, capture_output=True, text=True)

        def snapshot():
            return {p: (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                    for p in self.layout.base.rglob("*")}

        self.write({"website": "drogular.org"})
        before = snapshot()
        result = run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), self.preview())
        self.assertEqual(run().stdout, result.stdout)
        self.assertEqual(snapshot(), before)
        self.write({"website": "drogular.org", "mini-store": "bad"})
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("mini-store", result.stderr)


if __name__ == "__main__":
    unittest.main()
