"""Reconcile one running multi-site service with a verified release."""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

import sites

from registry import DIGEST, SHA, TARGETS, VERSION, PLATFORMS, linux_platform, native_platform, require
from sites import ROOT, ROUTE_LABEL, deployment, load, render, route_id, unique

REPO = "VSteshenko/drogular-hosting"


def version(value):
    require(isinstance(value, str) and re.fullmatch(VERSION, value), "Expected a stable vX.Y.Z tag")
    return tuple(map(int, value[1:].split(".")))


def check_pin(pin, target):
    require(isinstance(pin, dict) and set(pin) == {"version", "hosting", "website", "image"},
            "Invalid release record")
    version(pin["version"])
    for key in ("hosting", "website"):
        require(re.fullmatch(SHA, pin[key]), "Invalid revision")
    prefix = f"ghcr.io/{REPO.lower()}/{target}@"
    require(re.fullmatch(re.escape(prefix) + DIGEST, pin["image"]), "Unexpected release image")


def check_state(record, target):
    require(isinstance(record, dict) and set(record) == {"target", "current", "previous"}
            and record["target"] == target, "Invalid deployment record")
    check_pin(record["current"], target)
    previous = record["previous"]
    if previous is not None:
        require(isinstance(previous, dict) and re.fullmatch(DIGEST, previous["image_id"]),
                "Invalid previous image ID")
        if set(previous) == {"image", "image_id"}:
            sites.validate("previous", {"host": "previous.localhost", "port": 80, "image": previous["image"]})
        else:
            check_pin({k: v for k, v in previous.items() if k != "image_id"}, target)


def validate(data, registry="ghcr.io"):
    version(data["version"])
    for key in ("hosting", "website"):
        require(re.fullmatch(SHA, data[key]), f"Invalid {key} revision")
    native = native_platform()
    common = {"version", "hosting", "website"}
    if "platforms" in data:
        pairs = data["platforms"]
        require(set(data) == common | {"platforms"} and isinstance(pairs, dict)
                and set(pairs) == set(PLATFORMS), "Expected both Linux platforms")
    else:
        require(set(data) == common | {"platform", "images"} and data["platform"] == native,
                f"Release does not support {native}")
        pairs = {native: data["images"]}
    seen = set()
    for pair in pairs.values():
        require(isinstance(pair, dict) and set(pair) == set(TARGETS), "Incomplete image pair")
        for target, image in pair.items():
            prefix = f"{registry}/{REPO.lower()}/{target}@"
            require(isinstance(image, str) and image.startswith(prefix)
                    and re.fullmatch(DIGEST, image[len(prefix):]), "Invalid digest or repository")
            require(image not in seen, "Platform pins must be distinct")
            seen.add(image)
    return {**{k: data[k] for k in common}, "platform": native, "images": pairs[native]}


def pull_pair(data):
    require(data["platform"] == native_platform(), "Wrong release platform")
    result = {}
    for target, pin in data["images"].items():
        subprocess.run(["docker", "pull", "--platform", data["platform"], pin],
                       check=True, stdout=sys.stderr, timeout=600)
        image = json.loads(command("docker", "image", "inspect", pin))[0]
        require(image["Os"] + "/" + image["Architecture"] == data["platform"], "Unexpected platform")
        require((image["Config"]["Labels"] or {}).get("org.opencontainers.image.revision") == data["website"],
                "Unexpected Website revision")
        result[target] = image
    return result


def command(*args):
    return subprocess.check_output(args, text=True, timeout=120).strip()


def api(path):
    return json.loads(command("gh", "api", "--hostname", "github.com", f"repos/{REPO}/{path}"))


def latest():
    tags = api("tags?per_page=100")
    stable = [t for t in tags if re.fullmatch(VERSION, t["name"])]
    if not stable:
        return None
    tag = max(stable, key=lambda t: version(t["name"]))
    sha = tag["commit"]["sha"]
    require(re.fullmatch(SHA, sha), "Invalid release commit")
    runs = api(f"actions/workflows/hosting.yml/runs?event=push&status=success&head_sha={sha}")
    for run in runs["workflow_runs"]:
        if run["head_sha"] != sha or run["event"] != "push" or run["conclusion"] != "success":
            continue
        artifacts = api(f"actions/runs/{run['id']}/artifacts")["artifacts"]
        names = [f"registry-linux-multi-{sha}", f"registry-linux-{native_platform().split('/')[1]}-{sha}"]
        name = next((n for n in names if any(a["name"] == n and not a["expired"] for a in artifacts)), None)
        if not name:
            continue
        with tempfile.TemporaryDirectory() as folder:
            command("gh", "run", "download", str(run["id"]), "--repo", f"github.com/{REPO}",
                    "--name", name, "--dir", folder)
            data = validate(json.loads((Path(folder) / "release.json").read_text(), object_pairs_hook=unique))
        require(data["hosting"] == sha and data["version"] == tag["name"], "Artifact/tag mismatch")
        return data
    return None


def inspect(container):
    return json.loads(command("docker", "container", "inspect", container))[0]


def check_version(current, candidate):
    if not current:
        return
    old, new = version(current["version"]), version(candidate["version"])
    require(new >= old, "Downgrade refused")
    require(new != old or current == candidate, "Release metadata changed for the same version")


def running(compose, name):
    return command(*compose, "ps", "--status", "running", "-q", name)


def check_https(compose, output, site):
    address = command(*compose, "port", "nginx", "8443")
    require(re.fullmatch(r"127\.0\.0\.1:[0-9]+", address), "Expected loopback HTTPS")
    host = site["host"]
    path = "/demo" if site["target"] == "mini-store" else "/"
    # Allow Nginx's five-second DNS cache to expire after container replacement.
    for attempt in range(8):
        result = subprocess.run([
            "curl", "--noproxy", "*", "--silent", "--show-error", "--max-time", "3",
            "--cacert", str(output / "tls/cert.pem"), "--connect-to", f"{host}:443:{address}",
            "-o", os.devnull, "-w", "%{http_code}", f"https://{host}{path}",
        ], capture_output=True, text=True, timeout=5)
        if result.returncode == 0 and result.stdout == "200":
            return
        if attempt < 7:
            time.sleep(1)
    raise ValueError(f"{host}{path}: HTTPS probe failed (HTTP {result.stdout}, curl {result.returncode})")


def verify(compose, name, reference, image_id, output, site):
    container = running(compose, name)
    require(container, f"{name}: no running container")
    info = inspect(container)
    require(info["Image"] == image_id and info["Config"]["Image"] == reference,
            f"{name}: unexpected running image")
    require(info["State"]["Health"]["Status"] == "healthy", f"{name}: unhealthy container")
    check_https(compose, output, site)
    if (output / "ingress.yaml").exists():
        import ingress_server
        record = ingress_server.active(output)
        if name in record["domains"]:
            require((output / "tls/public").exists(), "Complete public TLS issuance before updates")
            ingress_server.check_https(output, compose, record, {name: site}, only=name)
    after = inspect(container)
    require(after["State"]["Health"]["Status"] == "healthy" and
            after["State"]["StartedAt"] == info["State"]["StartedAt"],
            f"{name}: container changed during verification")


def replace(compose, name, reference):
    with tempfile.TemporaryDirectory() as folder:
        overlay = Path(folder) / "update.json"
        overlay.write_text(json.dumps({"services": {name: {"image": reference}}}))
        subprocess.run([*compose, "-f", str(overlay), "up", "-d", "--no-deps", "--pull", "never",
                        "--wait", "--wait-timeout", "60", name], check=True, timeout=120)


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


def require_local_image(reference, image_id):
    actual = command("docker", "image", "inspect", "-f", "{{.Id}}", reference)
    require(actual == image_id, f"Local image changed for {reference}, expected {image_id}")


def apply(name, catalog, output, compose, data, plan, watch=False):
    if (output / "ingress.yaml").exists():
        from ingress_server import guard
        from layout import server_layout
        guard(server_layout(), catalog)
    target = catalog[name]["target"]
    candidate = {k: data[k] for k in ("version", "hosting", "website")}
    candidate["image"] = pin = data["images"][target]
    state = deployment(output, name, target)
    current = state["current"] if state else None
    check_version(current, candidate)

    path = output / "deployments" / (name + ".json")
    failed = path.with_suffix(".failed.json")
    if watch and failed.exists() and json.loads(failed.read_text())["image"] == pin:
        print(f"{name}: skipping previously rejected digest {pin}", flush=True)
        return
    container = running(compose, name)
    if not container:
        print(f"{name}: stopped, skipping")
        return
    before = inspect(container)
    reference = before["Config"]["Image"]
    print(f"{name}: {reference} -> {pin} ({data['version']})", flush=True)
    if current == candidate and reference == pin:
        print("Already current")
        return
    proxy = running(compose, "nginx")
    require(proxy and inspect(proxy)["Config"]["Labels"].get(ROUTE_LABEL) == route_id(catalog),
            "Shared proxy is missing or out of date. Run make multi-up first.")
    if plan:
        return

    image = pull_pair(data)[target]
    require(running(compose, name) == container and running(compose, "nginx") == proxy,
            "Stack changed during download")
    old_id = before["Image"]
    site = catalog[name]
    require_local_image(reference, old_id)
    verify(compose, name, reference, old_id, output, site)
    previous = state.get("previous") if state else None
    if reference != pin:
        previous = dict(current or {}) if current and current["image"] == reference else {}
        previous.update(image=reference, image_id=old_id)

    # Keep the last accepted state until the new container passes both probes.
    original = json.loads(path.read_text()) if path.exists() else None
    try:
        if reference != pin:
            replace(compose, name, pin)
        verify(compose, name, pin, image["Id"], output, site)
        save(path, {"target": target, "current": candidate, "previous": previous})
        render(catalog, output)
    except (Exception, KeyboardInterrupt) as failure:
        print(f"{name}: candidate failed: {failure}", file=sys.stderr)
        try:
            if reference != pin:
                require_local_image(reference, old_id)
                replace(compose, name, reference)
                verify(compose, name, reference, old_id, output, site)
        except Exception as rollback:
            raise ValueError(f"{name}: ROLLBACK FAILED restoring {old_id}: {rollback}") from failure
        finally:
            if original is None:
                path.unlink(missing_ok=True)
            else:
                save(path, original)
            save(failed, candidate)
            render(catalog, output)
        if isinstance(failure, KeyboardInterrupt):
            raise
        raise ValueError(f"{name}: update rejected, previous image verified: {old_id}") from failure
    failed.unlink(missing_ok=True)
    print(f"{name}: verified {data['version']}")


def selection():
    catalog = load(Path(os.environ.get("SITES_DIR", ROOT / "sites")))
    name = os.environ.get("SITE", "")
    require(name in catalog and catalog[name].get("target") in TARGETS,
            "Set SITE to a configured Website or Mini Store service")
    return catalog, name


def reconcile(action, compose):
    catalog, name = selection()
    output = Path(os.environ["MULTI_DIR"])
    source = os.environ.get("RELEASE")
    registry = "ghcr.io"
    if os.environ.get("TEST_REGISTRY"):
        registry = os.environ["TEST_REGISTRY"]
        require(re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", registry) and source and
                re.fullmatch(r"drogular-update-test-[0-9]+", compose[compose.index("-p") + 1]),
                "Local registry only allowed in the disposable test project")
    if not source and not shutil.which("gh"):
        raise ValueError("Install GitHub CLI for discovery or pass RELEASE=/path/to/release.json")
    data = (validate(json.loads(Path(source).read_text(), object_pairs_hook=unique), registry)
            if source else latest())
    if not data:
        print("No stable release with an available verified artifact")
        return
    engine = command("docker", "info", "--format", "{{.OSType}}/{{.Architecture}}")
    require(engine.startswith("linux/") and linux_platform(engine.split("/")[1]) == data["platform"],
            "Docker engine does not match the selected platform")
    if not (output / "compose.json").exists():
        print(f"{name}: no local deployment, skipping")
        return
    if action == "site-update-plan":
        apply(name, catalog, output, compose, data, True)
        return
    directory = output / "deployments"
    directory.mkdir(exist_ok=True)
    with (directory / "update.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        apply(name, catalog, output, compose, data, False, watch=action == "site-watch")


def main(action, compose):
    watch = action == "site-watch"
    require(action in ("site-update", "site-update-plan", "site-watch"), "Unknown update command")
    if watch:
        selection()
        require(os.environ.get("RELEASE") or shutil.which("gh"),
                "Install GitHub CLI for discovery or pass RELEASE=/path/to/release.json")
    interval = int(os.environ.get("INTERVAL", "900")) if watch else 900
    require(not watch or interval >= 60, "Minimum polling interval is 60 seconds")
    while True:
        try:
            reconcile(action, compose)
        except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError) as exc:
            print(f"Update failed: {exc}", file=sys.stderr)
            if not watch:
                return 1
        if not watch:
            return 0
        time.sleep(interval)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1], sys.argv[2:]))
    except (ValueError, OSError, KeyboardInterrupt) as exc:
        sys.exit(str(exc) or "Watcher stopped")
