#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
unset WEBSITE_IMAGE NGINX_IMAGE MINISTORE_IMAGE
project="drogular-multi-test-$$"
compose() {
    docker compose -p "$project" --env-file .env.production.example \
        -f compose.yaml -f compose.production.yaml -f compose.multisite.yaml \
        -f tests/compose.https.yaml "$@"
}
sh scripts/local-tls.sh multisite
trap 'compose down' EXIT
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
    curl --noproxy '*' -sS --max-time 8 --cacert .local-tls/multisite/cert.pem \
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
website=https://website.localhost
store=https://store.localhost
for host in website.localhost store.localhost; do
    test "$(request -o /dev/null -w '%{http_code} %{redirect_url}' "http://$host/path?q=test")" = "308 https://$host/path?q=test"
    for path in healthz health/ready __drogular/diagnostics; do
        expect 404 "https://$host/$path"
    done
done
expect 404 http://unknown.localhost/
# Ignore certificate validation here so only a rejected handshake passes.
if request -k -o /dev/null https://unknown.localhost/ 2>/dev/null; then
    echo "Unexpected TLS response for an unknown site" >&2
    exit 1
fi
for service in website mini-store; do
    test -z "$(docker port "$(compose ps -q "$service")")"
done
network() {
    docker inspect --format '{{range .NetworkSettings.Networks}}{{.NetworkID}}{{end}}' "$(compose ps -q "$1")"
}
test "$(network website)" != "$(network mini-store)"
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
expect 200 "$store/demo"
echo "Mini Store remained available while Website was stopped"
