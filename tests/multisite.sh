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
python3 scripts/sites.py
sh scripts/local-tls.sh multisite
cp "$MULTI_DIR/tls/cert.pem" "$work/before.pem"
cat > "$SITES_DIR/preview.json" <<'JSON'
{"host":"preview.localhost","target":"website","port":8080}
JSON
python3 scripts/sites.py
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
compose up -d --wait --wait-timeout 60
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
for service in website mini-store preview; do
    test -z "$(docker port "$(compose ps -q "$service")")"
done
network() {
    docker inspect --format '{{range .NetworkSettings.Networks}}{{.NetworkID}}{{end}}' "$(compose ps -q "$1")"
}
test "$(network website)" != "$(network mini-store)"
test "$(network preview)" != "$(network website)"
test "$(network preview)" != "$(network mini-store)"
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
echo "Host routing and demo origin checks passed"
compose stop mini-store
expect 200 "$website/de"
echo "Website remained available while Mini Store was stopped"
compose up -d --no-deps --wait --wait-timeout 45 mini-store
expect 200 "$store/demo"
compose stop website
expect 200 https://preview.localhost/
expect 200 "$store/demo"
echo "Mini Store remained available while Website was stopped"
