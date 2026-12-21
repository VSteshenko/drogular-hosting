"""Catalog tests require only the Python standard library."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from sites import load, render


class SiteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.site = {"host": "shop.localhost", "target": "mini-store", "port": 8083}

    def write(self, name, data):
        (self.root / (name + ".json")).write_text(json.dumps(data))

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            load(self.root)
        for override in ({"host": "abc;test.localhost"}, {"host": "example.org"},
                         {"port": True}, {"port": 65536}, {"target": "unknown"},
                         {"image": "example:v1"}, {"memory_mb": -1}, {"typo": 0},
                         {"environment": {"MINISTORE_DEMO_PUBLIC_ORIGIN": "wrong"}}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.write("shop", {**self.site, **override})
                load(self.root)

    def test_duplicate_hosts_and_keys(self):
        self.write("one", self.site)
        self.write("two", self.site)
        with self.assertRaisesRegex(ValueError, "duplicate host"):
            load(self.root)
        (self.root / "two.json").write_text('{"port":80,"port":81}')
        with self.assertRaisesRegex(ValueError, "duplicate key"):
            load(self.root)

    def test_custom_image_and_site_removal(self):
        self.write("shop", self.site)
        self.write("extra", {"image": "demo:v1", "host": "extra.localhost",
                             "port": 8089, "health_path": "/ready"})
        output = self.root / "output"
        render(load(self.root), output)
        services = json.loads((output / "compose.json").read_text())["services"]
        self.assertEqual(services["extra"]["healthcheck"]["test"][-1], "http://127.0.0.1:8089/ready")
        self.assertEqual(services["shop"]["environment"]["MINISTORE_DEMO_PUBLIC_ORIGIN"],
                         "https://shop.localhost")
        (self.root / "shop.json").unlink()
        render(load(self.root), output)
        for file in ("hosts", "nginx/hosts.conf", "compose.json"):
            self.assertNotIn("shop", (output / file).read_text())


if __name__ == "__main__":
    unittest.main()
