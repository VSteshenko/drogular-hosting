"""Preview public domain mappings without changing local routes."""
import json
import os
from pathlib import Path
import re
import sys

from layout import server_layout
from sites import ROOT, load, unique

LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def domain(value):
    if not isinstance(value, str) or not value.isascii() or len(value) > 253:
        raise ValueError("expected an ASCII DNS name of at most 253 characters")
    name = value.lower()
    labels = name.split(".")
    if (len(labels) < 2 or labels[-1] == "localhost" or labels[-1].isdigit()
            or any(not LABEL.fullmatch(label) for label in labels)):
        raise ValueError("expected a public DNS name such as www.example.org")
    return name


def read_config(path, catalog):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("expected a regular file")
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    return {"domains": validate_config(json.loads(raw, object_pairs_hook=unique), catalog)}


def mappings(path, catalog):
    config = read_config(path, catalog)
    return config["domains"] if config else {}


def validate_config(config, catalog):
    if (not isinstance(config, dict) or set(config) != {"domains"}
            or not isinstance(config["domains"], dict)):
        raise ValueError('expected {"domains": {"site-id": "example.org"}}')
    result = {}
    owners = {}
    for site, value in config["domains"].items():
        if site not in catalog:
            raise ValueError(f"unknown site {site!r}")
        try:
            host = domain(value)
        except ValueError as error:
            raise ValueError(f"{site}: {error}") from error
        if host in owners:
            raise ValueError(f"duplicate domain for {site} and {owners[host]}")
        owners[host] = site
        result[site] = host
    return result


def plan(directory, path):
    catalog = load(directory)
    try:
        hosts = mappings(path, catalog)
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from error
    sites = []
    for name, site in sorted(catalog.items()):
        host = hosts.get(name)
        sites.append({"id": name, "local_host": site["host"], "public_host": host,
                      "visibility": "public" if host else "private",
                      "https_origin": f"https://{host}" if host else None})
    return {"sites": sites}


def current_plan():
    layout = server_layout()
    directory = layout.sites if layout else Path(os.getenv("SITES_DIR", ROOT / "sites"))
    config = (layout.config if layout else ROOT) / "ingress.json"
    return plan(directory, config)


if __name__ == "__main__":
    try:
        print(json.dumps(current_plan(), indent=2))
    except (OSError, KeyError, ValueError, RecursionError) as error:
        sys.exit(str(error))
