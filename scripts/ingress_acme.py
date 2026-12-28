"""Issue and rotate per-site certificates in the isolated Pebble rehearsal."""
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import time

import ingress
import ingress_nginx
import ingress_monitor
import ingress_preview as preview
import sites

RENEW_BEFORE = 30 * 86400


def openssl(*args):
    return subprocess.check_output(["openssl", *args], timeout=15)


def validate(pair, host, trust):
    cert, key = pair / "cert.pem", pair / "key.pem"
    ca = ["-CAfile", trust] if trust else []
    openssl("verify", "-purpose", "sslserver", "-verify_hostname", host,
            *ca, "-untrusted", cert, cert)
    openssl("x509", "-in", cert, "-noout", "-checkend", "3600")
    if openssl("x509", "-in", cert, "-pubkey", "-noout") != openssl("pkey", "-in", key, "-pubout"):
        raise ValueError(f"{host}: certificate and key differ")


def obtain(stage, candidate, domains, selected, *, runner=None, store=None):
    runner = runner or preview.compose
    trust = candidate / "root.pem"
    trust.write_text(runner(stage, "run", "--rm", "--no-deps", "-T", "root-fetch",
                                    "-fsS", "--cacert", "/trust.pem", "--retry", "2", "--retry-delay", "1",
                                    "--retry-connrefused", "--max-time", "10",
                                    "https://pebble:15000/roots/0", capture=True))
    issue(stage, candidate, domains, selected, trust, store or stage / "lego",
          lambda *args: runner(stage, "run", "--rm", "--no-deps", "-T", "issuer", *args),
          "https://pebble:14000/dir", "preview@drogular.test")


def issue(stage, candidate, domains, selected, trust, store, run, directory, email):
    for name, host in domains.items():
        if host not in selected:
            shutil.copytree(stage / "tls/public" / name, candidate / name)
            validate(candidate / name, host, trust)
            continue
        state = store / "certificates"
        command = ["run"]
        if (state / (host + ".crt")).exists():
            # The deployed certificate drives the renewal window, not the client cache.
            command = ["renew", "--days", "9999", "--ari-disable", "--no-random-sleep"]
        run("--server", directory, "--email", email,
            "--accept-tos", "--path", "/state", "--domains", host,
            "--http", "--http.webroot", "/webroot", *command)
        pair = candidate / name
        pair.mkdir()
        pair.chmod(0o755)
        for suffix, filename in ((".crt", "cert.pem"), (".key", "key.pem")):
            shutil.copyfile(state / (host + suffix), pair / filename)
            (pair / filename).chmod(0o644)
        validate(pair, host, trust)


def served(stage, hosts, bundle, *, address="127.0.0.1", port=None):
    if not port:
        port = json.loads((stage / "published.json").read_text())["https"]
    root = bundle / "root.pem"
    context = ssl.create_default_context(cafile=str(root) if root.exists() else None)
    for name, host in hosts.items():
        leaf = (bundle / name / "cert.pem").read_text().split("-----END CERTIFICATE-----")[0]
        expected = ssl.PEM_cert_to_DER_cert(leaf + "-----END CERTIFICATE-----")
        for attempt in range(20):
            try:
                with socket.create_connection((address, port), timeout=3) as sock:
                    with context.wrap_socket(sock, server_hostname=host) as conn:
                        if conn.getpeercert(binary_form=True) == expected:
                            break
            except OSError:
                pass
            time.sleep(0.25)
        else:
            raise ValueError(f"{host}: unexpected served certificate")


def verify_reload(stage, domains, bundle):
    # During graceful reload an old worker can still accept a new handshake.
    # Require two successful probe rounds before discarding the rollback copy.
    consecutive = 0
    for attempt in range(10):
        try:
            if bundle:
                served(stage, domains, bundle)
            preview.verify(stage)
        except (subprocess.CalledProcessError, preview.PendingRedirect) as error:
            if attempt == 9 or (isinstance(error, subprocess.CalledProcessError)
                                and error.returncode not in (35, 60)):
                raise
            consecutive = 0
        else:
            consecutive += 1
            if consecutive == 2:
                return
        time.sleep(0.3)
    raise ValueError("Unstable HTTPS routes after reload")


def replace(path, text):
    stream = tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False)
    work = Path(stream.name)
    try:
        with stream:
            stream.write(text)
        work.chmod(0o644)
        work.replace(path)
    finally:
        work.unlink(missing_ok=True)


def reload(stage):
    for args in (("-t",), ("-s", "reload")):
        preview.compose(stage, "exec", "-T", "nginx", "nginx", *args)


def switch(stage, bundle):
    pending = stage / "tls/next"
    pending.unlink(missing_ok=True)
    pending.symlink_to(bundle.name)
    pending.replace(stage / "tls/public")


def rotate(stage, catalog, domains, selected):
    tls = stage / "tls"
    link = tls / "public"
    previous = link.resolve(strict=True) if link.is_symlink() else None
    if previous and (previous.parent != tls or not previous.name.startswith("bundle-")):
        raise ValueError("Invalid certificate pointer")
    config = stage / "nginx/hosts.conf"
    probes = stage / "probes.json"
    old_config, old_probes = config.read_text(), probes.read_text()
    candidate = Path(tempfile.mkdtemp(dir=tls, prefix="bundle-"))
    try:
        obtain(stage, candidate, domains, selected)
        candidate.chmod(0o755)
        try:
            switch(stage, candidate)
            replace(config, (stage / "local.conf").read_text() +
                    ingress_nginx.routes(catalog, domains, domains, pebble=True))
            replace(probes, json.dumps({k: dict(v, tls=True) for k, v in json.loads(old_probes).items()}))
            reload(stage)
            verify_reload(stage, domains, candidate)
        except BaseException:
            if previous:
                switch(stage, previous)
            else:
                link.unlink(missing_ok=True)
            replace(config, old_config)
            replace(probes, old_probes)
            reload(stage)
            verify_reload(stage, domains, previous)
            raise
    finally:
        if link.resolve() != candidate:
            shutil.rmtree(candidate)
    if previous:
        shutil.rmtree(previous)


def status(stage, domains):
    result = {}
    for name, host in domains.items():
        cert = stage / "tls/public" / name / "cert.pem"
        info = openssl("x509", "-in", cert, "-noout", "-enddate", "-serial").decode()
        values = dict(line.split("=", 1) for line in info.splitlines())
        values["due"] = ssl.cert_time_to_seconds(values["notAfter"]) <= time.time() + RENEW_BEFORE
        result[host] = values
    return result


def attempt(stage, catalog, domains, action, selected):
    try:
        rotate(stage, catalog, domains, selected)
    except (Exception, KeyboardInterrupt):
        ingress_monitor.journal(stage, action, selected, "failed")
        raise
    ingress_monitor.journal(stage, action, selected, "ok")


def manage(root, action):
    catalog = sites.load(Path(os.getenv("SITES_DIR", sites.ROOT / "sites")))
    domains = ingress.mappings(sites.ROOT / "ingress.json", catalog)
    stage = preview.active(root)
    if not stage and action == "tls-issue":
        preview.enable(root, catalog, domains, set(), acme=True)
        stage = preview.active(root)
    if not stage or not (stage / "pebble").exists():
        raise ValueError("Start with ingress-disable followed by tls-issue")
    labels = json.loads((stage / "compose.json").read_text())["services"]["nginx"]["labels"]
    if sites.route_id(catalog) != labels[sites.ROUTE_LABEL]:
        raise ValueError("Site routes changed. Recreate the ACME rehearsal.")
    live = json.loads((stage / "probes.json").read_text())
    if domains != {k: v["host"] for k, v in live.items()}:
        raise ValueError("Mappings changed. Recreate the ACME rehearsal.")
    if action == "tls-issue":
        if (stage / "tls/public").exists():
            raise ValueError("Already issued. Use tls-renew.")
        attempt(stage, catalog, domains, action, set(domains.values()))
    elif not (stage / "tls/public").exists():
        raise ValueError("Issuance incomplete. Retry tls-issue.")
    elif action == "tls-renew":
        selected = {host for host, info in status(stage, domains).items()
                    if info["due"] or os.getenv("FORCE") == "1"}
        if selected:
            attempt(stage, catalog, domains, action, selected)
    elif action != "tls-status":
        raise ValueError("Unknown TLS command")
    served(stage, domains, stage / "tls/public")
    print(json.dumps(status(stage, domains), indent=2))


def timer_plan(checkout):
    """Render a separate user timer for the Linux rehearsal, without installing it."""
    from services import SCHEDULE, managed
    if any(ord(c) < 32 or c in "%$" for c in str(checkout)):
        raise ValueError("Unsupported checkout path")
    name = "drogular-preview-acme"
    return {name + ".service": managed(f"""[Unit]
Description=Check the Drogular Pebble rehearsal certificates
ConditionPathExists={checkout}/.drogular-ingress-preview/current/tls/public

[Service]
Type=oneshot
WorkingDirectory={checkout}
ExecStart=/usr/bin/make --no-print-directory -s LAYOUT=local FORCE=0 tls-renew
TimeoutStartSec=15min
"""), name + ".timer": managed(f"""[Unit]
Description=Schedule the local Drogular ACME rehearsal

[Timer]
OnCalendar={SCHEDULE['tls']}
Persistent=true
RandomizedDelaySec=15min

[Install]
WantedBy=timers.target
""")}
