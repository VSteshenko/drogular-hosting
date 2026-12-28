"""Read-only ingress probes and a bounded journal of local ACME attempts."""
from contextlib import closing
from datetime import datetime, timezone
import http.client
import json
import os
import socket
import sqlite3
import ssl
import subprocess
import time

import ingress
import ingress_check
import ingress_preview
import sites


def journal(stage, action, hosts, outcome):
    event = {"timestamp": datetime.now(timezone.utc).isoformat(), "action": action,
             "hosts": sorted(hosts), "outcome": outcome}
    path = stage.parent / "acme.sqlite3"
    if path.is_symlink():
        raise ValueError("Unexpected ACME journal symlink")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, session TEXT NOT NULL, payload TEXT NOT NULL)")
        db.execute("INSERT INTO events(session, payload) VALUES (?, ?)", (stage.name, json.dumps(event)))
        db.execute("DELETE FROM events WHERE id <= (SELECT max(id) - 1000 FROM events)")


def history(root, limit=1000, session=None):
    path = root / "acme.sqlite3"
    if path.is_symlink():
        raise ValueError("Unexpected ACME journal symlink")
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT payload FROM events WHERE (? IS NULL OR session = ?) "
                          "ORDER BY id DESC LIMIT ?", (session, session, limit))
        return [json.loads(row[0]) for row in rows]


def dns(host, expected):
    records, errors = {}, {}
    for kind in ("A", "AAAA"):
        try:
            records[kind] = ingress_check.resolve(host, kind)
        except ValueError as exc:
            records[kind] = None
            reason = str(exc)
            errors[kind] = reason if reason in ("NXDOMAIN", "SERVFAIL", "REFUSED",
                                                 "dig: missing", "dig: timeout") else "lookup failed"
    if None in records.values():
        state = "error"
    elif records["AAAA"] or not records["A"] or (expected and records["A"] != [expected]):
        state = "drift"
    else:
        state = "ok" if expected else "unverified"
    return dict(records, status=state, expected=expected, errors=errors)


def probe(host, path, address, port, trust):
    context = ssl.create_default_context(cafile=str(trust) if trust else None)
    with socket.create_connection((address, port), timeout=5) as raw:
        with context.wrap_socket(raw, server_hostname=host) as conn:
            cert = conn.getpeercert()
            expiry = ssl.cert_time_to_seconds(cert["notAfter"])
            remaining = expiry - time.time()
            result = {"expires": datetime.fromtimestamp(expiry, timezone.utc).isoformat(),
                      "days_left": int(remaining // 86400), "serial": cert["serialNumber"],
                      "tls": "critical" if remaining <= 7 * 86400 else
                             "warning" if remaining <= 30 * 86400 else "ok"}
            try:
                conn.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
                with http.client.HTTPResponse(conn) as response:
                    response.begin()
                    result["http"] = response.status
            except (OSError, http.client.HTTPException):
                result["http"] = None
            return result


def collect(mode, catalog, layout=None, compose=None):
    rows, critical, warnings = {}, [], []
    report = dict(mode=mode, sites=rows, critical=critical, warnings=warnings)
    try:
        if mode not in ("preview", "public", "dns", "server"):
            raise ValueError("Invalid mode")
        domains = ingress.mappings((layout.config if layout else sites.ROOT) / "ingress.json", catalog)
        if not domains:
            raise ValueError("No domains")
        address = os.getenv("PUBLIC_IPV4") or None
        if mode == "public" or (mode == "dns" and address):
            if not ingress_check.valid_ip(address, public=True):
                critical.append("ingress.public_ipv4")
                return report
        port, events = 443, []
        expected, trust = address, None
        check_dns = mode != "preview"
        if mode == "server":
            import ingress_server
            record = ingress_server.active(layout.state) if layout else None
            if not record:
                critical.append("ingress.inactive")
                return report
            if ingress_server.summary(layout, catalog)["changed"]:
                critical.append("ingress.routes_changed")
                return report
            check_dns = record["ca"] != "pebble"
            expected = record["public"]
            address, port = ingress_server.endpoint(compose, ingress_server.nginx.HTTPS, record)
            if record["ca"] != "production":
                trust = layout.state / "tls/public/root.pem"
            events = history(layout.acme, session=record["ca"])
        if mode == "preview":
            stage = ingress_preview.active(sites.ROOT / ".drogular-ingress-preview") if not layout else None
            if not stage:
                critical.append("ingress.preview_inactive")
                return report
            port = json.loads((stage / "published.json").read_text())["https"]
            address = "127.0.0.1"
            active = json.loads((stage / "probes.json").read_text())
            labels = json.loads((stage / "compose.json").read_text())["services"]["nginx"]["labels"]
            if (domains != {key: value["host"] for key, value in active.items()}
                    or sites.route_id(catalog) != labels[sites.ROUTE_LABEL]):
                critical.append("ingress.routes_changed")
            events = history(stage.parent, session=stage.name)
        for name, host in domains.items():
            row = rows[name] = {"host": host, "status": "ok"}
            issues, alerts = [], []
            if check_dns:
                row["dns"] = dns(host, expected)
                if row["dns"]["status"] == "unverified":
                    alerts.append("dns_unverified")
                elif row["dns"]["status"] != "ok":
                    issues.append("dns")
            else:
                row["dns"] = {"status": "skipped"}
            if mode == "preview":
                trust = (stage / "tls/public/root.pem" if (stage / "pebble").exists()
                         else stage / "tls" / name / "cert.pem")
            if events:
                event = next((e for e in events if host in e["hosts"]), None)
                if event:
                    row["last_acme"] = event
                    if event["outcome"] == "failed":
                        alerts.append("acme_failed")
            if mode != "dns":
                path = "/demo" if catalog[name].get("target") == "mini-store" else "/"
                try:
                    row.update(probe(host, path, address, port, trust))
                    if row["http"] != 200:
                        issues.append("https")
                    if row["tls"] != "ok":
                        (issues if row["tls"] == "critical" else alerts).append("expiry")
                except ssl.SSLCertVerificationError as error:
                    row["tls"] = "expired" if error.verify_code == 10 else "invalid"
                    issues.append("tls")
                except OSError:
                    row["tls"] = "unavailable"
                    issues.append("https")
            row["status"] = "critical" if issues else "warning" if alerts else "ok"
            critical.extend(f"ingress.{name}.{issue}" for issue in issues)
            warnings.extend(f"ingress.{name}.{issue}" for issue in alerts)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError):
        critical.append("ingress.configuration")
    return report
