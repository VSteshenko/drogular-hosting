"""Explicit ingress lifecycle for an existing private server project."""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

import ingress
import ingress_acme as acme
import ingress_check
import ingress_monitor
import ingress_nginx as nginx
import ingress_preview
from layout import server_layout
from registry import require
import sites

DIRECTORIES = {
    "staging": "https://acme-staging-v02.api.letsencrypt.org/directory",
    "production": "https://acme-v02.api.letsencrypt.org/directory",
}
LEGO = "goacme/lego@sha256:cc00bd4b40d0b167f816840dc315232fec6f6c25a673f275993383a7fd1020af"


def active(state):
    path = state / "ingress.yaml"
    require(not path.is_symlink(), "Unsafe ingress overlay")
    if not path.exists():
        return None
    with path.open() as stream:
        header = stream.readline()
        require(header.startswith("# "), "Missing ingress metadata")
        record = json.loads(header[2:], object_pairs_hook=sites.unique)
        require(isinstance(record, dict) and set(record) == {"domains", "routes", "ca", "bind", "public"}
                and isinstance(record["domains"], dict) and record["domains"]
                and record["ca"] in ("production", "staging", "pebble"), "Invalid ingress metadata")
        return record


def settings(layout):
    path = layout.config / "acme.json"
    require(not path.is_symlink() and path.is_file(), "Configure acme.json first")
    config = json.loads(path.read_text(), object_pairs_hook=sites.unique)
    require(isinstance(config, dict), "Invalid acme.json")
    if config == {"ca": "pebble"}:
        require(layout.base.resolve() != Path("/"), "Pebble requires a disposable SERVER_ROOT")
        return config
    require(config.get("ca") in DIRECTORIES and config.get("accept_tos") is True
            and set(config) == {"ca", "email", "accept_tos", "public_ipv4", "bind_ipv4"}
            and isinstance(config["email"], str) and re.fullmatch(r"[^@\s]+@[^@\s]+", config["email"])
            and all(isinstance(config[k], str) for k in ("public_ipv4", "bind_ipv4"))
            and ingress_check.valid_ip(config["public_ipv4"], public=True)
            and ingress_check.valid_ip(config["bind_ipv4"]), "Invalid server ACME settings")
    return config


def desired(layout, catalog):
    config = settings(layout)
    domains = ingress.mappings(layout.config / "ingress.json", catalog)
    require(domains, "Map at least one site in ingress.json")
    return dict(domains=domains, routes=sites.route_id(catalog), ca=config["ca"],
                public=config.get("public_ipv4"), bind=config.get("bind_ipv4"))


def nginx_files(layout, catalog, record, issued):
    domains = record["domains"]
    return {
        layout.acme / "proxy.inc": (sites.ROOT / "nginx/conf.d/proxy.inc").read_text(),
        layout.acme / "health.conf": (sites.ROOT / "nginx/multisite/health.inc").read_text()
        + "\ninclude /etc/nginx/sites/ingress.conf;\n",
        layout.state / "nginx/ingress.conf": nginx.routes(
            catalog, domains, domains if issued else set(), pebble=record["ca"] == "pebble", server=True),
    }


def summary(layout, catalog):
    record = active(layout.state)
    domains = ingress.mappings(layout.config / "ingress.json", catalog)
    if not record:
        return {"mode": "private", "domains": domains, "changed": False}
    changed = record != desired(layout, catalog)
    issued = (layout.state / "tls/public").exists()
    if not changed:
        files = nginx_files(layout, catalog, record, issued)
        files[layout.state / "ingress.yaml"] = overlay(record, catalog)
        changed = any(path.is_symlink() or not path.is_file() or path.read_text() != expected
                      for path, expected in files.items())
    return {"mode": "https" if issued else "challenge",
            "domains": record["domains"], "ca": record["ca"], "changed": changed}


def guard(layout, catalog):
    require(layout is not None, "Server overlay requires LAYOUT=server")
    if active(layout.state):
        require(not summary(layout, catalog)["changed"],
                "Ingress changed. Disable and reapply ingress before updating routes.")


def overlay(record, catalog):
    test = record["ca"] == "pebble"
    text = "# " + json.dumps(record, sort_keys=True) + "\n" + nginx.ports(record["bind"], ephemeral=test)
    text += '    volumes:\n      - "${MULTI_DIR}/acme/health.conf:/etc/nginx/conf.d/default.conf:ro"\n'
    text += '      - "${MULTI_DIR}/acme/proxy.inc:/etc/nginx/conf.d/proxy.inc:ro"\n'
    if test:
        networks = {key: {} for key in ("site-" + name for name in catalog)}
        networks["acme"] = {"aliases": sorted(record["domains"].values())}
        text += "    networks: !override " + json.dumps(networks) + "\n"
    for name, host in sorted(record["domains"].items()):
        if catalog[name].get("target") == "mini-store":
            text += f'  {name}:\n    environment:\n      MINISTORE_DEMO_PUBLIC_ORIGIN: "https://{host}"\n'
    if test:
        text += "networks:\n  acme:\n    internal: true\n"
    return text


def execute(command, *args, capture=False, env=None):
    return subprocess.run([*command, *args], check=True, timeout=300, env=env, text=True,
                          stdout=subprocess.PIPE if capture else sys.stderr).stdout


def endpoint(command, port, record):
    value = execute(command, "port", "nginx", str(port), capture=True).strip()
    address, number = value.rsplit(":", 1)
    require(address == (record["bind"] or "127.0.0.1"), "Unexpected public listener address")
    return address, int(number)


def check_https(state, command, record, catalog, only=None):
    address, port = endpoint(command, nginx.HTTPS, record)
    bundle = state / "tls/public"
    trust = bundle / "root.pem" if record["ca"] != "production" else None
    domains = {k: v for k, v in record["domains"].items() if only is None or only == k}
    acme.served(state, domains, bundle, address=address, port=port)
    for name, host in domains.items():
        path = "/demo" if catalog[name].get("target") == "mini-store" else "/"
        require(ingress_monitor.probe(host, path, address, port, trust)["http"] == 200,
                f"{host}: public HTTPS failed")


def isolated_project(layout, command):
    return (layout.base.resolve() != Path("/") and "-p" in command
            and re.fullmatch(r"drogular-(?:ingress|bootstrap)-test-[a-z0-9_-]+",
                             command[command.index("-p") + 1]))


def challenge(layout, command, catalog, record):
    state = layout.state
    test = record["ca"] == "pebble"
    if test:
        require(isolated_project(layout, command), "Use an isolated test project")
        if not (state / "pebble").exists():
            ingress_preview.prepare_pebble(state)
    else:
        checks = ingress_check.report(ingress.plan(layout.sites, layout.config / "ingress.json"),
                                      record["public"], record["bind"])
        require(checks["ready"], "Ingress preflight failed. Run make ingress-check with the server addresses.")
        if record["ca"] == "staging":
            require((layout.config / "staging-roots.pem").is_file(), "Provide staging-roots.pem")
    generated = json.loads((state / "compose.json").read_text())
    require(generated["services"]["nginx"]["labels"][sites.ROUTE_LABEL] == record["routes"],
            "Regenerate the private stack first")
    require(not (state / "tls/public").is_symlink(), "Unexpected active certificate pointer")
    folder = state / "nginx/acme/.well-known/acme-challenge"
    for directory in (folder.parent.parent, folder.parent, folder):
        require(not directory.is_symlink(), "Unsafe HTTP-01 webroot")
        directory.mkdir(exist_ok=True)
        directory.chmod(0o755)
    for path, content in nginx_files(layout, catalog, record, False).items():
        acme.replace(path, content)
    target = state / "ingress.yaml"
    candidate = state / "ingress.next.yaml"
    acme.replace(candidate, overlay(record, catalog))
    trial = [*command, "-f", candidate]
    started = False
    try:
        execute(trial, "config", "-q")
        execute(trial, "run", "--rm", "--no-deps", "-T", "--entrypoint", "nginx", "nginx", "-t")
        started = True
        execute(trial, "up", "-d", "--wait", "--wait-timeout", "75")
        address, port = endpoint(trial, nginx.HTTP, record)
        with tempfile.NamedTemporaryFile(dir=folder, prefix="probe-") as token:
            token.write(b"ok")
            token.flush()
            os.chmod(token.name, 0o644)
            for host in record["domains"].values():
                body = execute(["curl", "-q", "--noproxy", "*", "-fsS", "--max-time", "5",
                                "--connect-to", f"{host}:80:{address}:{port}",
                                f"http://{host}/.well-known/acme-challenge/{Path(token.name).name}"], capture=True)
                require(body == "ok", "HTTP-01 route probe failed")
        candidate.replace(target)
    except BaseException:
        if started:
            execute(command, "up", "-d", "--wait", "--wait-timeout", "75")
        raise
    finally:
        candidate.unlink(missing_ok=True)


def obtain(layout, command, record, candidate, selected):
    ca = record["ca"]
    store = layout.acme / ca
    require(not store.is_symlink(), "Unsafe ACME account path")
    store.mkdir(mode=0o700, exist_ok=True)
    require(not store.stat().st_mode & 0o077, "Expected private ACME account path")
    if ca == "pebble":
        def runner(stage, *args, capture=False):
            env = dict(os.environ, ACME_UID=str(os.getuid()), ACME_GID=str(os.getgid()),
                       ACME_LEGO_DIR=str(store))
            return execute([*command, "-f", str(sites.ROOT / "compose.acme.yaml")], *args,
                           capture=capture, env=env)
        runner(layout.state, "up", "-d", "--no-deps", "pebble")
        acme.obtain(layout.state, candidate, record["domains"], selected, runner=runner, store=store)
        return
    config = settings(layout)
    trust = None
    if ca == "staging":
        trust = candidate / "root.pem"
        shutil.copyfile(layout.config / "staging-roots.pem", trust)

    def issue(*args):
        execute(["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
                 "-v", f"{store}:/state", "-v", f"{layout.state}/nginx/acme:/webroot", LEGO], *args)
    acme.issue(layout.state, candidate, record["domains"], selected, trust, store,
               issue, DIRECTORIES[ca], config["email"])


def rotate(layout, command, record, catalog, selected):
    state = layout.state
    link = state / "tls/public"
    old = link.resolve(strict=True) if link.is_symlink() else None
    if old:
        require(old.parent == link.parent.resolve() and old.name.startswith("bundle-"), "Invalid TLS pointer")
    config = state / "nginx/ingress.conf"
    before = config.read_text()
    candidate = Path(tempfile.mkdtemp(dir=link.parent, prefix="bundle-")).resolve()

    def reload():
        execute(command, "exec", "-T", "nginx", "nginx", "-t")
        execute(command, "exec", "-T", "nginx", "nginx", "-s", "reload")
        if link.exists():
            for _ in range(2):
                check_https(state, command, record, catalog)
                time.sleep(0.3)

    try:
        obtain(layout, command, record, candidate, selected)
        candidate.chmod(0o755)
        try:
            acme.switch(state, candidate)
            acme.replace(config, nginx.routes(catalog, record["domains"], record["domains"],
                                              pebble=record["ca"] == "pebble", server=True))
            reload()
        except BaseException:
            if old:
                acme.switch(state, old)
            else:
                link.unlink(missing_ok=True)
            acme.replace(config, before)
            reload()
            raise
    finally:
        if link.resolve() != candidate:
            shutil.rmtree(candidate)
    if old:
        shutil.rmtree(old)


def manage(layout, command, action):
    state = layout.state
    path = state / "ingress.yaml"
    if action == "tls-timer-plan":
        from services import SCHEDULE
        return {"timer": "drogular-tls.timer", "schedule": SCHEDULE["tls"], "target": "server-tls"}
    if action == "ingress-disable":
        # A damaged overlay must never prevent reconciliation with the private stack.
        if path.is_symlink() or path.exists():
            cleanup = ["--remove-orphans"] if isolated_project(layout, command) else []
            execute(command, "up", "-d", "--wait", "--wait-timeout", "75", *cleanup)
            path.unlink()
            link = state / "tls/public"
            bundle = link.resolve()
            link.unlink(missing_ok=True)
            if bundle.parent == link.parent.resolve() and bundle.name.startswith("bundle-") and bundle.is_dir():
                shutil.rmtree(bundle)
            (state / "nginx/ingress.conf").unlink(missing_ok=True)
        return {"mode": "private"}
    record = active(state)
    catalog = sites.load(layout.sites)
    if action == "ingress-status":
        return summary(layout, catalog)
    require(layout.acme.is_dir(), "Run make server-init first")
    expected = desired(layout, catalog)
    if record:
        guard(layout, catalog)
    else:
        require(action in ("ingress-challenge", "ingress-enable"), "Run ingress-challenge first")
        challenge(layout, command, catalog, expected)
        record = expected
    command = [*command, "-f", str(path)]
    if action == "ingress-challenge":
        return summary(layout, catalog)
    require(action in ("tls-issue", "tls-renew", "tls-status", "ingress-enable"), "Invalid ingress command")
    domains = record["domains"]
    issued = (state / "tls/public").exists()
    if action == "tls-issue":
        require(not issued, "Certificates already issued. Use tls-renew")
    if not issued:
        require(action in ("tls-issue", "ingress-enable"), "No public certificate yet")
    selected = set() if issued else set(domains.values())
    if issued and action == "tls-renew":
        selected = {host for host, info in acme.status(state, domains).items()
                    if info["due"] or (record["ca"] == "pebble" and os.getenv("FORCE") == "1")}
    if selected:
        job = "tls-renew" if issued else "tls-issue"
        try:
            rotate(layout, command, record, catalog, selected)
        except (Exception, KeyboardInterrupt):
            ingress_monitor.journal(layout.acme / record["ca"], job, selected, "failed")
            raise
        ingress_monitor.journal(layout.acme / record["ca"], job, selected, "ok")
    check_https(state, command, record, catalog)
    return {"mode": "https", "certificates": acme.status(state, domains)}


if __name__ == "__main__":
    try:
        layout = server_layout()
        require(layout, "Expected server layout")
        lock = layout.state / "deployments/update.lock"
        require(not lock.is_symlink(), "Unsafe update lock")
        with lock.open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print(json.dumps(manage(layout, sys.argv[2:], sys.argv[1]), indent=2))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as error:
        sys.exit(str(error))
