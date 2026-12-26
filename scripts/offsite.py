"""Encrypted, verified snapshots on a separately mounted Restic repository."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

import deploy
import operations
import restore
import site_secrets
from layout import server_layout
from registry import require
from sites import LABEL, ROOT, unique

TAG = "drogular-verified-v1"
KEEP = 14


def private(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and info.st_nlink == 1 and not info.st_mode & 0o077 and info.st_size > 0,
            "Expected a non-empty private file owned by the operator")


def identifier(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value),
            "Use the full SNAPSHOT id from offsite-list")
    return value


def inventory(folder):
    """Only plain files and directories in a quiesced export are supported."""
    require(not folder.is_symlink() and folder.is_dir(), "Missing or unsafe export")
    files = {}

    def visit(directory):
        for path in directory.iterdir():
            info = path.lstat()
            key = path.relative_to(folder).as_posix()
            if stat.S_ISDIR(info.st_mode):
                files[key] = None
                visit(path)
            else:
                require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                        "Links and special files are not supported")
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                files[key] = digest.hexdigest()
    visit(folder)
    return files


def validate(folder):
    actual = inventory(folder)
    expected = json.loads((folder / "manifest.json").read_text(), object_pairs_hook=unique)
    del actual["manifest.json"]
    require(actual == expected and "config.json" in actual and
            all(p in ("config.json", "data") or p.startswith("data/") for p in actual),
            "Recovery manifest mismatch")
    restore.desired(folder / "config.json", ROOT)
    return actual


class Repository:
    def __init__(self, path):
        private(path)
        config = json.loads(path.read_text(), object_pairs_hook=unique)
        require(isinstance(config, dict) and set(config) == {"mount", "name", "password_file", "data"}
                and type(config["data"]) is bool and re.fullmatch(LABEL, config["name"]),
                "Invalid offsite.json settings")
        self.name = config["name"]
        self.data = config["data"]
        self.mount = Path(config["mount"])
        self.password = Path(config["password_file"])
        self.path = self.mount / ("drogular-" + self.name)
        require(self.mount.is_absolute() and self.mount.resolve() != Path("/") and not self.mount.is_symlink()
                and self.password.is_absolute() and self.mount.resolve() not in self.password.resolve().parents,
                "Use a separate absolute mount and a password file outside it")
        private(self.password)
        require(self.password.read_bytes().strip(), "Empty repository password")
        self.device = self.mount.stat().st_dev
        self.ready()

    @contextmanager
    def locked(self):
        self.ready()
        lockfile = self.mount / (".drogular-" + self.name + ".lock")
        with open(lockfile, "a", opener=lambda path, flags: os.open(path, flags | os.O_NOFOLLOW, 0o600)) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def ready(self):
        require(not self.mount.is_symlink() and self.mount.is_mount() and self.mount.stat().st_dev == self.device
                and not self.path.is_symlink(), "Backup filesystem is not mounted or has changed")

    def run(self, *args, cwd=None):
        self.ready()
        env = {k: v for k, v in os.environ.items() if not k.startswith("RESTIC_")}
        env.update(RESTIC_PASSWORD_FILE=str(self.password), RESTIC_REPOSITORY=str(self.path))
        result = subprocess.run(["restic", "--no-cache", *args], env=env, cwd=cwd,
                                text=True, capture_output=True)
        require(result.returncode == 0, f"Restic {args[0]} failed. Check mount, password, space and integrity")
        return result.stdout

    def snapshots(self):
        records = json.loads(self.run("snapshots", "--json", "--tag", TAG, "--host", self.name))
        return sorted(records, key=lambda row: datetime.fromisoformat(row["time"].replace("Z", "+00:00")),
                      reverse=True)

    def download(self, snapshot, folder):
        self.run("restore", identifier(snapshot), "--target", str(folder), "--verify")
        return validate(folder)

    def publish(self, state, source):
        with tempfile.TemporaryDirectory(dir=state) as work:
            folder = Path(work) / "upload"
            folder.mkdir(mode=0o700)
            shutil.copyfile(source, folder / "config.json")
            restore.desired(folder / "config.json", ROOT)
            if self.data:
                export = state / "volumes/export"
                require(not export.parent.is_symlink(), "Unsafe volumes directory")
                require(export.resolve() not in self.password.resolve().parents,
                        "Keep repository passwords out of data exports")
                before = inventory(export)
                require(any(v is not None for v in before.values()), "Empty data export")
                shutil.copytree(export, folder / "data", symlinks=True)
                require(before == inventory(folder / "data") == inventory(export), "Data changed during capture")
            manifest = inventory(folder)
            (folder / "manifest.json").write_text(json.dumps(manifest, sort_keys=True))
            result = self.run("backup", "--json", "--host", self.name, "--tag", "drogular-pending",
                              *sorted(p.name for p in folder.iterdir()), cwd=folder)
            short = json.loads(result.splitlines()[-1])["snapshot_id"]
            require(re.fullmatch("[0-9a-f]{8,64}", short), "Invalid Restic snapshot identifier")
            pending = json.loads(self.run("snapshots", "--json", "--host", self.name, "--tag", "drogular-pending"))
            matches = [r["id"] for r in pending if r["id"].startswith(short)]
            require(len(matches) == 1, "Ambiguous Restic snapshot identifier")
            snapshot = identifier(matches[0])
            require(self.download(snapshot, Path(work) / "readback") == manifest, "Readback mismatch")
            self.run("tag", "--set", TAG, snapshot)
            rows = self.snapshots()
            verified = next((r for r in rows if r.get("original") == snapshot), None)
            require(verified, "Cannot identify verified snapshot")
            require(verified in rows[:KEEP], "Check host clock before retention")
            expired = [identifier(r["id"]) for r in rows[KEEP:]]
            if expired:
                self.run("check", "--read-data")
                self.run("forget", "--prune", *expired)
            return {"snapshot": verified["id"], "readback": "verified", "data": self.data,
                    "expired": len(expired)}


def recovery(action, repo, state, layout, compose):
    snapshot = identifier(os.getenv("SNAPSHOT"))
    base = state / "recovery"
    folder = base / snapshot
    require(not base.is_symlink() and not folder.is_symlink(), "Unsafe recovery destination")
    if action == "dr-fetch":
        started = time.time()
        require(any(row["id"] == snapshot for row in repo.snapshots()), "Unknown verified snapshot")
        base.mkdir(mode=0o700, exist_ok=True)
        require(not folder.exists(), "Snapshot already staged")
        with tempfile.TemporaryDirectory(dir=base) as temp:
            payload = Path(temp) / "payload"
            repo.download(snapshot, payload)
            os.utime(payload / "manifest.json", (started, started))
            payload.rename(folder)
    manifest = validate(folder)
    config = folder / "config.json"
    backup = operations.verify(config)
    created = datetime.fromisoformat(backup["created"])
    age = int((datetime.now(timezone.utc) - created).total_seconds())
    require(age >= 0, "Backup timestamp is in the future")
    report = {"snapshot": snapshot, "backup_age_seconds": age, "backup": str(config),
              "data": "staged" if "data" in manifest else "not included"}
    if action == "dr-fetch":
        return report
    target = state / "volumes/export"
    require(not target.parent.is_symlink(), "Unsafe volumes directory")
    if action == "dr-data":
        require("data" in manifest and not target.exists() and not target.is_symlink(),
                "Data absent or export destination occupied")
        target.parent.mkdir(mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as temp:
            copy = Path(temp) / "export"
            shutil.copytree(folder / "data", copy, symlinks=True)
            require(inventory(copy) == inventory(folder / "data"), "Data copy mismatch")
            copy.rename(target)
        return dict(report, data="restored")
    require(not restore.restore(ROOT, config, layout=layout)["changes"], "Configuration differs from snapshot")
    if "data" in manifest:
        require(inventory(target) == inventory(folder / "data"), "Recovered data differs")
        report["data"] = "verified"
    catalog = backup["sites"]
    site_secrets.check(catalog, site_secrets.directory(state))
    health = operations.collect(compose, state, catalog)
    require(all(item["healthy"] for item in health.values()), "Container or HTTPS check failed")
    images = {}
    for name, site in catalog.items():
        pin = backup["deployments"].get(name + ".json", {}).get("current", {})
        reference = pin.get("image", site.get("image"))
        require(reference and "@sha256:" in reference, "Disaster recovery requires digest-pinned images")
        info = deploy.inspect(deploy.running(compose, name))
        actual = deploy.command("docker", "image", "inspect", "--format", "{{.Id}}", reference)
        require(info["Image"] == actual and info["Config"]["Image"] == reference, "Image mismatch")
        images[name] = reference
    start = (folder / "manifest.json").stat().st_mtime
    return dict(report, configuration="verified", healthy=True, images=images,
                recovery_seconds=round(time.time() - start, 2))


def main(action, compose):
    layout = server_layout()
    state = layout.state if layout else ROOT / ".multisite"
    require(not state.is_symlink() and state == Path(os.environ["MULTI_DIR"]), "Unexpected state directory")
    path = (layout.config if layout else state) / "offsite.json"
    if action in ("dr-data", "dr-verify"):
        return recovery(action, None, state, layout, compose)
    repo = Repository(path)
    with repo.locked():
        if action == "offsite-init":
            require(not repo.path.exists(), "Repository path already exists")
            repo.run("init")
            return {"initialized": True}
        if action == "offsite-list":
            return [{"snapshot": r["id"], "time": r["time"]} for r in repo.snapshots()]
        if action == "offsite-check":
            repo.run("check", "--read-data")
            return {"integrity": "verified"}
        if action == "offsite-backup":
            with tempfile.TemporaryDirectory(dir=state) as temp:
                source = operations.backup(state, layout.sites if layout else ROOT / "sites", Path(temp))
                return repo.publish(state, source)
        if action == "dr-fetch":
            return recovery(action, repo, state, layout, compose)
        raise ValueError("Unknown backup action")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        print(json.dumps(main(sys.argv[1], sys.argv[2:]), indent=2))
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
