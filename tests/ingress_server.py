"""Full server lifecycle on disposable loopback ports and an internal CA."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from layout import ServerLayout
from sites import ROOT
import deploy
import ingress_server as server
import operations
import sites


class ServerGuards(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.layout = ServerLayout(Path(tmp.name).resolve())
        self.layout.initialize()
        self.catalog = sites.load(self.layout.sites)
        self.domains = {"website": "www.example.org"}
        (self.layout.config / "ingress.json").write_text(json.dumps({"domains": self.domains}))
        self.settings = {"ca": "staging", "accept_tos": True, "email": "operator@example.org",
                         "public_ipv4": "8.8.8.8", "bind_ipv4": "10.1.2.3"}
        self.config = self.layout.config / "acme.json"
        self.config.write_text(json.dumps(self.settings))
        self.path = self.layout.state / "ingress.yaml"

    def test_no_publication_without_preflight(self):
        for change in ({"ca": "typo"}, {"accept_tos": False}, {"bind_ipv4": "0.0.0.0"},
                       {"public_ipv4": "127.0.0.1"}, {"ca": "production", "email": ""}):
            self.config.write_text(json.dumps(dict(self.settings, **change)))
            with self.assertRaises(ValueError):
                server.settings(self.layout)
        self.config.write_text(json.dumps(self.settings))
        with patch.object(server.ingress_check, "report", return_value={"ready": False}), patch.object(
                server, "execute", side_effect=AssertionError), self.assertRaisesRegex(ValueError, "preflight"):
            server.manage(self.layout, [], "ingress-enable")
        self.assertFalse(self.path.exists())

    def test_failed_live_probe_restores_bundle_and_routes(self):
        state = self.layout.state
        old = state / "tls/bundle-before"
        old.mkdir(parents=True)
        server.acme.switch(state, old)
        config = state / "nginx/ingress.conf"
        config.parent.mkdir(exist_ok=True)
        config.write_text("previous routes")
        observed = []

        def probe(*args):
            bundle = (state / "tls/public").resolve(strict=True)
            observed.append((bundle, config.read_text()))
            if bundle != old:
                raise ValueError("live probe failed")

        with patch.object(server, "obtain"), patch.object(server, "execute"), patch.object(
                server, "check_https", side_effect=probe), patch.object(server.time, "sleep"), self.assertRaisesRegex(
                ValueError, "live probe failed"):
            server.rotate(self.layout, [], dict(self.settings, domains=self.domains), self.catalog, None)
        self.assertNotEqual(observed[0][1], "previous routes")
        self.assertEqual(observed[1:], [(old, "previous routes")] * 2)
        self.assertEqual(list(old.parent.glob("bundle-*")), [old])

    def test_config_write_preserves_unrelated_files(self):
        target = self.layout.state / "nginx/ingress.conf"
        target.with_suffix(".pending").symlink_to(self.config)
        before = self.config.read_bytes()
        server.acme.replace(target, "new routes")
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(target.read_text(), "new routes")

    def test_invalid_overlay_never_counts_as_private(self):
        for header in ("# null", "# {}", "# []", "{}"):
            self.path.write_text(header + "\nservices: {}\n")
            with self.assertRaises(ValueError):
                server.guard(self.layout, self.catalog)
        command = ["docker", "compose", "-p", "drogular-hosting-server"]
        with patch.object(server, "execute") as execute:
            server.manage(self.layout, command, "ingress-disable")
            execute.assert_called_once_with(command, "up", "-d", "--wait", "--wait-timeout", "75")
        self.assertFalse(self.path.exists())

    def test_generated_nginx_drift(self):
        record = server.desired(self.layout, self.catalog)
        self.path.write_text(server.overlay(record, self.catalog))
        files = server.nginx_files(self.layout, self.catalog, record, False)
        for path, content in files.items():
            path.write_text(content)
        server.guard(self.layout, self.catalog)
        for path, content in files.items():
            path.write_text(content + "# drift\n")
            with self.assertRaisesRegex(ValueError, "Ingress changed"):
                server.guard(self.layout, self.catalog)
            report = server.ingress_monitor.collect("server", self.catalog, self.layout, [])
            self.assertIn("ingress.routes_changed", report["critical"])
            path.write_text(content)

    def test_real_ca_separation(self):
        for ca in ("staging", "production"):
            self.config.write_text(json.dumps(dict(self.settings, ca=ca)))
            (self.layout.config / "staging-roots.pem").write_text("staging fixture")
            record = server.desired(self.layout, self.catalog)
            rendered = server.overlay(record, self.catalog)
            self.assertIn("10.1.2.3:80:9081", rendered)
            self.assertIn("127.0.0.1:443:8443", rendered)
            self.assertNotIn("operator@", rendered)
            with tempfile.TemporaryDirectory() as temp, patch.object(server.acme, "issue") as issue:
                server.obtain(self.layout, [], record, Path(temp), set(self.domains.values()))
                args = issue.call_args.args
                self.assertEqual(args[5], self.layout.acme / ca)
                self.assertEqual(args[7], server.DIRECTORIES[ca])
                self.assertEqual(args[4] is None, ca == "production")

    def test_production_compose_without_publishing(self):
        record = server.desired(self.layout, self.catalog)
        sites.render(self.catalog, self.layout.state)
        self.path.write_text(server.overlay(record, self.catalog))
        output = subprocess.check_output(
            ["docker", "compose", "--env-file", ".env.production.example",
             "-f", "compose.multisite.yaml", "-f", self.layout.state / "compose.json",
             "-f", self.path, "config", "--format", "json"], cwd=ROOT,
            env=dict(os.environ, MULTI_DIR=str(self.layout.state)))
        services = json.loads(output)["services"]
        self.assertEqual(set(services), {"nginx", "website", "mini-store"})
        self.assertEqual({(p["host_ip"], int(p["published"]), p["target"])
                          for p in services["nginx"]["ports"]},
                         {("127.0.0.1", 80, 8081), ("127.0.0.1", 443, 8443),
                          ("10.1.2.3", 80, 9081), ("10.1.2.3", 443, 9443)})
        self.assertNotIn("ports", services["mini-store"])
        self.assertNotIn("ports", services["website"])

    def test_monitor_refreshes_compose_files(self):
        command = ["docker", "compose"]
        overlay = ["-f", str(self.path)]
        self.path.write_text("test")
        with patch.object(operations, "collect", return_value={}) as collect, patch.object(
                operations.host_metrics, "collect", return_value={"critical": [], "warnings": []}), patch.object(
                operations.ingress_monitor, "collect", return_value={"critical": [], "warnings": []}):
            operations.sample(command, self.layout.state, self.layout.sites, self.layout)
            self.assertEqual(collect.call_args.args[0], command + overlay)
            self.path.unlink()
            operations.sample(command + overlay, self.layout.state, self.layout.sites, self.layout)
            self.assertEqual(collect.call_args.args[0], command)

    def test_public_failure_rejects_candidate(self):
        record = server.desired(self.layout, self.catalog)
        self.path.write_text(server.overlay(record, self.catalog))
        (self.layout.state / "tls/public").mkdir()
        info = {"Image": "test-id", "Config": {"Image": "test-image"},
                "State": {"Health": {"Status": "healthy"}}}
        with patch.object(deploy, "running", return_value="container"), patch.object(
                deploy, "inspect", return_value=info), patch.object(deploy, "check_https"), patch.object(
                server, "check_https", side_effect=ValueError("public route failed")), self.assertRaisesRegex(
                ValueError, "public route failed"):
            deploy.verify([], "website", "test-image", "test-id", self.layout.state, self.catalog["website"])


class ServerIngress(unittest.TestCase):
    def test_server(self):
        with tempfile.TemporaryDirectory() as work:
            layout = ServerLayout(Path(work).resolve())
            project = "drogular-ingress-test-" + str(os.getpid())
            def make(action, *args, fail=False):
                result = subprocess.run(["make", "-s", "--no-print-directory", action, "LAYOUT=server",
                                         f"SERVER_ROOT={layout.base}", "multi_project=" + project,
                                         "multi_extra=-f tests/compose.https.yaml", *args],
                                        cwd=ROOT, text=True, stdout=subprocess.PIPE)
                self.assertEqual(result.returncode != 0, fail, action)
                return result.stdout
            make("server-init")
            routes = layout.config / "ingress.json"
            domains = {"website": "www.example.org", "mini-store": "shop.example.org"}
            routes.write_text(json.dumps({"domains": domains}))
            (layout.config / "acme.json").write_text('{"ca":"pebble"}')
            try:
                make("multi-up")
                self.assertEqual(json.loads(make("ingress-status"))["mode"], "private")
                self.assertEqual(json.loads(make("ingress-challenge"))["mode"], "challenge")
                first = json.loads(make("tls-issue"))["certificates"]
                self.assertEqual(set(first), set(domains.values()))
                self.assertEqual(first, json.loads(make("tls-renew"))["certificates"])
                make("server-tls", "FORCE=1")
                second = json.loads(make("tls-status"))["certificates"]
                self.assertNotEqual(first, second)
                self.assertEqual(json.loads(make("tls-history"))[0]["action"], "tls-renew")
                self.assertEqual(json.loads(make("ingress-monitor"))["critical"], [])
                sample = json.loads(make("monitor-watch", "COUNT=1"))
                self.assertEqual(sample["ingress"]["sites"]["website"]["http"], 200)
                make("multi-up")
                self.assertEqual(second, json.loads(make("tls-status"))["certificates"])
                public = layout.state / "nginx/ingress.conf"
                original = public.read_text()
                public.write_text(original + "# unexpected change\n")
                make("multi-config", fail=True)
                make("tls-renew", fail=True)
                public.write_text(original)
                routes.write_text(json.dumps({"domains": {"website": "other.example.org"}}))
                self.assertTrue(json.loads(make("ingress-status"))["changed"])
                make("multi-config", fail=True)
                make("tls-renew", fail=True)
                make("ingress-disable")
                self.assertFalse((layout.state / "tls/public").exists())
                self.assertEqual(json.loads(make("ingress-status"))["mode"], "private")
                make("monitor")
            finally:
                make("multi-down")


if __name__ == "__main__":
    unittest.main()
