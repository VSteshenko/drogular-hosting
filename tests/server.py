import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import server


class Readiness(unittest.TestCase):
    def setUp(self):
        self.nginx = {"ports": [{"host_ip": "127.0.0.1", "published": str(p), "target": t}
                                for p, t in server.PORTS.items()]}
        self.commands = {
            ("make", "--version"): "GNU Make 4.3",
            ("systemctl", "is-system-running"): "running",
            ("openssl", "req", "-help"): "-addext val",
            ("docker", "info"): "linux/aarch64",
            ("docker", "context"): "unix:///var/run/docker.sock",
            ("docker", "compose", "version"): "2.35.1",
            ("docker", "compose", "up"): "--wait  Wait for services",
            server.COMPOSE: json.dumps({"services": {"nginx": self.nginx}}),
            ("docker", "ps"): "",
        }
        def command(args, **kwargs):
            for prefix, value in self.commands.items():
                if args[:len(prefix)] == prefix:
                    if isinstance(value, Exception):
                        raise value
                    if isinstance(value, bytes):
                        return subprocess.CompletedProcess(args, 1, b"", value)
                    return subprocess.CompletedProcess(args, 0, value.encode(), b"")
            self.fail(f"Unexpected command {args}")

        for item in (patch.dict(os.environ, {}, clear=True),
                     patch("server.platform.system", return_value="Linux"),
                     patch("server.platform.machine", return_value="aarch64"),
                     patch("server.subprocess.run", side_effect=command),
                     patch("server.memory_mib", return_value=4096),
                     patch("server.shutil.disk_usage"), patch("server.socket.socket")):
            item.start()
            self.addCleanup(item.stop)
        server.shutil.disk_usage.return_value.free = 10 * 2**30
        self.bind = server.socket.socket.return_value.__enter__.return_value.bind

    def blocked(self, *names):
        result = server.report()
        self.assertFalse(result["ready"])
        self.assertEqual({k for k, v in result["checks"].items() if v["status"] == "fail"}, set(names))
        for name in names:
            self.assertTrue(result["checks"][name]["action"])
        return result["checks"]

    def test_ready_repeat(self):
        result = server.report()
        self.assertTrue(result["ready"])
        self.assertEqual(result, server.report())
        self.assertEqual(self.bind.call_count, 4)

    def test_amd64(self):
        server.platform.machine.return_value = "x86_64"
        self.commands["docker", "info"] = "linux/x86_64"
        self.assertTrue(server.report()["ready"])
        self.commands["docker", "info"] = "linux/amd64"
        self.assertTrue(server.report()["ready"])
        self.commands["docker", "info"] = "linux/arm64"
        self.blocked("engine_platform")

    def test_unsupported(self):
        server.platform.machine.return_value = "riscv64"
        self.blocked("architecture", "engine_platform")

    def test_desktop(self):
        server.platform.system.return_value = "Darwin"
        self.commands["systemctl", "is-system-running"] = FileNotFoundError()
        self.blocked("os", "systemd")

    def test_compose_features(self):
        self.commands["docker", "compose", "version"] = b"unknown plugin"
        self.blocked("compose")
        self.commands["docker", "compose", "version"] = "2.0"
        self.commands["docker", "compose", "up"] = "--wait-timeout 60"
        self.blocked("compose")
        self.commands["docker", "compose", "up"] = "--wait  Wait"
        self.nginx["depends_on"] = {"website": {}}
        self.commands[server.COMPOSE] = json.dumps({"services": {"nginx": self.nginx}})
        self.blocked("compose")

    def test_docker_errors_and_redaction(self):
        for error, expected in [(b"permission denied secret-token", "permission denied"),
                                (FileNotFoundError(), "missing"),
                                (subprocess.TimeoutExpired("docker", 12), "timeout")]:
            self.commands["docker", "info"] = error
            checks = self.blocked("docker", "engine_platform", "port_80", "port_443")
            self.assertEqual(checks["docker"]["value"], expected)
            self.assertNotIn("secret-token", json.dumps(checks))

    def test_remote_context(self):
        os.environ["DOCKER_HOST"] = "ssh://secret-token@example.org"
        checks = self.blocked("docker", "port_80", "port_443")
        self.assertNotIn("secret-token", json.dumps(checks))

    def test_busy_port(self):
        self.bind.side_effect = [OSError(errno.EADDRINUSE, "busy"), None]
        self.blocked("port_80")

    def test_unprivileged_bind(self):
        self.bind.side_effect = PermissionError()
        with patch.object(Path, "read_text", return_value="header\n0: 00000000:01BB 00000000:0000 0A"):
            self.blocked("port_443")

    def test_managed(self):
        self.commands["docker", "ps"] = (server.PROJECT + "|nginx|127.0.0.1:80->8081/tcp, "
                                         "127.0.0.1:443->8443/tcp")
        result = server.report()
        self.assertTrue(result["ready"])
        self.assertEqual(result["checks"]["port_80"]["value"], "managed")
        self.bind.assert_not_called()

    def test_other_project_and_wrong_target(self):
        self.commands["docker", "ps"] = ("other|nginx|0.0.0.0:80->8081/tcp\n"
                                         + server.PROJECT + "|nginx|127.0.0.1:443->443/tcp")
        self.blocked("port_80", "port_443")

    def test_capacity(self):
        server.memory_mib.return_value = 1024
        server.shutil.disk_usage.return_value.free = 0
        self.blocked("memory_mib", "disk_mib")
        server.memory_mib.return_value = None
        server.shutil.disk_usage.side_effect = PermissionError()
        result = server.report()
        self.assertTrue(result["ready"])
        for key in ["memory_mib", "disk_mib"]:
            self.assertEqual(result["checks"][key]["status"], "warn")

    def test_degraded_systemd(self):
        self.commands["systemctl", "is-system-running"] = "degraded"
        result = server.report()
        self.assertTrue(result["ready"])
        self.assertEqual(result["checks"]["systemd"]["status"], "warn")

    def test_invalid_compose_output(self):
        self.commands[server.COMPOSE] = "invalid secret-token"
        checks = self.blocked("compose")
        self.assertNotIn("secret-token", json.dumps(checks))

    def test_prerequisites(self):
        self.commands["openssl", "req", "-help"] = "old version"
        self.commands["make", "--version"] = "other make"
        self.blocked("make", "openssl")


if __name__ == "__main__":
    unittest.main()
