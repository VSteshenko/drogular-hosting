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


def drill(phase, mount, work):
    layout = ServerLayout(work / "server")
    layout.initialize()
    os.environ.update(SERVER_ROOT=str(layout.base), LAYOUT="server", SITES_DIR=str(layout.sites),
                      MULTI_DIR=str(layout.state), BOOTSTRAP_TEST="1", VERSION="v0.5.0")
    password = work / "password"
    password.write_text("public-fixture-only-never-use-in-production")
    password.chmod(0o600)
    config = layout.config / "offsite.json"
    config.write_text(json.dumps(dict(mount=str(mount), password_file=str(password),
                                      name="dr-fixture", data=True)))
    config.chmod(0o600)

    def make(action, *args, data=None):
        return subprocess.check_output(["make", "-s", "--no-print-directory", action, *args],
                                       cwd=ROOT, input=data)

    if phase == "capture":
        path = layout.sites / "website.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), secret_files=["TEST_TOKEN_FILE"])))
        make("secret-set", "SITE=website", "KEY=TEST_TOKEN_FILE", data=b"old-test-token")
        export = layout.state / "volumes/export"
        export.mkdir()
        (export / "example.txt").write_text("recovery fixture")
        offsite.main("offsite-init", [])
    else:
        snapshot, = offsite.main("offsite-list", [])
        os.environ["SNAPSHOT"] = snapshot["snapshot"]
        offsite.main("offsite-check", [])
        report = offsite.main("dr-fetch", [])
        backup = "BACKUP=" + report["backup"]
        assert "old-test-token" not in Path(report["backup"]).read_text()
        plan = json.loads(make("restore-plan", backup))
        assert plan["changes"] == {"sites/website.json": "replace", "deployments/website.json": "add",
                                    "deployments/mini-store.json": "add"}
        make("restore", backup, "CONFIRM=" + plan["confirm"])
        offsite.main("dr-data", [])
        assert (layout.state / "volumes/export/example.txt").read_text() == "recovery fixture"
        assert not any((layout.config / "secrets").iterdir())
        make("secret-set", "SITE=website", "KEY=TEST_TOKEN_FILE", data=b"new-test-token")
        make("secrets-check")
        assert not (layout.state / "tls/key.pem").exists()

    compose = bootstrap.compose(layout, layout.code / "current", True)
    try:
        result = json.loads(make("server-up"))
        assert result["healthy"]
        if phase == "capture":
            print(json.dumps(offsite.main("offsite-backup", [])))
        else:
            subprocess.run([*compose, "exec", "-T", "website", "sh", "-ec",
                            'test "$(cat "$TEST_TOKEN_FILE")" = new-test-token'], check=True)
            print(json.dumps(offsite.main("dr-verify", compose), indent=2))
    finally:
        if (layout.code / "current").is_symlink():
            subprocess.run([*compose, "down"], check=True)


if __name__ == "__main__":
    os.umask(0o077)
    for name in ("WEBSITE_IMAGE", "MINISTORE_IMAGE", "NGINX_IMAGE"):
        os.environ.pop(name, None)
    if len(sys.argv) == 1:
        with tempfile.TemporaryDirectory() as disk, patch.object(Path, "is_mount", return_value=True):
            for phase in ("capture", "recover"):
                with tempfile.TemporaryDirectory() as work:
                    drill(phase, Path(disk), Path(work))
    else:
        assert sys.argv[1] in ("capture", "recover")
        with tempfile.TemporaryDirectory() as work:
            drill(sys.argv[1], Path("/dev/shm"), Path(work))
