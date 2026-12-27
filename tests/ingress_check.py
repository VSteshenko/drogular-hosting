"""No DNS, Docker or host port access in readiness tests."""
import errno
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ingress_check as check
import server

PUBLIC = "8.8.8.8"
LOCAL = "10.0.0.2"
PLAN = {"sites": [{"public_host": "example.org"}, {"public_host": None}]}


class Readiness(unittest.TestCase):
    def setUp(self):
        def mock(name, **kwargs):
            item = patch(name, **kwargs)
            self.addCleanup(item.stop)
            return item.start()

        self.answers = {"A": [PUBLIC], "AAAA": []}
        self.rows = ""
        self.error = None
        self.run = mock("server.run", side_effect=self.command)
        self.engine = mock("server.local_engine", return_value=True)
        self.bind = mock("socket.socket").return_value.__enter__.return_value.bind

    def command(self, *args):
        if args[0] == "docker":
            return self.rows, self.error
        self.assertEqual(args[0], "dig")
        self.assertEqual(args[-2], "example.org.")
        kind = args[-1]
        answer = self.answers[kind]
        if isinstance(answer, tuple):
            return answer
        return (";; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 1\n" +
                "".join(f"example.org. 60 IN {kind} {ip}\n" for ip in answer), None)

    def report(self):
        return check.report(PLAN, PUBLIC, LOCAL)

    def test_nat_and_managed(self):
        self.rows = f"{server.PROJECT}|nginx|127.0.0.1:80->8081/tcp, 127.0.0.1:443->8443/tcp"
        result = self.report()
        self.assertTrue(result["ready"])
        self.assertEqual(result["checks"]["loopback_80"]["value"], "managed")
        self.assertEqual(result["checks"]["external"]["value"], "unverified")
        self.bind.assert_any_call((LOCAL, 443))
        self.assertTrue(check.report(PLAN, PUBLIC, PUBLIC)["ready"])

    def test_dns_failures(self):
        for answer in ([], ["192.0.2.1"], [PUBLIC, "192.0.2.1"], (None, "timeout"),
                       (";; status: NXDOMAIN,", None), (";; status: SERVFAIL,", None)):
            with self.subTest(answer=answer):
                self.answers["A"] = answer
                self.assertFalse(self.report()["ready"])
        self.answers["A"] = [PUBLIC]
        for answer in (["2001:db8::1"], (None, "missing"), ("", None)):
            self.answers["AAAA"] = answer
            self.assertFalse(self.report()["ready"])

    def test_invalid_inputs(self):
        for public, bind in (("", ""), (LOCAL, LOCAL), (PUBLIC, "127.0.0.1"),
                             (PUBLIC, "0.0.0.0"), ("::1", LOCAL)):
            self.assertFalse(check.report(PLAN, public, bind)["ready"])
        self.assertFalse(check.report({"sites": []}, PUBLIC, LOCAL)["ready"])

    def test_docker_mappings(self):
        for mapping in ("127.0.0.1:80", "0.0.0.0:443", "[::]:443", LOCAL + ":79-81"):
            self.rows = f"other|nginx|{mapping}->8081/tcp"
            self.assertFalse(self.report()["ready"])
        self.rows = "other|web|10.0.0.3:80->80/tcp"
        self.assertTrue(self.report()["ready"])
        self.error = "timeout"
        self.assertFalse(self.report()["ready"])

    def test_socket_conflict(self):
        def bind(pair):
            if pair == (LOCAL, 443):
                raise OSError(errno.EADDRINUSE, "occupied")
        self.bind.side_effect = bind
        result = self.report()
        self.assertFalse(result["ready"])
        self.assertEqual(result["checks"]["tcp_443"]["value"], "occupied")
        self.assertEqual(result["checks"]["loopback_443"]["status"], "pass")

    def test_empty_mac_listener_report(self):
        self.bind.side_effect = PermissionError()
        self.run.side_effect = None
        self.run.return_value = ("", None)
        with patch.object(sys, "platform", "darwin"):
            self.assertEqual(check.probe(LOCAL, 80), "unknown")

    def test_unprivileged_probes(self):
        self.bind.side_effect = PermissionError()
        self.run.side_effect = None
        for platform, output in (("linux", "LISTEN 0 128 0.0.0.0:443 0.0.0.0:*"),
                                 ("darwin", "Local Address\ntcp4 0 0 *.443 *.* LISTEN")):
            with patch.object(sys, "platform", platform):
                self.run.return_value = (output, None)
                self.assertEqual(check.probe(LOCAL, 443), "occupied")
                self.run.return_value = (None, "failed")
                self.assertEqual(check.probe(LOCAL, 443), "unknown")


if __name__ == "__main__":
    unittest.main()
