#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
unset WEBSITE_IMAGE NGINX_IMAGE MINISTORE_IMAGE
project="drogular-multi-test-$$"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export MULTI_DIR="$work/generated" SITES_DIR="$work/sites"
mkdir "$SITES_DIR"
cp sites/website.json sites/mini-store.json "$SITES_DIR/"
python3 -B scripts/sites.py
sh scripts/local-tls.sh multisite
cp "$MULTI_DIR/tls/cert.pem" "$work/before.pem"
cat > "$SITES_DIR/preview.json" <<'JSON'
{"host":"preview.localhost","target":"website","port":8080}
JSON
python3 -B scripts/sites.py
compose() {
    docker compose -p "$project" --env-file .env.production.example \
        -f compose.multisite.yaml -f "$MULTI_DIR/compose.json" \
        -f tests/compose.https.yaml "$@"
}
sh scripts/local-tls.sh multisite
if cmp -s "$work/before.pem" "$MULTI_DIR/tls/cert.pem"; then
    echo "Certificate did not change after adding a site" >&2
    exit 1
fi
trap 'compose down; rm -rf "$work"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
site() {
    # Nested Make can inherit -w from CI and mix directory banners into JSON.
    make -s --no-print-directory MULTI_DIR="$MULTI_DIR" multi_project="$project" \
        multi_extra="-f tests/compose.https.yaml" "$@"
}
identity() {
    docker inspect --format '{{.Id}} {{.State.StartedAt}}' "$(compose ps -q "$1")"
}
site site-list >"$work/site-output"
grep -q '^preview' "$work/site-output"
for invalid in "" nginx unknown "website mini-store"; do
    if site site-down SITE="$invalid" >"$work/invalid" 2>&1; then
        echo "Unexpected acceptance of SITE=$invalid" >&2
        exit 1
    fi
    grep -q 'Expected SITE=' "$work/invalid"
done
site site-up SITE=website
test -z "$(compose ps -aq preview mini-store)"
proxy_id=$(identity nginx)
website_id=$(identity website)
site site-up SITE=mini-store
site site-up SITE=preview
test "$(identity nginx)" = "$proxy_id"
test "$(identity website)" = "$website_id"
site site-status SITE=mini-store >"$work/site-output"
grep -q 'healthy' "$work/site-output"
site site-logs SITE=website >"$work/logs"
# Regenerating files alone must not make a new route appear active.
cp "$SITES_DIR/preview.json" "$work/original.json"
sed 's/preview.localhost/changed.localhost/' "$work/original.json" > "$SITES_DIR/preview.json"
python3 -B scripts/sites.py
if site site-restart SITE=preview >"$work/drift" 2>&1; then
    echo "Expected a stale routing table to be rejected" >&2
    exit 1
fi
grep -q 'Site routes changed' "$work/drift"
mv "$work/original.json" "$SITES_DIR/preview.json"
python3 -B scripts/sites.py
echo "Independent startup, inspection and routing checks passed"
http=$(compose port nginx 8081)
https=$(compose port nginx 8443)
case "$http,$https" in
    127.0.0.1:*,127.0.0.1:*) ;;
    *) exit 1 ;;
esac
request() {
    curl --noproxy '*' -sS --max-time 8 --cacert "$MULTI_DIR/tls/cert.pem" \
        --connect-to ":443:$https" --connect-to ":80:$http" "$@"
}
expect() {
    code=$1
    shift
    actual=$(request -o /dev/null -w '%{http_code}' "$@")
    if [ "$actual" != "$code" ]; then
        echo "Expected HTTP $code, got $actual for $*" >&2
        exit 1
    fi
}
site_url() {
    python3 -c 'import json,sys; print("https://" + json.load(open(sys.argv[1]))["host"])' "$SITES_DIR/$1.json"
}
website=$(site_url website)
store=$(site_url mini-store)
while read -r host; do
    test "$(request -o /dev/null -w '%{http_code} %{redirect_url}' "http://$host/path?q=test")" = "308 https://$host/path?q=test"
    for path in healthz health/ready __drogular/diagnostics; do
        expect 404 "https://$host/$path"
    done
done < "$MULTI_DIR/hosts"
expect 404 http://unknown.localhost/
# Ignore certificate validation here so only a rejected handshake passes.
if request -k -o /dev/null https://unknown.localhost/ 2>/dev/null; then
    echo "Unexpected TLS response for an unknown site" >&2
    exit 1
fi
# Apply a different resource budget to a single running site.
cat > "$SITES_DIR/preview.json" <<'JSON'
{"host":"preview.localhost","target":"website","port":8080,
 "secret_files":["TEST_TOKEN_FILE"],"cpus":0.25,"memory_mb":384,"pids":48,"tmp_mb":8}
JSON
printf %s test-only-token | site secret-set SITE=preview KEY=TEST_TOKEN_FILE
site secrets-check
store_id=$(identity mini-store)
site site-restart SITE=preview
compose exec -T preview sh -ec 'test "$(cat "$TEST_TOKEN_FILE")" = test-only-token'
compose exec -T website sh -ec 'test ! -e /run/secrets/TEST_TOKEN_FILE'
if site site-logs SITE=preview >"$work/private-logs" 2>&1; then exit 1; fi
grep -q "logs suppressed" "$work/private-logs"
if grep -Fq test-only-token "$MULTI_DIR/compose.json" "$work/private-logs"; then exit 1; fi
# Regenerating config without the reference must not expose the old container's logs.
cp "$SITES_DIR/preview.json" "$work/private-preview.json"
sed 's/"secret_files":\["TEST_TOKEN_FILE"\],//' "$work/private-preview.json" >"$SITES_DIR/preview.json"
site multi-config
if site site-logs SITE=preview >"$work/stale-logs" 2>&1; then exit 1; fi
grep -q "logs suppressed" "$work/stale-logs"
mv "$work/private-preview.json" "$SITES_DIR/preview.json"
site multi-config
test "$(identity nginx)" = "$proxy_id"
test "$(identity website)" = "$website_id"
test "$(identity mini-store)" = "$store_id"
python3 tests/isolation.py "$project"
expect 200 https://preview.localhost/
home=$(request -f "$website/")
echo "$home" | grep -q '<title>Drogular'
demo=$(request -f "$store/demo")
echo "$demo" | grep -q 'Start my demo'
expect 404 "$website/demo"
expect 404 "$website/__drogular/assets/interactions.js"
expect 200 "$store/__drogular/assets/interactions.js"
expect 200 "$store/__drogular/assets/ui.css"
expect 403 -X POST -H "Origin: $website" "$store/demo/start"
expect 302 -X POST -H "Origin: $store" "$store/demo/start"
site monitor >"$work/health.json"
site monitor-dashboard COUNT=1 >"$work/dashboard"
grep -Fq "Drogular Hosting  /  local" "$work/dashboard"
grep -Fq "HTTPS OK" "$work/dashboard"
site monitor-watch COUNT=1 >"$work/first.json"
if grep -Fq test-only-token "$work/health.json" "$work/dashboard" "$work/first.json"; then exit 1; fi
echo "Host routing and demo origin checks passed"
# Terminate the test process from inside the container so Docker observes
# an application exit rather than a manual stop of the service.
preview=$(compose ps -q preview)
restarts=$(docker inspect -f '{{.RestartCount}}' "$preview")
compose exec -T preview sh -c 'kill -TERM 1'
for attempt in $(seq 1 30); do
    expect 200 "$website/"
    expect 200 "$store/demo"
    if [ "$(docker inspect -f '{{.RestartCount}}' "$preview")" -gt "$restarts" ] &&
       [ "$(docker inspect -f '{{.State.Health.Status}}' "$preview")" = healthy ]; then
        break
    fi
    sleep 1
done
test "$(docker inspect -f '{{.RestartCount}}' "$preview")" -gt "$restarts"
test "$(docker inspect -f '{{.State.Health.Status}}' "$preview")" = healthy
test "$(identity nginx)" = "$proxy_id"
test "$(identity website)" = "$website_id"
test "$(identity mini-store)" = "$store_id"
expect 200 https://preview.localhost/
echo "Preview restarted automatically while both other sites stayed available"
preview_id=$(identity preview)
site site-down SITE=mini-store
if site monitor >"$work/stopped.json"; then
    echo "Monitor missed a stopped site" >&2
    exit 1
fi
python3 - "$work/stopped.json" <<'PYTHON'
import json, sys
report = json.load(open(sys.argv[1]))
assert report["mini-store"]["status"] == "not-running"
assert report["website"]["https"] and report["preview"]["healthy"]
PYTHON
test -z "$(compose ps --status running -q mini-store)"
site monitor-watch COUNT=1 >"$work/second.json"
site monitor-history LIMIT=2 >"$work/history.json"
python3 - "$work/history.json" <<'PYTHON'
import json, sys
latest, first = json.load(open(sys.argv[1]))
assert first["healthy"] and not latest["healthy"]
assert first["services"]["website"]["resources"]["pids"] > 0
assert latest["services"]["mini-store"]["status"] == "not-running"
assert latest["services"]["website"]["https"]
PYTHON
site site-status SITE=mini-store >"$work/site-output"
grep -qi exited "$work/site-output"
site site-logs SITE=mini-store >"$work/store-logs"
site site-restart SITE=website
test "$(identity website)" != "$website_id"
test -z "$(compose ps --status running -q mini-store)"
test "$(identity preview)" = "$preview_id"
test "$(identity nginx)" = "$proxy_id"
expect 200 "$website/de"
echo "Website remained available while Mini Store was stopped"
site site-up SITE=mini-store
expect 200 "$store/demo"
store_id=$(identity mini-store)
site site-down SITE=website
test "$(identity mini-store)" = "$store_id"
test "$(identity preview)" = "$preview_id"
test "$(identity nginx)" = "$proxy_id"
expect 200 https://preview.localhost/
expect 200 "$store/demo"
echo "Mini Store remained available while Website was stopped"
