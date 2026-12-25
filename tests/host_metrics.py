from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, mock_open

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import host_metrics as host
import operations
from layout import ServerLayout


class HostMetrics(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.layout = ServerLayout(Path(temp.name).resolve())
        self.layout.initialize()
        self.state = self.layout.state
        self.folder = self.state / "backups"
        self.config = self.layout.config / "monitoring.json"
        self.env = {"LAYOUT": "server", "SERVER_ROOT": str(self.layout.base),
                    "SITES_DIR": str(self.layout.sites), "MULTI_DIR": str(self.state)}
        env = patch.dict(os.environ, self.env)
        env.start()
        self.addCleanup(env.stop)

    @patch.object(sys, "platform", "linux")
    def test_linux_cpu_memory(self):
        with patch.object(Path, "open", mock_open(read_data="cpu  10 5 20 60 5 0 0 0 3 2\n")):
            self.assertEqual(host.cpu_ticks(), (100, 65))
        with patch.object(host, "cpu_ticks", side_effect=[(100, 65), (200, 125)]), patch("time.sleep"):
            self.assertEqual(host.cpu_percent(), 40)
        with patch.object(Path, "read_text", return_value="MemTotal: 4000 kB\nMemAvailable: 1000 kB"):
            self.assertEqual(host.memory(), {"total_bytes": 4096000, "available_bytes": 1024000,
                                             "used_percent": 75})

    def test_docker_categories(self):
        rows = [{"Type": "Images", "Size": "2.5GB", "TotalCount": "4"},
                {"Type": "Containers", "Size": "10kB", "TotalCount": 1},
                {"Type": "Build Cache", "Size": "0B", "TotalCount": 0}]
        with patch.object(host, "command", return_value="\n".join(map(json.dumps, rows))):
            usage = host.docker_usage()
        self.assertEqual(usage["images"]["size_bytes"], 2500000000)
        self.assertEqual(usage["containers"], {"count": 1, "size_bytes": 10000})
        self.assertEqual(usage["build_cache"]["size_bytes"], 0)

    def test_backups_ignore_links_corruption_and_future(self):
        manual = operations.backup(self.state, self.layout.sites, self.folder)
        auto = operations.backup(self.state, self.layout.sites, self.folder / "automatic", automatic=True)
        now = datetime.now(timezone.utc)
        checked = host.backups(self.folder, operations.verify, now)
        self.assertEqual(checked["last_verified"], operations.verify(auto)["created"])
        auto.write_text("invalid")
        (self.folder / "hosting-link.json").symlink_to(manual)
        future = json.loads(manual.read_text())
        future["data"]["created"] = (now + timedelta(hours=5)).isoformat()
        future["sha256"] = operations.checksum(future["data"])
        (self.folder / "hosting-future.json").write_text(json.dumps(future))
        result = host.backups(self.folder, operations.verify, now + timedelta(hours=1))
        self.assertEqual(result["snapshot_count"], 3)
        self.assertEqual(result["invalid_count"], 2)
        self.assertEqual(result["age_seconds"], 3600)
        self.assertEqual(result["last_verified"], operations.verify(manual)["created"])
        self.assertNotIn("sites", result)
        self.assertEqual(result["size_bytes"], sum(p.stat().st_size for p in self.folder.rglob("*")
                                                    if p.is_file() and not p.is_symlink()))

    def test_limits(self):
        for text in ('{"disk_warn_free_percent":5}', '{"cpu_warn_percent":true}',
                     '{"unknown":5}', '{"backup_warn_hours":0}', '{"memory_warn_percent":101}',
                     '{"cpu_warn_percent":10,"cpu_warn_percent":20}'):
            self.config.write_text(text)
            with self.assertRaises(ValueError):
                host.thresholds(self.config)

    def test_threshold_reload_and_failure_isolation(self):
        self.config.write_text('{"cpu_warn_percent":50,"memory_warn_percent":60}')
        with patch.object(host, "cpu_percent", return_value=50), \
                patch.object(host, "memory", return_value={"used_percent": 61}), \
                patch.object(host, "disk", return_value={"free_percent": 10}), \
                patch.object(host, "docker_disk", return_value={"free_percent": 5}), \
                patch.object(host, "docker_usage", side_effect=subprocess.TimeoutExpired("docker", 10)):
            result = host.collect(self.layout, operations.verify)
            self.assertEqual(result["critical"], ["disk.docker.low"])
            for warning in ("cpu.high", "memory.high", "backups.missing", "disk.backups.low",
                            "docker.unavailable"):
                self.assertIn(warning, result["warnings"])
            self.config.write_text("bad")
            result = host.collect(self.layout, operations.verify)
            self.assertIn("thresholds.unavailable", result["warnings"])
            self.assertNotIn("cpu.high", result["warnings"])
            self.assertEqual(result["thresholds"], host.DEFAULTS)

    @patch.object(sys, "platform", "linux")
    def test_systemd_and_stale_backup(self):
        blocks = []
        for name in host.NAMES:
            active = name == host.MONITOR or (name.endswith(".timer") and name != host.UPDATE)
            blocks.append(f"Id={name}\nLoadState=loaded\nResult=success\n"
                          f"ActiveState={'active' if active else 'inactive'}\n"
                          f"UnitFileState={'enabled' if active else 'disabled'}")
        with patch.object(host, "command", return_value="\n\n".join(blocks)):
            units = host.units()
        units["drogular-backup.service"]["Result"] = "exit-code"
        units[host.MONITOR]["ActiveState"] = "inactive"
        with patch.object(host, "units", return_value=units), patch.object(host, "command", return_value=""), \
                patch.object(host, "backups", return_value={"age_seconds": 36*3600, "invalid_count": 0}), \
                patch.object(host, "cpu_percent", return_value=10):
            result = host.collect(ServerLayout("/"), operations.verify)
        self.assertIn("backups.stale", result["warnings"])
        self.assertIn("drogular-monitor.service.inactive", result["warnings"])
        self.assertIn("drogular-backup.service.failed", result["critical"])
        self.assertNotIn("drogular-update.timer.inactive", result["warnings"])

    def invoke(self, action):
        out = io.StringIO()
        with redirect_stdout(out):
            code = operations.main(action, [])
        return code, json.loads(out.getvalue())

    def test_health_codes_and_live_read_only(self):
        metrics = {"warnings": ["backups.stale"], "critical": []}
        with patch.object(host, "collect", return_value=metrics), \
                patch.object(operations, "collect", return_value={"website": {"healthy": True}}) as collect:
            code, summary = self.invoke("server-health")
            self.assertEqual((code, summary["status"]), (0, "warning"))
            metrics["warnings"].clear()
            self.assertEqual(self.invoke("server-health")[1]["status"], "ok")
            metrics["critical"].append("disk.root.low")
            self.assertEqual(self.invoke("server-health")[0], 1)
            metrics["critical"].clear()
            collect.return_value["website"]["healthy"] = False
            code, summary = self.invoke("server-health")
            self.assertEqual((code, summary["critical"]), (1, ["service.website"]))
            self.assertEqual(self.invoke("server-monitor")[0], 0)
        self.assertFalse((self.state / "monitoring/history.sqlite3").exists())

    def test_mixed_history_retention_and_limits(self):
        db = self.state / "monitoring/history.sqlite3"
        self.assertEqual(self.invoke("server-monitor-history"), (0, []))
        metrics = {"warnings": [], "critical": [], "cpu_percent": 15}
        with patch.object(host, "collect", return_value=metrics), patch.object(operations, "collect",
                return_value={"nginx": {"healthy": True}}), patch.dict(os.environ, COUNT="1", KEEP="3"):
            first = self.invoke("monitor-watch")[1]
            with sqlite3.connect(db) as con:
                con.execute("INSERT INTO samples(payload) VALUES (?)", ('{"healthy":true}',))
            con.close()
            metrics["cpu_percent"] = 42
            second = self.invoke("monitor-watch")[1]
        with patch.dict(os.environ, LIMIT="2"), patch.object(host, "command", side_effect=AssertionError):
            history = self.invoke("server-monitor-history")[1]
            self.assertEqual([x["host"]["cpu_percent"] for x in history], [42, 15])
            self.assertEqual(history[0]["timestamp"], second["timestamp"])
            self.assertEqual(history[1]["timestamp"], first["timestamp"])
            self.assertEqual(self.invoke("monitor-history")[1][1], {"healthy": True})


if __name__ == "__main__":
    unittest.main()
