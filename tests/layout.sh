#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
unset WEBSITE_IMAGE MINISTORE_IMAGE NGINX_IMAGE
work=$(mktemp -d)
project="drogular-layout-test-$$"
server_make() {
    make -s --no-print-directory LAYOUT=server SERVER_ROOT="$work" multi_project="$project" \
        multi_extra="-f tests/compose.https.yaml" "$@"
}
trap 'rm -rf "$work"' EXIT
trap 'exit 1' INT TERM HUP
server_make server-init >/dev/null
state="$work/var/lib/drogular-hosting"
server_make multi-config
trap 'server_make multi-down; rm -rf "$work"' EXIT
server_make multi-up
server_make monitor
server_make backup >/dev/null
# Use a small critical threshold on shared test hosts.
echo '{"disk_critical_free_percent":1}' > "$work/etc/drogular-hosting/monitoring.json"
server_make server-monitor > "$work/live"
server_make server-health > "$work/health"
server_make monitor-watch COUNT=1 > "$work/sample"
server_make monitor-history > "$work/history"
server_make server-monitor-history LIMIT=1 > "$work/host-history"
python3 - "$work/sample" "$work/history" "$work/live" "$work/health" "$work/host-history" <<'PY'
import json
from pathlib import Path
import sys

sample, history, live, health, hosts = (json.loads(Path(path).read_text()) for path in sys.argv[1:])
assert sample["healthy"] and history == [sample]
assert health["healthy"] and live["host"]["docker"]["images"]["count"] > 0
assert live["host"]["backups"]["last_verified"]
assert len(hosts) == 1 and hosts[0]["host"] == sample["host"]
PY
test -s "$state/monitoring/history.sqlite3"
cp "$state/tls/cert.pem" "$work/valid.pem"
server_make server-tls
cmp "$work/valid.pem" "$state/tls/cert.pem"
# Put a short-lived pair on disk. Nginx still has the old pair in memory.
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
    -days 1 -subj "/CN=store.localhost" -addext "subjectAltName=DNS:store.localhost,DNS:website.localhost" \
    -keyout "$state/tls/key.pem" -out "$state/tls/cert.pem"
server_make server-tls
openssl x509 -in "$state/tls/cert.pem" -checkend 604800 -noout
if cmp -s "$work/valid.pem" "$state/tls/cert.pem"; then
    echo "Expected a new certificate" >&2
    exit 1
fi
server_make monitor
cp "$state/tls/cert.pem" "$work/original.pem"
server_make multi-down
server_make server-init >/dev/null
server_make multi-up
cmp "$work/original.pem" "$state/tls/cert.pem"
server_make monitor
server_make monitor-history > "$work/restarted"
cmp "$work/history" "$work/restarted"
