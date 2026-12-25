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

from deploy import check_https, inspect, running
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


def sample(compose, output, sites):
    start = time.monotonic()
    record = {"timestamp": datetime.now(timezone.utc).isoformat(), "services": {}, "healthy": False}
    try:
        report = collect(compose, output, load(sites), stats=True)
        record.update(services=report, healthy=all(s["healthy"] for s in report.values()))
    except (ValueError, OSError):
        record["error"] = "Could not load the site catalog"
    record["duration_ms"] = round((time.monotonic() - start) * 1000)
    return record


def watch(compose, output, sites, folder=None):
    interval = number("INTERVAL", 60, 1, 86400)
    count = number("COUNT", 0, 0, 1000000)
    keep = number("KEEP", 1440, 1, 100000)
    folder = folder or output / "monitor"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / "writer.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("A monitor is already running")
        with closing(sqlite3.connect(folder / "history.sqlite3")) as db:
            db.execute("CREATE TABLE IF NOT EXISTS samples (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
            while True:
                payload = json.dumps(sample(compose, output, sites), allow_nan=False)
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


def history(output, folder=None):
    limit = number("LIMIT", 20, 1, 100000)
    path = (folder or output / "monitor") / "history.sqlite3"
    if not path.exists():
        print("[]")
        return 0
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT payload FROM samples ORDER BY id DESC LIMIT ?", (limit,))
        print("[" + ",\n".join(row[0] for row in rows) + "]")
    return 0


def checksum(data):
    encoded = json.dumps(data, sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def backup(output, sites, destination, *, automatic=False):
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
            for suffix in (".json", ".failed.json"):
                path = deployments / (name + suffix)
                if path.is_symlink():
                    raise ValueError(f"Refusing symbolic link: {path.name}")
                if path.exists():
                    records[path.name] = json.loads(path.read_text(), object_pairs_hook=unique)
        now = datetime.now(timezone.utc)
        data = {"format": 1, "created": now.isoformat(), "sites": catalog, "deployments": records,
                "website_lock": (ROOT / "website.lock").read_text()}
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
    if data["format"] != 1 or snapshot["sha256"] != checksum(data):
        raise ValueError("Invalid snapshot format or checksum")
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


def backup_watch(output, sites, destination):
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
                path = backup(output, sites, folder, automatic=True)
                verify(path)
                removed = rotate(folder, path, keep)
                print(json.dumps({"backup": str(path), "removed": removed}), flush=True)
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
    if action == "monitor-history":
        return history(output, monitoring)
    if action == "monitor-watch":
        return watch(compose, output, sites, monitoring)
    if action == "monitor":
        return monitor(compose, output, load(sites))
    if action == "backup-watch":
        return backup_watch(output, sites, backups)
    if action == "backup":
        print(backup(output, sites, backups))
        return 0
    raise ValueError("Unknown operation")


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1], sys.argv[2:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        sys.exit(str(error))
