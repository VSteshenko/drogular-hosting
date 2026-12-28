"""Validate the site catalog and render the local Compose and Nginx inputs."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys

import site_secrets

ROOT = Path(__file__).resolve().parents[1]
LABEL = r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
FIELDS = {"host", "target", "image", "port", "memory_mb", "pids", "tmp_mb",
          "internal", "environment", "secret_files", "health_path", "cpus"}


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def validate(name, site):
    if name in {"nginx", "default"} or not re.fullmatch(LABEL, name):
        raise ValueError("invalid or reserved service name")
    if not isinstance(site, dict) or site.keys() - FIELDS:
        raise ValueError("expected an object with known site fields")
    host = site.get("host")
    if not isinstance(host, str) or not re.fullmatch(LABEL + r"\.localhost", host):
        raise ValueError("expected host <name>.localhost")
    if ("target" in site) == ("image" in site):
        raise ValueError("specify either target or image")
    if "target" in site and site["target"] not in ("website", "mini-store"):
        raise ValueError("unknown build target")
    if "image" in site and (not isinstance(site["image"], str) or not re.fullmatch(
            r"[a-z0-9][a-z0-9./:_-]*(?::[A-Za-z0-9_.-]+|@sha256:[0-9a-f]{64})", site["image"])):
        raise ValueError("expected a tagged image or digest")
    for key, limit in (("port", 65535), ("memory_mb", 1048576), ("pids", 1048576), ("tmp_mb", 1048576)):
        value = site.get(key, None if key == "port" else 1)
        if type(value) is not int or not 1 <= value <= limit:
            raise ValueError(f"invalid {key}")
    cpus = site.get("cpus", 0.5)
    if type(cpus) not in (int, float) or cpus < 0.01 or (isinstance(cpus, float) and not math.isfinite(cpus)):
        raise ValueError("cpus must be a positive number of at least 0.01")
    if type(site.get("internal", False)) is not bool:
        raise ValueError("internal must be boolean")
    path = site.get("health_path", "/health/ready")
    if not isinstance(path, str) or not re.fullmatch(r"/[a-zA-Z0-9_./-]*", path):
        raise ValueError("invalid health_path")
    env = site.get("environment", {})
    if not isinstance(env, dict) or any(not re.fullmatch(r"[A-Z_][A-Z_0-9]*", k)
                                        or not isinstance(v, str) for k, v in env.items()):
        raise ValueError("expected string environment variables")
    if "MINISTORE_DEMO_PUBLIC_ORIGIN" in env:
        raise ValueError("Mini Store origin is derived from host")
    public = {"MINISTORE_DEMO_MAX_SESSIONS", "MINISTORE_DEMO_SESSION_TTL_SECONDS"}
    if any(key not in public or not re.fullmatch(r"[0-9]{1,10}", value)
           for key, value in env.items()):
        raise ValueError("Only numeric Mini Store settings are public. Migrate credentials to secret_files")
    site_secrets.validate_keys(site.get("secret_files", []))


def load(directory):
    catalog = {}
    hosts = set()
    for file in sorted(directory.glob("*.json")):
        try:
            site = json.loads(file.read_text(), object_pairs_hook=unique)
            validate(file.stem, site)
            if site["host"] in hosts:
                raise ValueError(f"duplicate host {site['host']}")
        except ValueError as error:
            raise ValueError(f"{file}: {error}") from error
        hosts.add(site["host"])
        catalog[file.stem] = site
    if not catalog:
        raise ValueError(f"no sites in {directory}")
    return catalog


ROUTE_LABEL = "org.drogular.hosting.routes"


def route_id(catalog):
    routes = [(name, site["host"], site["port"], site.get("target") == "mini-store",
               site.get("internal", False)) for name, site in sorted(catalog.items())]
    return hashlib.sha256(json.dumps(routes).encode()).hexdigest()


def deployment(output, name, target):
    path = output / "deployments" / (name + ".json")
    if target and path.exists():
        state = json.loads(path.read_text())
        if state["target"] == target:
            return state
    return None


def render(catalog, output, secret_dir=None):
    if (output / "ingress.yaml").exists():
        from ingress_server import guard
        from layout import server_layout
        guard(server_layout(), catalog)
    secret_dir = secret_dir or site_secrets.directory(output)
    secrets = {}
    revision = dict(line.split("=", 1) for line in (ROOT / "website.lock").read_text().splitlines())["revision"]
    networks = {}
    services = {}
    blocks = []
    hosts = [site["host"] for site in catalog.values()]
    for name, site in catalog.items():
        host, port = site["host"], site["port"]
        target = site.get("target")
        env = {k: v.replace("$", "$$") for k, v in site.get("environment", {}).items()}
        extra = ""
        if target:
            variable = "WEBSITE_IMAGE" if target == "website" else "MINISTORE_IMAGE"
            image = "${" + variable + ":-drogular-" + target + ":git-" + revision + "}"
        else:
            image = site["image"]
        state = deployment(output, name, target)
        if state:
            image = state["current"]["image"]
        if target == "mini-store":
            env["MINISTORE_DEMO_PUBLIC_ORIGIN"] = "https://" + host
            extra = "    include /etc/nginx/local/mini-store.inc;\n"
        network = "site-" + name
        networks[network] = {"internal": site.get("internal", False)}
        path = site.get("health_path", "/health/ready")
        services[name] = {
            "extends": {"file": "compose.yaml", "service": "website"},
            "image": image, "networks": [network], "environment": env,
            "restart": "unless-stopped", "cpus": site.get("cpus", 0.5),
            "mem_limit": f"{site.get('memory_mb', 512)}m", "pids_limit": site.get("pids", 64),
            "tmpfs": [f"/tmp:rw,noexec,nosuid,size={site.get('tmp_mb', 32)}m,mode=1777"],
            "healthcheck": {"test": ["CMD", "curl", "-fsS", "-o", "/dev/null",
                                     f"http://127.0.0.1:{port}{path}"]},
        }
        for key in site.get("secret_files", []):
            source = site_secrets.source(secret_dir, name, key)
            identifier = name + "." + key
            secrets[identifier] = {"file": str(source).replace("$", "$$")}
            services[name].setdefault("secrets", []).append({"source": identifier, "target": key})
            env[key] = "/run/secrets/" + key
        blocks.append(f"""server {{
    server_name {host};
    set $backend {name}:{port};
    include /etc/nginx/local/site.inc;
{extra}}}
""")
    services["nginx"] = {"networks": list(networks), "labels": {ROUTE_LABEL: route_id(catalog)}}
    redirect = """server {
    listen 8081;
    server_name %s;
    return 308 https://$host$request_uri;
}
""" % " ".join(hosts)
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Only the routing directory is mounted for the unprivileged Nginx UID.
    routes = output / "nginx/hosts.conf"
    routes.parent.mkdir(exist_ok=True)
    routes.parent.chmod(0o755)
    routes.write_text(redirect + "\n".join(blocks))
    routes.chmod(0o644)
    (output / "hosts").write_text("\n".join(hosts) + "\n")
    config = {"services": services, "networks": networks}
    if secrets:
        config["secrets"] = secrets
    (output / "compose.json").write_text(json.dumps(config, indent=2))


if __name__ == "__main__":
    try:
        sites = load(Path(os.getenv("SITES_DIR", ROOT / "sites")))
        render(sites, Path(os.getenv("MULTI_DIR", ROOT / ".multisite")))
    except (OSError, ValueError) as error:
        sys.exit(str(error))
