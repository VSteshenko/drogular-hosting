"""One-shot multi-site monitoring and configuration snapshots."""
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from deploy import check_https, inspect, running
from sites import ROOT, load, unique


def monitor(compose, output, catalog):
    report = {}
    for name in ["nginx", *catalog]:
        item = report[name] = {"healthy": False, "https": None}
        try:
            container = running(compose, name)
            if not container:
                item["status"] = "not-running"
                continue
            info = inspect(container)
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
    print(json.dumps(report, indent=2))
    return int(any(not item["healthy"] for item in report.values()))


def checksum(data):
    encoded = json.dumps(data, sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def backup(output, sites, destination):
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
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination, mode="w") as temp:
        json.dump({"data": data, "sha256": checksum(data)}, temp, indent=2)
        temp.flush()
        os.fsync(temp.fileno())
        path = destination / f"hosting-{now:%Y%m%dT%H%M%SZ}-{Path(temp.name).name}.json"
        os.link(temp.name, path)
    return path


def verify(path):
    snapshot = json.loads(path.read_text(), object_pairs_hook=unique)
    data = snapshot["data"]
    if data["format"] != 1 or snapshot["sha256"] != checksum(data):
        raise ValueError("Invalid snapshot format or checksum")


def main(action, compose):
    if action == "backup-verify":
        if not os.getenv("BACKUP"):
            raise ValueError("Set BACKUP to a snapshot file")
        verify(Path(os.environ["BACKUP"]))
        print("Snapshot checksum verified")
        return 0
    sites = Path(os.environ.get("SITES_DIR", ROOT / "sites"))
    output = Path(os.environ["MULTI_DIR"])
    if action == "monitor":
        return monitor(compose, output, load(sites))
    if action == "backup":
        print(backup(output, sites, ROOT / "backups"))
        return 0
    raise ValueError("Unknown operation")


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1], sys.argv[2:]))
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(str(error))
