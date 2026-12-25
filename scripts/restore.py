"""Plan and restore local multi-site configuration without touching Docker."""
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from layout import server_layout
from deploy import REPO, version
from operations import checksum, verify
from registry import DIGEST, SHA, require
from sites import LABEL, ROOT, unique, validate
from website_lock import update


def check_pin(pin, target):
    require(isinstance(pin, dict) and set(pin) == {"version", "hosting", "website", "image"},
            "Invalid release record")
    version(pin["version"])
    for key in ("hosting", "website"):
        require(re.fullmatch(SHA, pin[key]), "Invalid revision")
    prefix = f"ghcr.io/{REPO.lower()}/{target}@"
    require(re.fullmatch(re.escape(prefix) + DIGEST, pin["image"]), "Unexpected release image")


def check_state(record, target):
    require(isinstance(record, dict) and set(record) == {"target", "current", "previous"}
            and record["target"] == target, "Invalid deployment record")
    check_pin(record["current"], target)
    previous = record["previous"]
    if previous is not None:
        require(isinstance(previous, dict) and re.fullmatch(DIGEST, previous["image_id"]),
                "Invalid previous image ID")
        if set(previous) == {"image", "image_id"}:
            validate("previous", {"host": "previous.localhost", "port": 80, "image": previous["image"]})
        else:
            check_pin({k: v for k, v in previous.items() if k != "image_id"}, target)


def desired(source, root):
    require(not source.is_symlink() and source.is_file(), "Expected a regular snapshot file")
    data = verify(source)
    update(root)
    require(data["website_lock"] == (root / "website.lock").read_text(),
            "Use a hosting checkout matching the snapshot Website lock")
    catalog, records = data["sites"], data["deployments"]
    require(type(data["format"]) is int and isinstance(catalog, dict) and catalog
            and isinstance(records, dict), "Invalid snapshot contents")
    hosts = set()
    files = {}
    for name, site in catalog.items():
        validate(name, site)
        require(site["host"] not in hosts, "Duplicate host")
        hosts.add(site["host"])
        files[f"sites/{name}.json"] = site
        if "target" in site:
            for suffix, check in ((".json", check_state), (".failed.json", check_pin)):
                key = name + suffix
                if key in records:
                    check(records[key], site["target"])
                    files["deployments/" + key] = records[key]
    require(len(files) == len(catalog) + len(records), "Unexpected deployment file")
    return files


def current_files(folders):
    result = {}
    for group, folder in folders.items():
        require(not folder.is_symlink() and (not folder.exists() or folder.is_dir()),
                f"Unsafe {group} directory")
        for path in folder.glob("*.json"):
            pattern = LABEL + (r"(?:\.failed)?" if group == "deployments" else "") + r"\.json"
            require(re.fullmatch(pattern, path.name) and not path.is_symlink() and path.is_file(),
                    "Unexpected JSON file or symbolic link in restore destination")
            result[group + "/" + path.name] = path.read_bytes()
    return result


def plan(files, before, folders):
    changes = {}
    for key in sorted(set(before) | set(files)):
        if key not in files:
            changes[key] = "remove"
        elif key not in before:
            changes[key] = "add"
        else:
            try:
                old = json.loads(before[key], object_pairs_hook=unique)
                if checksum(old) == checksum(files[key]):
                    continue
            except ValueError:
                pass
            changes[key] = "replace"
    token = checksum([files, {k: v.hex() for k, v in before.items()},
                      {k: str(v.resolve()) for k, v in folders.items()}])
    return {"changes": changes, "confirm": token}


def replace(path, content):
    if content is None:
        path.unlink(missing_ok=True)
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staged = Path(temp.name)
        try:
            temp.write(content)
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


def apply(files, before, folders, changes, backups):
    require(not backups.is_symlink(), "Unsafe backup directory")
    backups.mkdir(mode=0o700, exist_ok=True)
    recovery = Path(tempfile.mkdtemp(prefix="before-restore-", dir=backups))
    for group, folder in folders.items():
        (recovery / group).mkdir(mode=0o700)
        folder.mkdir(mode=0o700, exist_ok=True)
    for key, content in before.items():
        replace(recovery / key, content)
    replace(recovery / "changes.json", json.dumps(changes, indent=2).encode())
    print(f"Original files saved in {recovery}", file=sys.stderr, flush=True)
    require(current_files(folders) == before, "Files changed during restore preparation")
    written = []
    try:
        for key in changes:
            group, name = key.split("/")
            path = folders[group] / name
            content = (json.dumps(files[key], indent=2) + "\n").encode() if key in files else None
            require(not path.is_symlink() and (path.read_bytes() if path.exists() else None) == before.get(key),
                    "Destination changed during restore")
            written.append((key, path))
            replace(path, content)
        require(not plan(files, current_files(folders), folders)["changes"], "Restore verification failed")
    except BaseException:
        failures = []
        for key, path in reversed(written):
            try:
                replace(path, before.get(key))
            except OSError:
                failures.append(key)
        if failures:
            raise RuntimeError(f"Incomplete rollback for {failures}. Recover from {recovery}")
        raise


def restore(root, source, confirm=None, layout=None):
    output = layout.state if layout else root / ".multisite"
    backups = layout.state / "backups" if layout else root / "backups"
    folders = {"sites": layout.sites if layout else root / "sites", "deployments": output / "deployments"}
    require(not output.is_symlink(), "Unsafe multi-site directory")
    require(source.resolve().parent not in {folder.resolve() for folder in folders.values()},
            "Keep the snapshot outside the restore destinations")
    files = desired(source, root)
    before = current_files(folders)
    result = plan(files, before, folders)
    if confirm is None:
        return result
    require(confirm == result["confirm"], "Missing or stale CONFIRM. Run make restore-plan again")
    if result["changes"]:
        directory = folders["deployments"]
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        lockfile = directory / "update.lock"
        require(not lockfile.is_symlink(), "Unsafe deployment lock")
        with lockfile.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            apply(files, before, folders, result["changes"], backups)
    return {"restored": len(result["changes"])}


if __name__ == "__main__":
    try:
        require(os.getenv("BACKUP"), "Set BACKUP to a trusted snapshot file")
        layout = server_layout()
        if not layout:
            require(Path(os.getenv("SITES_DIR", ROOT / "sites")).absolute() == ROOT / "sites"
                    and Path(os.environ["MULTI_DIR"]).absolute() == ROOT / ".multisite",
                    "Restore supports only the default project directories")
        confirm = None if sys.argv[1] == "restore-plan" else os.getenv("CONFIRM", "")
        print(json.dumps(restore(ROOT, Path(os.environ["BACKUP"]), confirm, layout), indent=2))
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
        sys.exit(str(error))
