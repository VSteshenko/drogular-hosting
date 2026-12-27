#!/bin/sh
# Opt-in live release test using private state and ephemeral loopback ports.
set -eu
cd "$(dirname "$0")/.."
unset WEBSITE_IMAGE MINISTORE_IMAGE NGINX_IMAGE
version=${VERSION:-v0.6.0}
platform=$(python3 -B scripts/registry.py platform)
test "$platform" = "${EXPECTED_PLATFORM:-$platform}"
work=$(mktemp -d)
root="$work/server"
bootstrap_make() {
    make -s --no-print-directory SERVER_ROOT="$root" BOOTSTRAP_TEST=1 VERSION="$version" "$@"
}
cleanup() {
    if [ -L "$root/opt/drogular-hosting/current" ]; then
        project=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["project"])' "$work/plan")
        case "$project" in drogular-bootstrap-test-*) ;; *) exit 1 ;; esac
        export MULTI_DIR="$root/var/lib/drogular-hosting"
        docker compose -p "$project" -f "$root/opt/drogular-hosting/current/compose.multisite.yaml" \
            -f "$MULTI_DIR/compose.json" -f tests/compose.https.yaml down
    fi
    rm -rf "$work"
}
trap cleanup EXIT
trap 'exit 1' INT TERM HUP
bootstrap_make server-plan > "$work/plan"
test ! -e "$root"
bootstrap_make server-up > "$work/first"
state="$root/var/lib/drogular-hosting"
cp "$state/tls/cert.pem" "$work/cert"
cp -R "$state/deployments" "$work/pins"
bootstrap_make server-up > "$work/repeated"
bootstrap_make server-status > "$work/status"
cmp "$work/first" "$work/repeated"
cmp "$work/first" "$work/status"
cmp "$state/tls/cert.pem" "$work/cert"
diff -r "$state/deployments" "$work/pins"
python3 - "$work" "$version" "$platform" <<'PY'
import json
from pathlib import Path
import subprocess
import sys

work = Path(sys.argv[1])
version, platform = sys.argv[2:]
plan = json.loads((work / "plan").read_text())
status = json.loads((work / "status").read_text())
assert status["healthy"] and status["version"] == version
assert status["hosting"] == plan["release"]["hosting"]
for name in ("website", "mini-store"):
    site = status["services"][name]
    assert site["https"] and site["image"] == plan["release"]["images"][name]
    actual = subprocess.check_output(["docker", "image", "inspect", "-f",
                                      "{{.Os}}/{{.Architecture}}", site["image"]], text=True).strip()
    assert actual == platform, (name, actual, platform)
    print(name, actual, site["image"])
print(f"{version} installation, HTTPS, repeated startup and status passed")
PY
