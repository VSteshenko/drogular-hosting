"""One systemd timer tick for certificate renewal or opt-in image updates."""
import fcntl
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time

import deploy
from layout import server_layout
from registry import TARGETS, require
from sites import ROOT, ROUTE_LABEL, load, route_id


def check_certificate(compose, output, host):
    address = deploy.command(*compose, "port", "nginx", "8443")
    ip, port = address.rsplit(":", 1)
    require(ip == "127.0.0.1", "Expected loopback HTTPS")
    cert = output / "tls/cert.pem"
    trusted = ssl.create_default_context(cafile=str(cert))
    expected = ssl.PEM_cert_to_DER_cert(cert.read_text())
    for attempt in range(10):
        try:
            with socket.create_connection((ip, int(port)), timeout=3) as sock:
                with trusted.wrap_socket(sock, server_hostname=host) as conn:
                    if conn.getpeercert(binary_form=True) == expected:
                        return
        except OSError:
            pass
        if attempt < 9:
            time.sleep(1)
    raise ValueError("Nginx did not serve the renewed certificate")


def reload_proxy(compose):
    for args in (("-t",), ("-s", "reload")):
        subprocess.run([*compose, "exec", "-T", "nginx", "nginx", *args], check=True, timeout=30)


def renew(compose, output, catalog):
    proxy = deploy.running(compose, "nginx")
    if not proxy:
        print("Proxy stopped, skipping TLS renewal")
        return
    label = deploy.inspect(proxy)["Config"]["Labels"].get(ROUTE_LABEL)
    require(label == route_id(catalog), "Proxy routes differ from the site catalog")
    tls = output / "tls"
    names = ("key.pem", "cert.pem")
    with tempfile.TemporaryDirectory(dir=output) as temp:
        work = Path(temp)
        candidate = work / "tls"
        candidate.mkdir()
        (work / "hosts").write_text("".join(s["host"] + "\n" for s in catalog.values()))
        for name in names:
            path = tls / name
            require(path.is_file() and not path.is_symlink(), f"Missing or unsafe TLS file: {name}")
            shutil.copy2(path, work / name)
            shutil.copy2(path, candidate / name)
        subprocess.run(["sh", str(ROOT / "scripts/local-tls.sh"), "multisite", "604800"],
                       env=dict(os.environ, MULTI_DIR=str(work)), check=True, timeout=30)
        if (candidate / "cert.pem").read_bytes() == (tls / "cert.pem").read_bytes():
            print("Local certificate is current")
            return
        require(deploy.running(compose, "nginx") == proxy, "Proxy changed during renewal")
        try:
            for name in names:
                (candidate / name).replace(tls / name)
            reload_proxy(compose)
            check_certificate(compose, output, next(iter(catalog.values()))["host"])
            for name, site in catalog.items():
                if site.get("target") and deploy.running(compose, name):
                    deploy.check_https(compose, output, site)
        except (Exception, KeyboardInterrupt):
            for name in names:
                (work / name).replace(tls / name)
            reload_proxy(compose)
            raise
        print("Renewed local certificate and verified HTTPS")


def updates(compose, catalog):
    names = os.getenv("UPDATE_SITES", "").split(",")
    require(len(set(names)) == len(names) and all(catalog.get(n, {}).get("target") in TARGETS for n in names),
            "Set UPDATE_SITES to a comma-separated list of bundled sites")
    for name in names:
        os.environ["SITE"] = name
        # A single watcher iteration retains the rejected-digest guard.
        deploy.reconcile("site-watch", compose)


def main(action, compose):
    layout = server_layout()
    require(layout, "Maintenance requires LAYOUT=server")
    if action == "server-update":
        return updates(compose, load(layout.sites))
    lockfile = layout.state / "deployments/update.lock"
    require(not lockfile.is_symlink(), "Unexpected deployment lock symlink")
    with lockfile.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        renew(compose, layout.state, load(layout.sites))
        if (layout.state / "ingress.yaml").exists() and (layout.state / "tls/public").exists():
            import ingress_server
            require(compose[-2:] == ["-f", str(layout.state / "ingress.yaml")], "Missing ingress overlay")
            if deploy.running(compose, "nginx"):
                ingress_server.manage(layout, compose[:-2], "tls-renew")


if __name__ == "__main__":
    try:
        main(sys.argv[1], sys.argv[2:])
    except (OSError, KeyError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
