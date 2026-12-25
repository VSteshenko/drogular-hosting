import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import dashboard
import host_metrics as host
import operations


class MacTests(unittest.TestCase):
    @patch.object(sys, "platform", "darwin")
    def test_memory(self):
        for size in (4096, 16384):
            raw = (f"Mach Virtual Memory Statistics: (page size of {size} bytes)\n"
                   "Pages free: 10.\nPages inactive: 12.\nPages speculative: 3.\n")
            with patch.object(host, "command", return_value=raw), patch.object(
                    os, "sysconf", side_effect=[100, size]):
                ram = host.memory()
                self.assertEqual(ram["available_bytes"], size * 25)
                self.assertEqual(ram["used_percent"], 75)
        with patch.object(host, "command", return_value="invalid"), patch.object(
                os, "sysconf", side_effect=[100, 4096]), self.assertRaises(ValueError):
            host.memory()

    @patch.object(sys, "platform", "darwin")
    def test_cpu(self):
        with patch.object(host, "mac_cpu_ticks", side_effect=[(100, 20), (100, 20), (200, 80)]), \
                patch.object(host.time, "sleep"):
            self.assertEqual(host.cpu_percent(), 40)
            self.assertIsNone(host.docker_disk())

    @unittest.skipUnless(sys.platform == "darwin", "requires Mach")
    def test_native(self):
        self.assertGreater(host.uptime_seconds(), 0)
        self.assertGreater(host.memory()["total_bytes"], 0)
        self.assertTrue(0 <= host.cpu_percent() <= 100)


class DashboardTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"TERM": "xterm"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.out = io.StringIO()
        self.record = dict(timestamp="2026-01-01T10:00:00+00:00", status="critical",
                           services={}, critical=["disk.project.low"],
                           host=dict(warnings=["cpu.high"], cpu_percent=91, memory=None,
                                     uptime_seconds=None, docker=None, backups=None,
                                     disks={"project": dict(free_percent=2, free_bytes=500)}))

    def test_redirect(self):
        read = Mock(return_value=self.record)
        dashboard.display(read, "local", self.out)
        read.assert_called_once()
        self.assertNotIn("\033", self.out.getvalue())
        self.assertIn("91.0%", self.out.getvalue())

    def test_refresh(self):
        self.out.isatty = lambda: True
        os.environ.update(COUNT="2", INTERVAL="3")
        with patch.object(dashboard.time, "sleep") as sleep:
            dashboard.display(lambda: self.record, "server", self.out)
            sleep.assert_called_once_with(3)
        text = self.out.getvalue()
        self.assertEqual(text.count("Drogular Hosting"), 2)
        self.assertIn("\033[33mCPU", text)
        self.assertIn("\033[31mProject", text)
        self.assertTrue(text.endswith("\033[?25h\033[?1049l"))

    def test_interrupt_without_color(self):
        self.out.isatty = lambda: True
        os.environ["NO_COLOR"] = "1"
        with patch.object(dashboard.time, "sleep", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            dashboard.display(lambda: self.record, "local", self.out)
        self.assertNotIn("\033[31m", self.out.getvalue())
        self.assertTrue(self.out.getvalue().endswith("\033[?25h\033[?1049l"))

    def test_small_window(self):
        text = dashboard.render(self.record, "local", 5, 38, 6, False)
        self.assertEqual(len(text.splitlines()), 6)
        self.assertTrue(all(len(line) < 38 for line in text.splitlines()))

    def test_without_stack(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(host, "ROOT", Path(folder)), \
                patch.object(host, "command", side_effect=OSError), \
                patch.object(operations, "load", return_value={}), patch.object(operations, "collect") as collect:
            data = operations.sample([], Path(folder), None, dashboard=True)
            collect.assert_not_called()
            self.assertEqual(data["services"]["nginx"]["status"], "not-configured")
            self.assertIn("docker.unavailable", data["host"]["warnings"])
            self.assertFalse(list(Path(folder).iterdir()))
            operations.sample([], Path(folder), None)
            collect.assert_called_once()
            os.environ["HOST_METRICS"] = "1"
            self.assertIn("host", operations.sample([], Path(folder), None))


if __name__ == "__main__":
    unittest.main()
