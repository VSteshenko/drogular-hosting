"""Read-only IPv4 ingress preflight. Never start a listener."""
import errno
from ipaddress import IPv4Address, IPv6Address
import json
import os
import re
import socket
import sys

import server
from ingress import current_plan


def resolve(host, kind):
    output, error = server.run("dig", "+time=3", "+tries=1", "+noall", "+comments",
                               "+answer", host + ".", kind)
    if error:
        raise ValueError(f"dig: {error}")
    status = re.search(r"status: (\w+),", output)
    if not status or status[1] != "NOERROR":
        raise ValueError(status[1] if status else "unknown DNS response")
    addresses = set()
    for line in output.splitlines():
        if not line or line.startswith(";"):
            continue
        fields = line.split()
        if len(fields) != 5 or fields[2] != "IN":
            raise ValueError("unexpected DNS answer")
        if fields[3] == kind:
            addresses.add(str((IPv4Address if kind == "A" else IPv6Address)(fields[4])))
        elif fields[3] != "CNAME":
            raise ValueError("unexpected record type")
    return sorted(addresses)


def valid_ip(value, public=False):
    try:
        ip = IPv4Address(value)
    except ValueError:
        return False
    return not (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_reserved
                or ip.is_link_local or (public and not ip.is_global))


def probe(address, port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((address, port))
    except PermissionError:
        # Docker can publish privileged ports for an unprivileged operator.
        if not port:
            return "unknown"
        if sys.platform == "darwin":
            rows, error = server.run("netstat", "-an", "-p", "tcp")
            if error or "Local Address" not in rows:
                return "unknown"
            for row in rows.splitlines():
                fields = row.split()
                if "LISTEN" in fields and fields[3] in (f"{address}.{port}", f"*.{port}"):
                    return "occupied"
            return "no listener"
        rows, error = server.run("ss", "-H", "-ltn", "sport", "=", str(port))
        if error:
            return "unknown"
        for row in rows.splitlines():
            if len(row.split()) < 4:
                return "unknown"
            if row.split()[3].rsplit(":", 1)[0] in (address, "*", "0.0.0.0", "[::]"):
                return "occupied"
        return "no listener"
    except OSError as exc:
        return "occupied" if exc.errno == errno.EADDRINUSE else "bind failed"
    return "available"


def report(plan, public, bind, managed=False):
    checks = {}

    def add(name, ok, value, action):
        checks[name] = dict(status="pass" if ok else "fail", value=value,
                            action="" if ok else action)

    hosts = [site["public_host"] for site in plan["sites"] if site["public_host"]]
    add("domains", bool(hosts), hosts, "Map at least one site in ingress.json.")
    expected = valid_ip(public, public=True)
    add("public_ipv4", expected, public, "Set PUBLIC_IPV4 to the public IPv4 address.")
    for host in hosts:
        for kind in ("A", "AAAA"):
            action = ("Check PUBLIC_IPV4 and point all A records at it." if kind == "A"
                      else "Check for unsupported IPv6 routes and review AAAA records.")
            try:
                value = resolve(host, kind)
                ok = expected and value == [public] if kind == "A" else not value
            except ValueError as error:
                ok, value = False, str(error)
                action = "Check dig availability, the resolver and DNS records."
            add(f"{host}/{kind}", ok, value, action)

    state = probe(bind, 0) if valid_ip(bind) else "invalid address"
    local = state == "available"
    add("bind_ipv4", local, {"address": bind, "state": state},
        "Set BIND_IPV4 to a non-loopback local IPv4 address.")
    rows, error = (server.run("docker", "ps", "--format", server.PUBLISH)
                   if server.local_engine() else (None, "no local Docker endpoint"))
    for port in server.PORTS:
        for key, address in (("loopback", "127.0.0.1"), ("tcp", bind)):
            if key == "tcp" and not local:
                state = "bind address unavailable"
            elif error:
                state = error
            else:
                try:
                    if managed and key == "tcp" and server.bindings(rows, port, address) == [
                            (server.PROJECT, "nginx", address, {80: "9081", 443: "9443"}[port])]:
                        state = "managed"
                    else:
                        state = server.docker_port_state(rows, port, address) or probe(address, port)
                except (ValueError, IndexError):
                    state = "unknown"
            add(f"{key}_{port}", state in ("available", "managed", "no listener"), state,
                "Check Docker mappings and TCP listeners on this address.")
    checks["external"] = dict(status="warn", value="unverified",
                              action="Verify TCP 80 and 443 from another network after activation.")
    return {"ready": all(c["status"] != "fail" for c in checks.values()), "checks": checks}


if __name__ == "__main__":
    try:
        public = os.getenv("PUBLIC_IPV4", "")
        from layout import server_layout
        layout = server_layout()
        managed = False
        if layout:
            import ingress_server
            enabled = ingress_server.active(layout.state)
            managed = bool(enabled)
            if (layout.config / "acme.json").exists():
                config = ingress_server.settings(layout)
                public = public or config.get("public_ipv4", "")
                bind = config.get("bind_ipv4", public)
            else:
                bind = public
        else:
            bind = public
        result = report(current_plan(), public, os.getenv("BIND_IPV4", bind), managed)
        print(json.dumps(result, indent=2))
        sys.exit(0 if result["ready"] else 1)
    except (OSError, KeyError, ValueError, RecursionError) as error:
        sys.exit(str(error))
