"""Rehearse recovery with disposable roots and only synthetic application data."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bootstrap
import offsite
from layout import ServerLayout
from sites import ROOT


def drill(phase, mount, work, candidate):
    layout = ServerLayout(work / "server")
    layout.initialize()
    os.environ.update(SERVER_ROOT=str(layout.base), LAYOUT="server", SITES_DIR=str(layout.sites),
                      MULTI_DIR=str(layout.state), BOOTSTRAP_TEST="1", VERSION="v0.5.0")
    options = ["multi_project=" + bootstrap.project(layout, True),
               "multi_extra=-f tests/compose.https.yaml"] if candidate else []
    fixture = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT) if candidate else b"recovery fixture"
    password = work / "password"
    password.write_text("public-fixture-only-never-use-in-production")
    password.chmod(0o600)
    config = layout.config / "offsite.json"
    config.write_text(json.dumps(dict(mount=str(mount), password_file=str(password),
                                      name="dr-fixture", data=True)))
    config.chmod(0o600)

    def make(action, *args, data=None):
        return subprocess.check_output(["make", "-s", "--no-print-directory", action, *options, *args],
                                       cwd=ROOT, input=data)

    domains = {"website": "www.example.org", "mini-store": "shop.example.org"}
    routes = layout.config / "ingress.json"
    if phase == "capture":
        routes.write_text(json.dumps({"domains": domains}))
        (layout.acme / "account.key").write_text("private-acme-fixture")
        path = layout.sites / "website.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), secret_files=["TEST_TOKEN_FILE"])))
        make("secret-set", "SITE=website", "KEY=TEST_TOKEN_FILE", data=b"old-test-token")
        export = layout.state / "volumes/export"
        export.mkdir()
        (export / "example.txt").write_bytes(fixture)
        offsite.main("offsite-init", [])
    else:
        snapshot, = offsite.main("offsite-list", [])
        os.environ["SNAPSHOT"] = snapshot["snapshot"]
        offsite.main("offsite-check", [])
        report = offsite.main("dr-fetch", [])
        backup = "BACKUP=" + report["backup"]
        assert "old-test-token" not in Path(report["backup"]).read_text()
        plan = json.loads(make("restore-plan", backup))
        assert "private-acme-fixture" not in Path(report["backup"]).read_text()
        assert not routes.exists()
        assert plan["ingress"] == {"domains": domains, "activate": False, "dns_check_required": True}
        expected = {"sites/website.json": "replace", "config/ingress.json": "add"}
        if not candidate:
            expected.update({"deployments/website.json": "add", "deployments/mini-store.json": "add"})
        assert plan["changes"] == expected
        make("restore", backup, "CONFIRM=" + plan["confirm"])
        assert json.loads(routes.read_text()) == {"domains": domains}
        assert not any(layout.acme.iterdir())
        assert not json.loads(make("restore-plan", backup))["changes"]
        offsite.main("dr-data", [])
        assert (layout.state / "volumes/export/example.txt").read_bytes() == fixture
        assert not any((layout.config / "secrets").iterdir())
        make("secret-set", "SITE=website", "KEY=TEST_TOKEN_FILE", data=b"new-test-token")
        make("secrets-check")
        assert not (layout.state / "tls/key.pem").exists()

    compose = bootstrap.compose(layout, ROOT if candidate else layout.code / "current", True)
    try:
        if candidate:
            # The release has no GHCR pins yet. Check the native bundle directly.
            def running():
                make("multi-up")
                make("monitor")
                bindings = subprocess.check_output([*compose, "port", "nginx", "8443"], text=True)
                assert bindings.startswith("127.0.0.1:")
                assert not (layout.state / "tls/public").exists()
                ids = subprocess.check_output([*compose, "ps", "-q"]).splitlines()
                assert len(ids) == 3
                return sorted(ids), (layout.state / "tls/cert.pem").read_bytes()

            first = running()
            assert first == running()
            services = {"website", "mini-store"}
            for line in (ROOT / "dist/images/images.txt").read_text().splitlines():
                tag, image, platform = line.split()
                service = tag.split(":")[0].removeprefix("drogular-")
                services.remove(service)
                container = subprocess.check_output([*compose, "ps", "-q", service], text=True).strip()
                actual = subprocess.check_output(["docker", "inspect", "-f", "{{.Image}}", container], text=True)
                assert actual.strip() == image, (service, platform)
            assert not services
        else:
            assert json.loads(make("server-up"))["healthy"]
        if phase == "capture":
            print(json.dumps(offsite.main("offsite-backup", [])))
        else:
            subprocess.run([*compose, "exec", "-T", "website", "sh", "-ec",
                            'test "$(cat "$TEST_TOKEN_FILE")" = new-test-token'], check=True)
            if not candidate:
                print(json.dumps(offsite.main("dr-verify", compose), indent=2))
    finally:
        if (candidate and (layout.state / "compose.json").exists()) or (layout.code / "current").is_symlink():
            subprocess.run([*compose, "down"], check=True)


if __name__ == "__main__":
    os.umask(0o077)
    for name in ("WEBSITE_IMAGE", "MINISTORE_IMAGE", "NGINX_IMAGE"):
        os.environ.pop(name, None)
    candidate = "--candidate" in sys.argv
    if candidate:
        sys.argv.remove("--candidate")
    if len(sys.argv) == 1:
        with tempfile.TemporaryDirectory() as disk, patch.object(Path, "is_mount", return_value=True):
            for phase in ("capture", "recover"):
                with tempfile.TemporaryDirectory() as work:
                    drill(phase, Path(disk), Path(work), candidate)
    else:
        assert sys.argv[1] in ("capture", "recover")
        with tempfile.TemporaryDirectory() as work:
            drill(sys.argv[1], Path("/dev/shm"), Path(work), candidate)
