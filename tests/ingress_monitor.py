"""Public monitoring without a live resolver, public service or Docker."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import ssl
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import dashboard
import ingress_monitor as monitor
import operations
import sites

IP = "8.8.8.8"
HOST = "www.example.org"


class Monitoring(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.catalog = sites.load(sites.ROOT / "sites")
        for mock in (patch.dict(os.environ, {"PUBLIC_IPV4": IP, "INGRESS_MONITOR": "public",
                                             "COUNT": "1"}, clear=True),
                     patch.object(monitor.ingress, "mappings", return_value={"website": HOST})):
            mock.start()
            self.addCleanup(mock.stop)

    def test_dns(self):
        for a, aaaa, expected in (([IP], [], "ok"), ([], [], "drift"),
                                  ([IP, "192.0.2.1"], [], "drift"), ([IP], ["::1"], "drift"),
                                  (ValueError("NXDOMAIN"), [], "error")):
            with patch.object(monitor.ingress_check, "resolve", side_effect=[a, aaaa]):
                answer = monitor.dns(HOST, IP)
                self.assertEqual(answer["status"], expected)
                if expected == "error":
                    self.assertEqual(answer["errors"]["A"], "NXDOMAIN")

    def test_no_unintended_connections(self):
        with patch.object(monitor, "probe", side_effect=AssertionError), patch.object(
                monitor.ingress_check, "resolve", side_effect=[[IP], []]):
            del os.environ["PUBLIC_IPV4"]
            self.assertIn("ingress.public_ipv4", monitor.collect("public", self.catalog)["critical"])
            self.assertIn("ingress.website.dns_unverified", monitor.collect("dns", self.catalog)["warnings"])

    @patch.object(monitor, "dns", return_value={"status": "drift"})
    @patch.object(monitor, "probe")
    def test_pin_and_tls_failure(self, probe, dns):
        error = ssl.SSLCertVerificationError()
        error.verify_code = 10
        probe.side_effect = error
        result = monitor.collect("public", self.catalog)
        probe.assert_called_once_with(HOST, "/", IP, 443, None)
        self.assertEqual(result["sites"]["website"]["tls"], "expired")
        self.assertEqual(result["critical"], ["ingress.website.dns", "ingress.website.tls"])

    @patch.object(monitor.socket, "create_connection")
    @patch.object(monitor.ssl, "create_default_context")
    @patch.object(monitor.http.client, "HTTPResponse")
    @patch.object(monitor.time, "time", return_value=0)
    def test_expiry(self, clock, response, context, connect):
        conn = context.return_value.wrap_socket.return_value.__enter__.return_value
        conn.getpeercert.return_value = {"notAfter": "test", "serialNumber": "123"}
        response.return_value.__enter__.return_value.status = 200
        for days, state in ((31, "ok"), (30, "warning"), (7, "critical")):
            with patch.object(ssl, "cert_time_to_seconds", return_value=days * 86400):
                row = monitor.probe(HOST, "/", IP, 443, None)
                self.assertEqual(row["tls"], state)
                self.assertEqual(row["http"], 200)
                self.assertEqual(row["days_left"], days)

    @patch.object(operations, "collect", return_value={"nginx": {"healthy": True}})
    @patch.object(monitor, "dns", return_value={"status": "ok"})
    @patch.object(monitor, "probe")
    def test_sample_history_and_dashboard(self, probe, dns, containers):
        probe.return_value = {"http": 200, "tls": "warning", "days_left": 25}
        with redirect_stdout(io.StringIO()):
            operations.watch([], self.root, sites.ROOT / "sites")
        out = io.StringIO()
        with redirect_stdout(out):
            operations.history(self.root)
        record, = json.loads(out.getvalue())
        self.assertEqual(record["status"], "warning")
        self.assertTrue(record["healthy"])
        record["host"] = dict(warnings=[], cpu_percent=None, memory=None, uptime_seconds=None,
                              docker=None, backups=None, disks={})
        screen = dashboard.render(record, "local", 5, 110, None, False)
        self.assertIn("www.example.org  DNS ok  HTTP 200  TLS warning 25d", screen)
        self.assertIn("ingress.website.expiry", screen)
        probe.return_value = {"http": 503, "tls": "ok"}
        failed = operations.sample([], self.root, sites.ROOT / "sites")
        self.assertFalse(failed["healthy"])
        self.assertIn("ingress.website.https", failed["critical"])
        del os.environ["INGRESS_MONITOR"]
        self.assertNotIn("ingress", operations.sample([], self.root, sites.ROOT / "sites"))

    def test_event_history(self):
        self.assertEqual(monitor.history(self.root), [])
        for outcome in ("failed", "ok"):
            monitor.journal(self.root / "stage", "tls-renew", {HOST}, outcome)
        self.assertEqual(monitor.history(self.root, session="other"), [])
        event, = monitor.history(self.root, 1)
        self.assertEqual(event["outcome"], "ok")
        self.assertEqual(set(event), {"timestamp", "action", "hosts", "outcome"})


if __name__ == "__main__":
    unittest.main()
