"""Read-only readiness checks for the Linux multi-site stack."""
import errno
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys

from registry import PLATFORMS, linux_platform

ROOT = Path(__file__).resolve().parents[1]
PORTS = {80: 8081, 443: 8443}
PROJECT = "drogular-hosting-server" if os.getenv("LAYOUT") == "server" else "drogular-hosting-multi"
COMPOSE = ("docker", "compose", "--env-file", ".env.production.example",
           "-p", PROJECT, "-f", "compose.multisite.yaml")
PUBLISH = ('{{.Label "com.docker.compose.project"}}|'
           '{{.Label "com.docker.compose.service"}}|{{.Ports}}')


def run(*args, include_help=False):
    """Return only classified errors. CLI diagnostics may contain credentials."""
    try:
        result = subprocess.run(args, cwd=ROOT, capture_output=True, timeout=12,
                                stdin=subprocess.DEVNULL, env=dict(os.environ, LC_ALL="C"))
    except FileNotFoundError:
        return None, "missing"
    except PermissionError:
        return None, "permission denied"
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except OSError:
        return None, "unavailable"
    if args == ("systemctl", "is-system-running") and result.stdout.strip() in (
            b"degraded", b"starting", b"stopping", b"offline", b"maintenance"):
        return result.stdout.decode().strip(), None
    if result.returncode:
        if b"permission denied" in result.stderr.lower():
            return None, "permission denied"
        return None, "failed"
    output = result.stdout + (result.stderr if include_help else b"")
    return output.decode(errors="replace").strip(), None


def memory_mib():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) // 1024
    return None


def capacity(add, name, measure, minimum, action):
    try:
        value = measure()
    except (OSError, ValueError, IndexError):
        value = None
    status = "warn" if value is None else "pass" if value >= minimum else "fail"
    add(name, status, {"available": value, "minimum": minimum}, action)


def compose_status():
    version, error = run("docker", "compose", "version", "--short")
    if error:
        return False, error if error != "failed" else "plugin unavailable"
    help_text, error = run("docker", "compose", "up", "--help")
    if error or "--wait " not in help_text:
        return False, error or "missing --wait"
    raw, error = run(*COMPOSE, "config", "--format", "json")
    if error:
        return False, error
    try:
        nginx = json.loads(raw)["services"]["nginx"]
        ports = {(p["host_ip"], int(p["published"]), int(p["target"])) for p in nginx["ports"]}
        if nginx.get("depends_on") or ports != {("127.0.0.1", k, v) for k, v in PORTS.items()}:
            return False, "invalid reset or override"
    except (ValueError, KeyError, TypeError):
        return False, "invalid configuration"
    return True, version if re.fullmatch(r"v?\d+[.\w+-]*", version) else "compatible"


def local_engine():
    if os.getenv("DOCKER_HOST") and not os.getenv("DOCKER_CONTEXT"):
        return os.environ["DOCKER_HOST"].startswith("unix://")
    endpoint, _ = run("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    return bool(endpoint and endpoint.startswith("unix://"))


def bindings(rows, port, address="127.0.0.1"):
    # Docker can publish via NAT even when there is no listening host socket.
    owners = []
    for row in rows.splitlines():
        project, service, ports = row.rsplit("|", 2)
        for mapping in ports.split(", "):
            match = re.fullmatch(r"([0-9.]+|\[::\]|::):(\d+)(?:-(\d+))?->(.+)/tcp", mapping)
            if match:
                ip, first, last, target = match.groups()
                if ip in (address, "0.0.0.0", "[::]", "::") and int(first) <= port <= int(last or first):
                    owners.append((project, service, ip, target))
    return owners


def docker_port_state(rows, port, address):
    owners = bindings(rows, port, address)
    if owners:
        if owners == [(PROJECT, "nginx", "127.0.0.1", str(PORTS[port]))]:
            return "managed"
        return "occupied"
    return None


def port_state(rows, port):
    state = docker_port_state(rows, port, "127.0.0.1")
    if state:
        return state
    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))
    except PermissionError:
        # Unprivileged users may not bind low ports even when Docker can.
        for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
            fields = line.split()
            if fields[3] != "0A":  # TCP_LISTEN
                continue
            address, number = fields[1].split(":")
            if int(number, 16) == port and address in ("00000000", "0100007F"):
                return "occupied"
        return "no IPv4 listener"
    except OSError as exc:
        return "occupied" if exc.errno == errno.EADDRINUSE else "unknown"
    return "available"


def report():
    checks = {}

    def add(name, status, value, action):
        checks[name] = dict(status=status, value=value, action="" if status == "pass" else action)

    def check(name, ok, value, action):
        add(name, "pass" if ok else "fail", value, action)

    system = platform.system()
    native = linux_platform(platform.machine())
    cpu = native.split("/")[1]
    check("os", system == "Linux", system, "Run on the target Linux host.")
    check("architecture", native in PLATFORMS, cpu, "Use an ARM64 or AMD64 host.")
    count = os.cpu_count()
    add("cpus", "pass" if count else "warn", count, "Check CPU availability.")
    make, error = run("make", "--version")
    supported = bool(make and "GNU Make" in make)
    check("make", supported, error or ("GNU Make" if supported else "unsupported"), "Install GNU Make.")
    check("python", sys.version_info >= (3, 9), platform.python_version(), "Install Python 3.9+.")
    capacity(add, "memory_mib", memory_mib, 2048, "Check available RAM and the site limits.")
    capacity(add, "disk_mib", lambda: shutil.disk_usage(ROOT).free // 2**20, 5120,
             "Check free space on the hosting filesystem.")
    state, error = run("systemctl", "is-system-running")
    status = {"running": "pass", "degraded": "warn"}.get(state, "fail")
    add("systemd", status, error or state,
        "Check systemctl is-system-running and failed units.")
    help_text, error = run("openssl", "req", "-help", include_help=True)
    supported = bool(help_text and "-addext" in help_text)
    check("openssl", supported, error or ("available" if supported else "missing -addext"),
          "Install OpenSSL with req -addext support.")
    engine, error = run("docker", "info", "--format", "{{.OSType}}/{{.Architecture}}")
    local = not error and local_engine()
    check("docker", local, error or ("local" if local else "non-local or unknown endpoint"),
          "Check Docker installation, daemon access and the local Unix socket context.")
    engine = engine if engine and re.fullmatch(r"\w+/[\w-]+", engine) else "unknown"
    engine_platform = linux_platform(engine.split("/")[1]) if engine.startswith("linux/") else None
    check("engine_platform", native in PLATFORMS and engine_platform == native, engine,
          "Select a Linux Docker engine matching the native ARM64 or AMD64 host.")
    compatible, compose = compose_status()
    check("compose", compatible, compose,
          "Check Compose installation, up --wait and multi-site !reset / !override support.")
    rows, error = run("docker", "ps", "--format", PUBLISH) if local else (None, "unknown")
    for port in PORTS:
        try:
            state = error or port_state(rows, port)
        except (OSError, ValueError, IndexError):
            state = "unknown"
        check(f"port_{port}", state in ("available", "managed", "no IPv4 listener"), state,
              f"Check Docker mappings and IPv4 loopback TCP port {port}.")
    return {"ready": all(c["status"] != "fail" for c in checks.values()), "checks": checks}


if __name__ == "__main__":
    result = report()
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["ready"] else 1)
