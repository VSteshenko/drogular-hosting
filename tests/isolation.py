"""Check the running, temporary multi-site project against its own catalog."""
import json
import os
from pathlib import Path
import subprocess
import sys


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=15).strip()


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def probe(container, ip, port, path, reachable):
    result = subprocess.run(
        ["docker", "exec", container, "curl", "--noproxy", "*", "-s", "--max-time", "2",
         "-o", "/dev/null", "-w", "%{http_code}", f"http://{ip}:{port}{path}"],
        text=True, stdout=subprocess.PIPE, timeout=10)
    if reachable:
        ok = result.returncode == 0 and result.stdout == "200"
    else:
        ok = result.returncode in (7, 28) and result.stdout == "000"
    require(ok, f"Unexpected connection from {container[:12]} to {ip}:{port}: "
                f"curl={result.returncode} HTTP={result.stdout}")


def main(project):
    require(project.startswith("drogular-multi-test-"), "Expected a temporary test project")
    ids = docker("ps", "-q", "--filter", f"label=com.docker.compose.project={project}").split()
    require(ids, "No test containers")
    containers = {item["Config"]["Labels"]["com.docker.compose.service"]: item
                  for item in json.loads(docker("inspect", *ids))}
    sites = {file.stem: json.loads(file.read_text())
             for file in Path(os.environ["SITES_DIR"]).glob("*.json")}
    require(set(containers) == set(sites) | {"nginx"}, "Unexpected set of services")
    for name, info in containers.items():
        log = info["HostConfig"]["LogConfig"]
        require(log["Type"] == "json-file" and log["Config"].get("max-size") == "10m"
                and log["Config"].get("max-file") == "3", f"{name}: unexpected log rotation")
    proxy = containers["nginx"]
    networks = proxy["NetworkSettings"]["Networks"]
    require(set(networks) == {f"{project}_site-{name}" for name in sites},
            "Proxy network membership differs from the catalog")
    addresses = {}
    for name, site in sites.items():
        app = containers[name]
        cfg = app["HostConfig"]
        expected = {
            "NanoCpus": round(site.get("cpus", 0.5) * 1_000_000_000),
            "Memory": site.get("memory_mb", 512) * 1024 * 1024,
            "PidsLimit": site.get("pids", 64),
            "ReadonlyRootfs": True,
            "Privileged": False,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
        }
        for key, value in expected.items():
            require(cfg[key] == value, f"{name}: {key} expected {value}, got {cfg[key]}")
        require(cfg["RestartPolicy"]["Name"] == "unless-stopped", f"{name}: wrong restart policy")
        require(app["Config"]["User"] == "10001:10001", f"{name}: wrong runtime user")
        require(not cfg["PortBindings"], f"{name}: unexpected published ports")
        options = set(cfg["Tmpfs"]["/tmp"].split(","))
        require({"noexec", "nosuid", f"size={site.get('tmp_mb', 32)}m"} <= options,
                f"{name}: unexpected /tmp options {options}")
        network = f"{project}_site-{name}"
        attached = app["NetworkSettings"]["Networks"]
        require(set(attached) == {network}, f"{name}: unexpected network membership")
        info = json.loads(docker("network", "inspect", network))[0]
        require(info["Internal"] == site.get("internal", False), f"{name}: wrong network mode")
        require(set(info["Containers"]) == {app["Id"], proxy["Id"]}, f"{name}: unexpected peers")
        ip = attached[network]["IPAddress"]
        addresses[name] = ip
        probe(app["Id"], ip, site["port"], site.get("health_path", "/health/ready"), True)
        probe(app["Id"], networks[network]["IPAddress"], 8080, "/healthz", False)
        print(f"{name}: runtime limits and network membership passed", flush=True)

    for name, app_ip in addresses.items():
        for other, site in sites.items():
            if name != other:
                probe(containers[name]["Id"], addresses[other], site["port"],
                      site.get("health_path", "/health/ready"), False)
    print("Direct connections between application networks blocked")


if __name__ == "__main__":
    main(sys.argv[1])
