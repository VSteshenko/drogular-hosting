"""Rehearse public routing in an isolated loopback-only Compose project."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import ingress
import ingress_nginx
import sites
from sites import ROOT


def compose_command(stage):
    env = ["env", f"MULTI_DIR={stage}"]
    extra = []
    if (stage / "pebble").is_dir():
        env.extend([f"ACME_UID={os.getuid()}", f"ACME_GID={os.getgid()}"])
        extra = ["-f", "compose.acme.yaml"]
    return [*env, "docker", "compose", "-p", stage.parent.name.lstrip("."),
            "--env-file", ".env.production.example", "-f", "compose.multisite.yaml",
            "-f", stage / "compose.json", "-f", stage / "ports.yaml", *extra]


def compose(stage, *args, capture=False):
    return subprocess.run([*compose_command(stage), *args], cwd=ROOT, check=True, text=True,
                          stdout=subprocess.PIPE if capture else None).stdout


def certificate(directory, host):
    directory.mkdir()
    directory.chmod(0o755)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
                    "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2",
                    "-subj", "/CN=preview", "-addext", "subjectAltName=DNS:" + host,
                    "-addext", "basicConstraints=critical,CA:FALSE", "-addext",
                    "extendedKeyUsage=serverAuth", "-out", "cert.pem", "-keyout", "key.pem"],
                   cwd=directory, check=True)
    # The unprivileged container reads through a mount inside a private stage.
    for file in ("cert.pem", "key.pem"):
        (directory / file).chmod(0o644)


def prepare_pebble(stage):
    certificate(stage / "pebble", "pebble")
    (stage / "pebble/key.pem").chmod(0o600)
    (stage / "pebble/pebble.json").write_text(json.dumps({"pebble": {
        "listenAddress": "0.0.0.0:14000", "managementListenAddress": "0.0.0.0:15000",
        "certificate": "/config/cert.pem", "privateKey": "/config/key.pem",
        "httpPort": ingress_nginx.HTTP, "tlsPort": ingress_nginx.HTTPS}}))


def stage_config(stage, catalog, domains, certified, acme=False):
    sites.render(catalog, stage, ROOT / ".multisite/secrets")
    subprocess.run(["sh", "scripts/local-tls.sh", "multisite"], cwd=ROOT, check=True,
                   env=dict(os.environ, MULTI_DIR=str(stage)))
    config = stage / "compose.json"
    data = json.loads(config.read_text())
    if acme:
        prepare_pebble(stage)
        (stage / "lego").mkdir(mode=0o700)
        networks = data["services"]["nginx"]["networks"]
        data["services"]["nginx"]["networks"] = {**dict.fromkeys(networks),
                                                   "acme": {"aliases": list(domains.values())}}
    for name in (domains if acme else certified):
        if not acme:
            certificate(stage / "tls" / name, domains[name])
        if catalog[name].get("target") == "mini-store":
            env = data["services"][name]["environment"]
            env["MINISTORE_DEMO_PUBLIC_ORIGIN"] = "https://" + domains[name]
    config.write_text(json.dumps(data, indent=2))
    (stage / "ports.yaml").write_text(ingress_nginx.ports())
    if acme:
        shutil.copyfile(stage / "nginx/hosts.conf", stage / "local.conf")
    with (stage / "nginx/hosts.conf").open("a") as out:
        out.write(ingress_nginx.routes(catalog, domains, certified, pebble=acme))
    challenge = stage / "nginx/acme/.well-known/acme-challenge"
    challenge.mkdir(parents=True)
    for folder in (challenge, challenge.parent, challenge.parent.parent):
        folder.chmod(0o755)
    token = challenge / "preview-token"
    token.write_text("preview-ok")
    token.chmod(0o644)
    probes = {name: {"host": host, "tls": name in certified,
                     "path": "/demo" if catalog[name].get("target") == "mini-store" else "/"}
              for name, host in domains.items()}
    (stage / "probes.json").write_text(json.dumps(probes))
    compose(stage, "config", "-q")
    compose(stage, "run", "--rm", "--no-deps", "-T", "--entrypoint", "nginx", "nginx", "-t")


def request(stage, host, path, cert=None, *options):
    scheme, port = ("https", 443) if cert else ("http", 80)
    target = json.loads((stage / "published.json").read_text())[scheme]
    args = ["curl", "-q", "-sS", "--noproxy", "*", "--max-time", "8",
            "--connect-to", f"{host}:{port}:127.0.0.1:{target}"]
    if cert:
        args.extend(["--cacert", cert])
    return subprocess.check_output([*args, *options, f"{scheme}://{host}{path}"], text=True)


class PendingRedirect(ValueError):
    """A challenge-only worker may still return 404 immediately after reload."""


def verify(stage):
    for name, route in json.loads((stage / "probes.json").read_text()).items():
        host = route["host"]
        if request(stage, host, "/.well-known/acme-challenge/preview-token") != "preview-ok":
            raise ValueError(f"{host}: challenge failed")
        if route["tls"]:
            cert = stage / "tls" / name / "cert.pem"
            if (stage / "pebble").exists():
                cert = stage / "tls/public/root.pem"
            request(stage, host, route["path"], cert, "-f", "-o", os.devnull)
            redirect = request(stage, host, "/", None, "-o", os.devnull, "-w", "%{http_code} %{redirect_url}")
            if redirect.strip() == "404":
                raise PendingRedirect(f"{host}: challenge-only HTTP response")
            if redirect != f"308 https://{host}/":
                raise ValueError(f"{host}: redirect failed")
        elif request(stage, host, "/", None, "-o", os.devnull, "-w", "%{http_code}") != "404":
            raise ValueError(f"{host}: unexpected HTTP route")


def start(stage):
    compose(stage, "up", "-d", "--wait", "--wait-timeout", "75", "--remove-orphans")
    published = {}
    for scheme, port in (("http", ingress_nginx.HTTP), ("https", ingress_nginx.HTTPS)):
        binding = compose(stage, "port", "nginx", str(port), capture=True).strip()
        address, number = binding.rsplit(":", 1)
        if address != "127.0.0.1":
            raise ValueError("Unexpected preview listener")
        published[scheme] = int(number)
    (stage / "published.json").write_text(json.dumps(published))
    verify(stage)


def active(root):
    current = root / "current"
    if not current.is_symlink():
        return None
    stage = current.resolve(strict=True)
    if stage.parent != root.resolve() or not stage.name.startswith("candidate-"):
        raise ValueError("Invalid preview pointer")
    return stage


def enable(root, catalog, domains, certified, acme=False):
    if not domains:
        raise ValueError("No domains mapped. Use ingress-disable to stop the preview.")
    current = root / "current"
    previous = active(root)
    if previous and (previous / "pebble").exists():
        raise ValueError("Stop the ACME rehearsal with ingress-disable first")
    stage = Path(tempfile.mkdtemp(dir=root, prefix="candidate-"))
    try:
        stage_config(stage, catalog, domains, certified, acme)
        try:
            start(stage)
            pending = root / "pending"
            pending.unlink(missing_ok=True)
            pending.symlink_to(stage.name)
            pending.replace(current)
        except BaseException:
            if previous:
                start(previous)
            else:
                compose(stage, "down", "--remove-orphans")
            raise
    except BaseException:
        shutil.rmtree(stage)
        raise
    if previous:
        shutil.rmtree(previous)


def disable(root):
    current = root / "current"
    stage = active(root)
    if stage:
        compose(stage, "down", "--remove-orphans")
        current.unlink()
        shutil.rmtree(stage)


@contextmanager
def locked(root):
    root.mkdir(exist_ok=True, mode=0o700)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise ValueError("Expected a private preview directory")
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def main(action):
    if os.getenv("LAYOUT", "local") != "local":
        raise ValueError("Preview requires LAYOUT=local. Server activation is disabled.")
    root = ROOT / ".drogular-ingress-preview"
    if action == "tls-timer-plan":
        from ingress_acme import timer_plan
        print(json.dumps(timer_plan(ROOT), indent=2))
        return
    with locked(root):
        if action == "ingress-disable":
            disable(root)
        elif action == "ingress-status":
            stage = active(root)
            if stage:
                compose(stage, "ps")
                verify(stage)
                print((stage / "probes.json").read_text())
            else:
                print("Preview disabled")
        elif action.startswith("tls-"):
            import ingress_acme
            ingress_acme.manage(root, action)
        elif action in ("ingress-enable", "ingress-challenge"):
            catalog = sites.load(Path(os.getenv("SITES_DIR", ROOT / "sites")))
            domains = ingress.mappings(ROOT / "ingress.json", catalog)
            enable(root, catalog, domains, set(domains) if action == "ingress-enable" else set())
            print("Preview active on 127.0.0.1:18080 and 127.0.0.1:18443")
        else:
            raise ValueError("Unknown preview command")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
