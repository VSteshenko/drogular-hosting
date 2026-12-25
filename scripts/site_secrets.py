"""Private per-site Compose file sources. Never print or interpolate contents."""
import getpass
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import warnings

LIMIT = 65536


def validate_keys(keys):
    if (not isinstance(keys, list) or any(not isinstance(key, str) or
            not re.fullmatch(r"[A-Z][A-Z0-9_]{0,62}_FILE", key) for key in keys)
            or len(keys) != len(set(keys))):
        raise ValueError("Expected distinct secret_files names ending in _FILE")


def directory(output):
    if os.getenv("LAYOUT") == "server":
        return Path(os.environ["SERVER_ROOT"]) / "etc/drogular-hosting/secrets"
    return output.absolute() / "secrets"


def source(folder, site, key, *, writing=False):
    if folder.parent.is_symlink() or folder.is_symlink():
        raise ValueError("Unsafe secret directory")
    if writing:
        folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.stat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("Secret directory must be owned by this user with mode 0700")
    path = folder / (site + "." + key)
    if path.is_symlink():
        raise ValueError("Unsafe secret source")
    if not writing or path.exists():
        info = path.lstat()
        # Compose bind mounts preserve source permissions. UID 10001 must
        # be able to read the individual file through its container mount.
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o444 or not 0 < info.st_size <= LIMIT):
            raise ValueError("Invalid secret file, ownership, size or permissions")
    return path


def store(folder, site, key, value):
    if not 0 < len(value) <= LIMIT:
        raise ValueError("Expected 1 to 65536 bytes")
    path = source(folder, site, key, writing=True)
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as temp:
        staged = Path(temp.name)
        try:
            temp.write(value)
            temp.flush()
            os.fchmod(temp.fileno(), 0o444)
            os.fsync(temp.fileno())
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


def check(catalog, folder):
    for site, data in catalog.items():
        for key in data.get("secret_files", []):
            source(folder, site, key)


def main(action):
    from layout import server_layout
    from sites import ROOT, load

    server_layout()
    catalog = load(Path(os.getenv("SITES_DIR", ROOT / "sites")))
    folder = directory(Path(os.environ["MULTI_DIR"]))
    if action == "secrets-check":
        check(catalog, folder)
        print("Secret references verified")
        return
    site, key = os.getenv("SITE"), os.getenv("KEY")
    if action != "secret-set" or key not in catalog.get(site, {}).get("secret_files", []):
        raise ValueError("Select a declared SITE and KEY from secret_files")
    if sys.stdin.isatty():
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            value = getpass.getpass("Secret: ").encode()
    else:
        value = sys.stdin.buffer.read(LIMIT + 1)
    store(folder, site, key, value)
    print("Secret stored. Recreate the service to apply the change.")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except (OSError, EOFError, ValueError, getpass.GetPassWarning) as error:
        sys.exit(str(error))
