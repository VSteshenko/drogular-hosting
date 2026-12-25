"""Manage a single catalog service without reconciling its neighbors."""
import json
import os
from pathlib import Path
import subprocess
import sys

from sites import ROOT, ROUTE_LABEL, load, render, route_id


def main(action, compose):
    catalog = load(Path(os.environ.get("SITES_DIR", ROOT / "sites")))
    if action == "site-list":
        for name, site in catalog.items():
            print(f"{name}\thttps://{site['host']}")
        return

    name = os.environ.get("SITE", "")
    if name not in catalog:
        raise ValueError(f"Expected SITE=<name>. Available sites: {', '.join(catalog)}")

    output = Path(os.environ["MULTI_DIR"])

    def run(*args, capture=False):
        return subprocess.run([*compose, *args], check=True, text=True,
                              stdout=subprocess.PIPE if capture else None).stdout

    if not (output / "compose.json").exists():
        render(catalog, output)

    if action == "site-status":
        run("ps", "--all", name)
    elif action == "site-logs":
        generated = json.loads((output / "compose.json").read_text())
        blocked = "Application logs suppressed for a service with secret mounts"
        if catalog[name].get("secret_files") or generated["services"].get(name, {}).get("secrets"):
            raise ValueError(blocked)
        # Re-rendering a catalog does not remove mounts from old containers.
        for container in run("ps", "--all", "-q", name, capture=True).split():
            mounts = subprocess.check_output(
                ["docker", "inspect", "--format", "{{range .Mounts}}{{println .Destination}}{{end}}",
                 container], text=True)
            if any(path.startswith("/run/secrets/") for path in mounts.splitlines()):
                raise ValueError(blocked)
        run("logs", "--tail", "100", name)
    elif action == "site-down":
        run("stop", name)
    elif action in ("site-up", "site-restart"):
        running = run("ps", "--status", "running", "-q", "nginx", capture=True).strip()
        if running:
            # Generated files may be newer than the running proxy.
            label = '{{index .Config.Labels "' + ROUTE_LABEL + '"}}'
            active = subprocess.check_output(
                ["docker", "inspect", "--format", label, running], text=True
            ).strip()
            if active != route_id(catalog):
                raise ValueError("Site routes changed. Run make multi-up to apply them.")
        render(catalog, output)
        if not running:
            subprocess.run(["sh", "scripts/local-tls.sh", "multisite"], check=True)
        flags = ["--force-recreate"] if action == "site-restart" else []
        run("up", "-d", "--no-deps", "--wait", "--wait-timeout", "60", *flags, name)
        if not running:
            run("up", "-d", "--no-deps", "--wait", "--wait-timeout", "60", "nginx")
    else:
        raise ValueError(f"Unknown action: {action}")


if __name__ == "__main__":
    try:
        main(sys.argv[1], sys.argv[2:])
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
    except (ValueError, OSError) as error:
        sys.exit(str(error))
