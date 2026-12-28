"""Plan and restore local multi-site configuration without touching Docker."""
from contextlib import nullcontext
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import tempfile

import ingress
import ingress_preview
from layout import server_layout
from deploy import check_pin, check_state
from operations import checksum, verify
from registry import require
from sites import LABEL, ROOT, unique, validate
from website_lock import update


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
    if data.get("ingress") is not None:
        files["config/ingress.json"] = {"domains": ingress.validate_config(data["ingress"], catalog)}
    return files


def current_files(folders):
    result = {}
    for group, folder in folders.items():
        require(not folder.is_symlink() and (not folder.exists() or folder.is_dir()),
                f"Unsafe {group} directory")
        if group == "config":
            # Other files here (including offsite.json) belong to this host.
            path = folder / "ingress.json"
            require(not path.is_symlink(), "Unsafe ingress.json symlink")
            if path.exists():
                require(path.is_file() and path.stat().st_nlink == 1, "Unsafe ingress.json")
                result["config/ingress.json"] = path.read_bytes()
            continue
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
    mapping = files.get("config/ingress.json", {}).get("domains", {})
    return {"changes": changes, "confirm": token,
            "ingress": {"domains": mapping, "activate": False, "dns_check_required": bool(mapping)}}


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
    # Do not silently duplicate legacy inline credentials in recovery copies.
    for key, content in before.items():
        if key.startswith("sites/"):
            try:
                site = json.loads(content)
            except ValueError:
                continue  # Preserve recovery of damaged files.
            if isinstance(site, dict) and "environment" in site:
                validate(Path(key).stem, site)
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
    folders["config"] = layout.config if layout else root
    require(source.resolve() != folders["config"].resolve() / "ingress.json",
            "Snapshot conflicts with ingress.json")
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
        preview = root / ".drogular-ingress-preview"
        with lockfile.open("a") as lock, (nullcontext() if layout else ingress_preview.locked(preview)):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if layout:
                require(not (output / "ingress.yaml").exists(), "Run ingress-disable before restore")
            else:
                require(not ingress_preview.active(preview), "Stop the preview with make ingress-disable before restore")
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
