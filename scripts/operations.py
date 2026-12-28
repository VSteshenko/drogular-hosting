"""Multi-site monitoring and configuration snapshots."""
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time

import host_metrics
import ingress
import ingress_monitor
import ingress_preview
from deploy import check_https, check_pin, check_state, inspect, running
from layout import server_layout
from sites import ROOT, load, unique


def collect(compose, output, catalog, stats=False):
    containers = {}
    report = {}
    for name in ["nginx", *catalog]:
        item = report[name] = {"healthy": False, "https": None}
        if stats:
            item["resources"] = None
        try:
            container = running(compose, name)
            if not container:
                item["status"] = "not-running"
                continue
            info = inspect(container)
            if stats:
                containers[info["Id"]] = name
            state = info["State"]
            item["restarts"] = info["RestartCount"]
            item["status"] = state.get("Health", {}).get("Status", state["Status"])
            if not state["Running"] or item["status"] != "healthy":
                continue
            if name in catalog and "target" in catalog[name]:
                item["https"] = False
                check_https(compose, output, catalog[name])
                item["https"] = True
            item["healthy"] = True
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            item["error"] = str(error)
    if stats:
        resources(containers, report)
    return report


def monitor(compose, output, catalog):
    report = collect(compose, output, catalog)
    print(json.dumps(report, indent=2))
    return int(any(not item["healthy"] for item in report.values()))


def number(key, default, minimum, maximum):
    value = int(os.getenv(key, str(default)))
    if not minimum <= value <= maximum:
        raise ValueError(f"{key} must be between {minimum} and {maximum}")
    return value


def resources(containers, report):
    if not containers:
        return
    try:
        lines = subprocess.check_output(
            ["docker", "stats", "--no-stream", "--no-trunc", "--format", "{{json .}}", *containers],
            text=True, timeout=15)
        for line in lines.splitlines():
            row = json.loads(line)
            name = containers.get(row["ID"])
            if name:
                report[name]["resources"] = {
                    "cpu_percent": float(row["CPUPerc"].rstrip("%")),
                    "memory_percent": float(row["MemPerc"].rstrip("%")),
                    "pids": int(row["PIDs"]),
                }
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        # Resource collection is optional and must not hide health failures.
        return


def sample(compose, output, sites, layout=None, *, dashboard=False):
    start = time.monotonic()
    record = {"timestamp": datetime.now(timezone.utc).isoformat(), "services": {}, "healthy": False}
    try:
        catalog = load(sites)
        mode = os.getenv("INGRESS_MONITOR")
        if layout:
            # The monitor may outlive several enable/disable cycles.
            overlay = str(layout.state / "ingress.yaml")
            if list(compose[-2:]) == ["-f", overlay]:
                compose = compose[:-2]
            if Path(overlay).is_file():
                compose = [*compose, "-f", overlay]
                mode = mode or "server"
        stage = None
        if mode == "preview" and not layout:
            stage = ingress_preview.active(ROOT / ".drogular-ingress-preview")
            if stage:
                compose = ingress_preview.compose_command(stage)
                output = stage
        if mode:
            record["ingress"] = ingress_monitor.collect(mode, catalog, layout, compose)
        if (mode == "preview" and not stage) or (dashboard and not (output / "compose.json").exists()):
            report = {name: {"healthy": False, "status": "not-configured", "https": None}
                      for name in ["nginx", *catalog]}
        else:
            report = collect(compose, output, catalog, stats=True)
        if dashboard:
            for name, site in catalog.items():
                report[name]["host"] = site["host"]
        record.update(services=report, healthy=all(s["healthy"] for s in report.values()))
    except (ValueError, OSError):
        record["error"] = "Could not load the site catalog"
    if layout or dashboard or os.getenv("HOST_METRICS") == "1":
        record["host"] = host_metrics.collect(layout, verify)
    if "host" in record or "ingress" in record:
        critical = ["service." + name for name, item in record["services"].items() if not item["healthy"]]
        if "error" in record:
            critical.append("catalog.invalid")
        alerts = []
        for source in ("host", "ingress"):
            if source in record:
                critical.extend(record[source]["critical"])
                alerts.extend(record[source]["warnings"])
        record.update(healthy=not critical, critical=critical,
                      status="critical" if critical else "warning" if alerts else "ok")
    record["duration_ms"] = round((time.monotonic() - start) * 1000)
    return record


def watch(compose, output, sites, layout=None):
    interval = number("INTERVAL", 60, 1, 86400)
    count = number("COUNT", 0, 0, 1000000)
    keep = number("KEEP", 1440, 1, 100000)
    folder = layout.state / "monitoring" if layout else output / "monitor"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / "writer.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("A monitor is already running")
        with closing(sqlite3.connect(folder / "history.sqlite3")) as db:
            db.execute("CREATE TABLE IF NOT EXISTS samples (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
            while True:
                payload = json.dumps(sample(compose, output, sites, layout), allow_nan=False)
                with db:
                    db.execute("INSERT INTO samples(payload) VALUES (?)", (payload,))
                    db.execute("DELETE FROM samples WHERE id <= "
                               "(SELECT id FROM samples ORDER BY id DESC LIMIT 1 OFFSET ?)", (keep,))
                print(payload, flush=True)
                if count:
                    count -= 1
                    if not count:
                        return 0
                time.sleep(interval)


def history(output, folder=None, host_only=False):
    limit = number("LIMIT", 20, 1, 100000)
    path = (folder or output / "monitor") / "history.sqlite3"
    if not path.exists():
        print("[]")
        return 0
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if host_only:
            rows = db.execute("SELECT payload FROM samples ORDER BY id DESC")
            entries = []
            for (payload,) in rows:
                item = json.loads(payload)
                if "host" in item:
                    entries.append({k: item[k] for k in ("timestamp", "status", "critical", "host", "ingress") if k in item})
                    if len(entries) == limit:
                        break
            print(json.dumps(entries))
            return 0
        rows = db.execute("SELECT payload FROM samples ORDER BY id DESC LIMIT ?", (limit,))
        print("[" + ",\n".join(row[0] for row in rows) + "]")
    return 0


def checksum(data):
    encoded = json.dumps(data, sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def backup(output, sites, destination, *, automatic=False, config_dir=None):
    deployments = output / "deployments"
    deployments.mkdir(parents=True, exist_ok=True)
    with (deployments / "update.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        for path in sites.glob("*.json"):
            if path.is_symlink():
                raise ValueError(f"Refusing symbolic link: {path.name}")
        catalog = load(sites)
        records = {}
        for name in catalog:
            for suffix, check in ((".json", check_state), (".failed.json", check_pin)):
                path = deployments / (name + suffix)
                if path.is_symlink():
                    raise ValueError(f"Refusing symbolic link: {path.name}")
                if path.exists():
                    record = json.loads(path.read_text(), object_pairs_hook=unique)
                    try:
                        check(record, catalog[name]["target"])
                    except (KeyError, TypeError, ValueError):
                        raise ValueError("Invalid deployment metadata for backup") from None
                    records[path.name] = record
        now = datetime.now(timezone.utc)
        routes = ingress.read_config((config_dir or sites.parent) / "ingress.json", catalog)
        data = {"format": 2, "ingress": routes, "created": now.isoformat(), "sites": catalog,
                "deployments": records, "website_lock": (ROOT / "website.lock").read_text()}
    if automatic:
        data["automatic"] = True
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination, mode="w") as temp:
        json.dump({"data": data, "sha256": checksum(data)}, temp, indent=2)
        temp.flush()
        os.fsync(temp.fileno())
        path = destination / f"hosting-{now:%Y%m%dT%H%M%SZ}-{Path(temp.name).name}.json"
        if automatic:
            path = destination / f"hosting-auto-{now:%Y%m%dT%H%M%S%fZ}.json"
        verify(Path(temp.name))
        os.link(temp.name, path)
    return path


def verify(path):
    snapshot = json.loads(path.read_text(), object_pairs_hook=unique)
    data = snapshot["data"]
    if (type(data["format"]) is not int or data["format"] not in (1, 2)
            or snapshot["sha256"] != checksum(data)):
        raise ValueError("Invalid snapshot format or checksum")
    if ("ingress" in data) != (data["format"] == 2):
        raise ValueError("Invalid ingress field for snapshot format")
    if data.get("ingress") is not None:
        if not isinstance(data.get("sites"), dict):
            raise ValueError("Invalid snapshot site catalog")
        ingress.validate_config(data["ingress"], data["sites"])
    return data


def rotate(folder, current, keep):
    # Always reserve a slot for this cycle, even after a clock adjustment.
    previous = []
    for path in folder.glob("hosting-auto-*.json"):
        if path == current or path.is_symlink() or not path.is_file():
            continue
        try:
            data = verify(path)
            if data.get("automatic") is not True:
                continue
            created = datetime.fromisoformat(data["created"])
            if created.tzinfo != timezone.utc or path.name != f"hosting-auto-{created:%Y%m%dT%H%M%S%fZ}.json":
                continue
        except (ValueError, KeyError, TypeError):
            print(f"Keeping invalid snapshot: {path.name}", file=sys.stderr)
            continue
        previous.append((created, path))
    removed = 0
    for _, path in sorted(previous, reverse=True)[keep - 1:]:
        path.unlink()
        removed += 1
    return removed


def backup_watch(output, sites, destination, layout=None, *, config_dir=None):
    interval = number("INTERVAL", 86400, 1, 604800)
    count = number("COUNT", 0, 0, 1000000)
    keep = number("KEEP", 7, 1, 10000)
    folder = destination / "automatic"
    if destination.is_symlink() or folder.is_symlink():
        raise ValueError("Refusing symbolic link in backup destination")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    failed = False
    with (folder / "writer.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("A backup scheduler is already running")
        while True:
            try:
                path = backup(output, sites, folder, automatic=True, config_dir=config_dir)
                verify(path)
                report = {"backup": str(path), "removed": rotate(folder, path, keep)}
                settings = (layout.config if layout else output) / "offsite.json"
                if settings.exists() or settings.is_symlink():
                    from offsite import Repository
                    repo = Repository(settings)
                    with repo.locked():
                        report["offsite"] = repo.publish(output, path)
                print(json.dumps(report), flush=True)
            except (OSError, ValueError, KeyError, TypeError) as error:
                failed = True
                print(f"Backup cycle failed: {error}", file=sys.stderr, flush=True)
            if count:
                count -= 1
                if not count:
                    return int(failed)
            time.sleep(interval)


def main(action, compose):
    if action == "backup-verify":
        if not os.getenv("BACKUP"):
            raise ValueError("Set BACKUP to a snapshot file")
        verify(Path(os.environ["BACKUP"]))
        print("Snapshot checksum verified")
        return 0
    sites = Path(os.environ.get("SITES_DIR", ROOT / "sites"))
    output = Path(os.environ["MULTI_DIR"])
    layout = server_layout()
    backups = layout.state / "backups" if layout else ROOT / "backups"
    monitoring = layout.state / "monitoring" if layout else None
    if action == "ingress-monitor":
        mode = os.getenv("INGRESS_MONITOR", "server" if layout else "preview")
        result = ingress_monitor.collect(mode, load(sites), layout, compose)
        print(json.dumps(result, indent=2))
        return int(bool(result["critical"]))
    if action == "tls-history":
        root = layout.acme if layout else ROOT / ".drogular-ingress-preview"
        print(json.dumps(ingress_monitor.history(root, number("LIMIT", 20, 1, 1000)), indent=2))
        return 0
    if action in ("monitor-history", "server-monitor-history"):
        return history(output, monitoring, action == "server-monitor-history")
    if action in ("server-monitor", "server-health"):
        record = sample(compose, output, sites, layout)
        if action == "server-monitor":
            print(json.dumps(record, indent=2, allow_nan=False))
            return 0
        summary = {k: record[k] for k in ("timestamp", "status", "healthy", "critical")}
        summary["warnings"] = record["host"]["warnings"] + record.get("ingress", {}).get("warnings", [])
        print(json.dumps(summary, indent=2))
        return int(not record["healthy"])
    if action == "monitor-watch":
        return watch(compose, output, sites, layout)
    if action == "monitor":
        return monitor(compose, output, load(sites))
    if action == "backup-watch":
        return backup_watch(output, sites, backups, layout, config_dir=layout.config if layout else ROOT)
    if action == "backup":
        print(backup(output, sites, backups, config_dir=layout.config if layout else ROOT))
        return 0
    raise ValueError("Unknown operation")


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1], sys.argv[2:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        sys.exit(str(error))
