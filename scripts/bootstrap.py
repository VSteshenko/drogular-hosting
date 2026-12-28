"""Install a verified hosting release on a fresh multi-site server."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

import deploy
import operations
import ingress_monitor
import ingress_server
import server
import site_secrets
import website_lock
from layout import ServerLayout
from registry import DIGEST, TARGETS, require
from sites import ROOT, load, render, unique


def read_json(path):
    return json.loads(path.read_text(), object_pairs_hook=unique)


def bundle(tag, work, source=None):
    deploy.version(tag)
    name = f"drogular-hosting-{tag}"
    archive = name + ".tar.gz"
    if source is None:
        source = work
        for filename in ("release.json", archive, archive + ".sha256"):
            url = f"https://github.com/{deploy.REPO}/releases/download/{tag}/{filename}"
            subprocess.run(["curl", "-q", "-fsSL", "--proto", "=https", "--max-time", "90",
                            "--max-filesize", "33554432", "-o", str(work / filename), url],
                           check=True, timeout=100)
    metadata = read_json(source / "release.json")
    metadata = deploy.validate(metadata)
    require(metadata["version"] == tag, "Release version mismatch")
    path = source / archive
    require(path.stat().st_size <= 32 * 2**20, "Oversized archive")
    with path.open("rb") as stream:
        digest = hashlib.sha256(stream.read()).hexdigest()
        require((source / (archive + ".sha256")).read_text().split() == [digest, archive],
                "Source archive checksum mismatch")
        stream.seek(0)
        tree = work / "source"
        tree.mkdir()
        with tarfile.open(fileobj=stream, mode="r:gz") as tar:
            require(tar.pax_headers.get("comment") == metadata["hosting"], "Hosting revision mismatch")
            total = 0
            for index, member in enumerate(tar):
                parts = member.name.split("/")
                total += member.size
                require(index < 4096 and total <= 128 * 2**20, "Oversized release tree")
                require(parts[0] == name and all(p not in ("", ".", "..") for p in parts)
                        and (member.isdir() or member.isfile()), "Unsafe release archive entry")
                dest = tree.joinpath(*parts[1:])
                if member.isdir():
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with tar.extractfile(member) as src, dest.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
                    dest.chmod(0o700 if member.mode & 0o111 else 0o600)
    # Nginx runs without root privileges inside the read-only bind mounts.
    for path in (tree / "nginx").rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)
    require(website_lock.update(tree) == metadata["website"], "Website revision mismatch")
    require((tree / "website.lock").read_bytes() == (ROOT / "website.lock").read_bytes(),
            "Use bootstrap tooling with the same website.lock")
    require((tree / "compose.multisite.yaml").is_file(), "Missing multi-site Compose file")
    return tree, metadata, digest


def pins(layout, catalog, data):
    records = {}
    for name, site in catalog.items():
        target = site.get("target")
        require(target in TARGETS, f"{name}: bootstrap requires a bundled application target")
        current = {key: data[key] for key in ("version", "hosting", "website")}
        current["image"] = data["images"][target]
        path = layout.state / "deployments" / (name + ".json")
        failed = path.with_suffix(".failed.json")
        require(not path.is_symlink() and not failed.is_symlink(), "Unsafe deployment record")
        if failed.exists():
            require(read_json(failed)["image"] != current["image"], f"{name}: rejected digest")
        if path.exists():
            old = read_json(path)
            require(old["target"] == target and old["current"] == current,
                    f"{name}: existing deployment pin conflicts with release")
        else:
            records[path] = {"target": target, "current": current, "previous": None}
    return records


def pull(data):
    deploy.pull_pair(data)


def project(layout, sandbox):
    if not sandbox:
        return "drogular-hosting-server"
    require(layout.base.resolve() != Path("/"), "Sandbox requires a private SERVER_ROOT")
    key = hashlib.sha256(str(layout.base.resolve()).encode()).hexdigest()[:16]
    return "drogular-bootstrap-test-" + key


def compose(layout, tree, sandbox):
    args = ["docker", "compose", "-p", project(layout, sandbox),
            "--env-file", str(tree / ".env.production.example"), "--env-file", str(layout.env),
            "-f", str(tree / "compose.multisite.yaml"), "-f", str(layout.state / "compose.json")]
    if sandbox:
        args += ["-f", str(ROOT / "tests/compose.https.yaml")]
    if ingress_server.active(layout.state):
        args += ["-f", str(layout.state / "ingress.yaml")]
    return args


def run(*args):
    subprocess.run(args, check=True, stdout=sys.stderr, timeout=180)


def status(layout, tree, data, sandbox):
    catalog = load(layout.sites)
    cmd = compose(layout, tree, sandbox)
    services = operations.collect(cmd, layout.state, catalog)
    for name, service in services.items():
        if service["healthy"]:
            info = deploy.inspect(deploy.running(cmd, name))
            service["container"] = info["Id"]
            service["image"] = info["Config"]["Image"]
            if name in catalog and catalog[name].get("target"):
                pin = read_json(layout.state / "deployments" / (name + ".json"))
                service["healthy"] = service["image"] == pin["current"]["image"]
    ingress = ingress_server.summary(layout, catalog)
    if ingress["mode"] == "https":
        ingress["checks"] = ingress_monitor.collect("server", catalog, layout, cmd)
    healthy = not ingress["changed"] and not ingress.get("checks", {}).get("critical")
    return {"installed": True, "ingress": ingress, "version": data["version"], "hosting": data["hosting"], "project": project(layout, sandbox),
            "healthy": healthy and all(s["healthy"] for s in services.values()), "services": services}


def installed(layout, sandbox):
    link = layout.code / "current"
    if not link.is_symlink():
        require(not link.exists(), "Unexpected current path")
        return None
    tree = link.resolve(strict=True)
    deploy.version(tree.name)
    require(tree == (layout.code / "releases").resolve() / tree.name, "Unexpected current link")
    record = read_json(layout.state / "bootstrap.json")
    require(record["project"] == project(layout, sandbox), "Wrong bootstrap mode or SERVER_ROOT")
    require(deploy.validate(record["release"])["version"] == tree.name, "Installed version mismatch")
    return tree, record


def check_host(sandbox):
    checks = server.report()["checks"]
    ignored = {"os", "systemd", "port_80", "port_443"} if sandbox else set()
    return [k for k, v in checks.items() if v["status"] == "fail" and k not in ignored]


def containers(name):
    return deploy.command("docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=" + name)


def start(layout, tree, record, sandbox):
    data = record["release"]
    dest = layout.code / "releases" / data["version"]
    link = layout.code / "current"
    state = layout.state
    catalog = load(layout.sites)
    records = pins(layout, catalog, data)
    require(not containers(record["project"]), "Existing Compose project, refusing first install")
    require(not dest.exists() and not dest.is_symlink(), "Release directory already exists")
    cmd = compose(layout, dest, sandbox)
    paths = [state / p for p in ("compose.json", "hosts", "nginx/hosts.conf", "tls/key.pem",
                                 "tls/cert.pem", "bootstrap.json")]
    for filename in ("tls/cert.pem.new", "tls/key.pem.new"):
        temporary = state / filename
        require(not temporary.exists() and not temporary.is_symlink(), "Unexpected TLS staging file")
    require(not paths[-1].exists(), "Incomplete installation. Inspect bootstrap.json before retrying")
    for path in paths:
        require(not path.is_symlink(), f"Unexpected symlink: {path}")
    before = {p: (p.read_bytes(), p.stat().st_mode & 0o777) if p.exists() else None
              for p in [*paths, *records]}
    with tempfile.TemporaryDirectory(dir=dest.parent) as stage:
        staged = Path(stage) / "tree"
        shutil.copytree(tree, staged)
        staged.rename(dest)
    started = False
    try:
        for path, pin in records.items():
            path.write_text(json.dumps(pin, indent=2))
        render(catalog, state, layout.config / "secrets")
        run("sh", str(ROOT / "scripts/local-tls.sh"), "multisite")
        config = json.loads(deploy.command(*cmd, "config", "--format", "json"))["services"]
        for name, site in catalog.items():
            require(config[name]["image"] == data["images"][site["target"]], "Unexpected Compose image")
        require(re.fullmatch("nginx@" + DIGEST, config["nginx"]["image"]), "Expected pinned Nginx")
        started = True
        run(*cmd, "run", "--rm", "--no-deps", "-T", "--entrypoint", "nginx", "nginx", "-t")
        run(*cmd, "up", "-d", "--no-build", "--wait", "--wait-timeout", "60")
        result = status(layout, dest, data, sandbox)
        require(result["healthy"], "Post-install health or image verification failed")
        (state / "bootstrap.json").write_text(json.dumps(record, indent=2))
        link.symlink_to(Path("releases") / dest.name)
        return result
    except (Exception, KeyboardInterrupt):
        if started:
            try:
                run(*cmd, "down")
            except (OSError, subprocess.SubprocessError) as error:
                raise RuntimeError(f"Cleanup failed. Inspect {record['project']} and {dest} before retrying") from error
        for path, original in before.items():
            if original is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(original[0])
                path.chmod(original[1])
        for filename in ("tls/cert.pem.new", "tls/key.pem.new"):
            (state / filename).unlink(missing_ok=True)
        shutil.rmtree(dest)
        raise


def bootstrap(action):
    layout = ServerLayout(os.environ["SERVER_ROOT"])
    require(os.getenv("BOOTSTRAP_TEST", "0") in ("0", "1"), "Expected BOOTSTRAP_TEST=0 or 1")
    sandbox = os.getenv("BOOTSTRAP_TEST", "0") == "1"
    name = project(layout, sandbox)
    os.environ.update(MULTI_DIR=str(layout.state), SITES_DIR=str(layout.sites))
    layout.validate(initializing=True)
    active = installed(layout, sandbox)
    if action == "server-status":
        if not active:
            return {"healthy": False, "project": name, "installed": False}
        layout.validate()
        return status(layout, active[0], active[1]["release"], sandbox)

    tag = os.environ.get("VERSION", "")
    source = os.getenv("RELEASE_DIR")
    with tempfile.TemporaryDirectory() as work:
        tree, data, digest = bundle(tag, Path(work), Path(source) if source else None)
        record = {"release": data, "sha256": digest, "project": name}
        require(not active or active[1] == record, "Different release already installed. No changes applied")
        catalog = load(layout.sites if layout.sites.exists() else tree / "sites")
        pending = pins(layout, catalog, data)
        blockers = check_host(sandbox)
        try:
            routing = ingress_server.summary(layout, catalog)
            if routing["changed"] or (not active and routing["mode"] != "private"):
                blockers.append("unexpected or changed ingress")
        except (ValueError, KeyError, OSError):
            blockers.append("invalid ingress configuration")
            routing = {"mode": "invalid"}
        try:
            site_secrets.check(catalog, layout.config / "secrets")
        except (OSError, ValueError):
            blockers.append("missing or unsafe secret files")
        if active:
            layout.validate()
        if not active:
            dest = layout.code / "releases" / tag
            if dest.exists() or dest.is_symlink() or (layout.state / "bootstrap.json").exists():
                blockers.append("incomplete installation")
            if "docker" not in blockers and containers(name):
                blockers.append("existing project")
        elif pending:
            blockers.append("missing deployment pins")
        if action == "server-plan":
            return {**record, "ingress": routing, "action": "verify" if active else "install",
                    "ready": not blockers, "blockers": blockers,
                    "directory": str(layout.code / "releases" / tag), "sites": sorted(catalog)}
        require(not blockers, "Blocked: " + ", ".join(blockers))
        if active:
            return status(layout, active[0], data, sandbox)
        pull(data)
        layout.initialize(tree)
        lockfile = layout.state / "deployments/update.lock"
        require(not lockfile.is_symlink(), "Unexpected update lock symlink")
        with lockfile.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            require(not installed(layout, sandbox), "Another bootstrap completed")
            return start(layout, tree, record, sandbox)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        result = bootstrap(sys.argv[1])
        print(json.dumps(result, indent=2))
        sys.exit(0 if result.get("healthy", result.get("ready")) else 1)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError, AttributeError,
            tarfile.TarError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
