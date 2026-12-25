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
server_make monitor-watch COUNT=1 > "$work/sample"
server_make monitor-history > "$work/history"
python3 - "$work/sample" "$work/history" <<'PY'
import json
from pathlib import Path
import sys

sample, history = (json.loads(Path(path).read_text()) for path in sys.argv[1:])
assert sample["healthy"] and history == [sample]
PY
test -s "$state/monitoring/history.sqlite3"
cp "$state/tls/cert.pem" "$work/original.pem"
server_make multi-down
server_make server-init >/dev/null
server_make multi-up
cmp "$work/original.pem" "$state/tls/cert.pem"
server_make monitor
server_make monitor-history > "$work/restarted"
cmp "$work/history" "$work/restarted"
