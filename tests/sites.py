"""Catalog tests require only the Python standard library."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from sites import load, render, route_id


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
                         {"cpus": 0}, {"cpus": -1}, {"cpus": 0.001}, {"cpus": True},
                         {"cpus": "0.5"}, {"cpus": float("inf")}, {"cpus": float("nan")},
                         {"pids": 0}, {"tmp_mb": -1}, {"internal": "true"},
                         {"environment": {"MINISTORE_DEMO_PUBLIC_ORIGIN": "wrong"}}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.write("shop", {**self.site, **override})
                load(self.root)

    def test_resource_changes_do_not_change_routes(self):
        self.write("shop", self.site)
        before = load(self.root)
        self.write("shop", {**self.site, "cpus": 0.25, "memory_mb": 384, "pids": 48, "tmp_mb": 8})
        after = load(self.root)
        self.assertEqual(route_id(before), route_id(after))
        for catalog, cpu, memory, pids, tmp in ((before, 0.5, "512m", 64, 32),
                                                (after, 0.25, "384m", 48, 8)):
            render(catalog, self.root / "output")
            service = json.loads((self.root / "output/compose.json").read_text())["services"]["shop"]
            self.assertEqual((service["cpus"], service["mem_limit"], service["pids_limit"]),
                             (cpu, memory, pids))
            self.assertIn(f"size={tmp}m,", service["tmpfs"][0])

    def test_routes_readable_with_private_umask(self):
        self.write("shop", self.site)
        output = self.root / "output"
        previous = os.umask(0o077)
        try:
            render(load(self.root), output)
        finally:
            os.umask(previous)
        for path, mode in ((output, 0o700), (output / "nginx", 0o755),
                           (output / "nginx/hosts.conf", 0o644)):
            self.assertEqual(path.stat().st_mode & 0o777, mode)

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
