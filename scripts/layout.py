"""Plan and initialize the persistent multi-site server directories."""
import json
import os
from pathlib import Path
import sys
import tempfile

from sites import ROOT, load

APP = "drogular-hosting"


class ServerLayout:
    def __init__(self, prefix):
        base = Path(prefix)
        if not base.is_absolute() or ".." in base.parts:
            raise ValueError("SERVER_ROOT must be an absolute path without '..'")
        self.base = base
        self.code = base / "opt" / APP
        self.config = base / "etc" / APP
        self.state = base / "var/lib" / APP
        self.sites = self.config / "sites"
        self.acme = self.state / "acme"
        self.env = self.config / "hosting.env"
        self.dirs = (self.code, self.code / "releases", self.config, self.sites,
                     self.config / "secrets", self.state, self.state / "deployments",
                     self.state / "monitoring", self.state / "backups",
                     self.state / "volumes", self.acme, self.state / "tls", self.state / "nginx")

    def plan(self):
        import ingress
        path = self.config / "ingress.json"
        domains = {}
        if path.exists() or path.is_symlink():
            domains = ingress.mappings(path, load(self.sites if self.sites.exists() else ROOT / "sites"))
        return {"ingress": {"domains": domains, "activate": False},
                "directories": [str(p) for p in self.dirs], "environment": str(self.env),
                "reserved_current": str(self.code / "current")}

    def validate(self, initializing=False):
        for path in (*self.dirs, self.env):
            for part in path.relative_to(self.base).parents:
                if (self.base / part).is_symlink():
                    raise ValueError(f"Unexpected symlink above {path}")
            if path.is_symlink():
                raise ValueError(f"Unexpected symlink: {path}")
            # Existing 0.6 installations can still run before server-init provisions ACME.
            if (initializing or path == self.acme) and not path.exists():
                continue
            if not (path.is_file() if path == self.env else path.is_dir()):
                raise ValueError(f"Missing or invalid {path}. Run make server-init first")
            if path in (self.config, self.state, self.env, self.config / "secrets", self.acme):
                if path.stat().st_mode & 0o077:
                    raise ValueError(f"Expected owner-only access to {path}")

    def initialize(self, source=ROOT):
        self.validate(initializing=True)
        seed = not self.sites.exists()
        for path in self.dirs:
            if path != self.sites:
                path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.env.exists():
            self.env.touch(mode=0o600, exist_ok=False)
        if seed:
            # Publish the entire catalog together so a failed copy can be retried.
            with tempfile.TemporaryDirectory(dir=self.config) as staging:
                catalog = Path(staging) / "sites"
                catalog.mkdir(mode=0o700)
                for src in sorted((source / "sites").glob("*.json")):
                    if src.is_symlink():
                        raise ValueError(f"Unexpected symlink: {src}")
                    (catalog / src.name).write_bytes(src.read_bytes())
                load(catalog)
                catalog.rename(self.sites)
        self.validate()


def server_layout():
    if os.getenv("LAYOUT", "local") == "local":
        return None
    if os.getenv("LAYOUT") != "server":
        raise ValueError("Expected LAYOUT=local or server")
    layout = ServerLayout(os.environ["SERVER_ROOT"])
    if (Path(os.environ["MULTI_DIR"]) != layout.state or
            Path(os.environ["SITES_DIR"]) != layout.sites):
        raise ValueError("Server paths must match SERVER_ROOT")
    layout.validate()
    return layout


if __name__ == "__main__":
    try:
        if sys.argv[1] == "check":
            server_layout()
        else:
            layout = ServerLayout(os.environ["SERVER_ROOT"])
            if sys.argv[1] == "server-init":
                os.umask(0o077)
                layout.initialize()
            print(json.dumps(layout.plan(), indent=2))
    except (OSError, KeyError, ValueError) as error:
        sys.exit(str(error))
