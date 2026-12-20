#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
unset WEBSITE_IMAGE NGINX_IMAGE
project="drogular-https-test-$$"
compose() {
    docker compose -p "$project" --env-file .env.production.example \
        -f compose.yaml -f compose.production.yaml -f compose.https.yaml \
        -f tests/compose.https.yaml "$@"
}

sh scripts/local-tls.sh
trap 'compose down' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
compose up -d --wait --wait-timeout 60
http=$(compose port nginx 8081)
https=$(compose port nginx 8443)
case "$http,$https" in
    127.0.0.1:*,127.0.0.1:*) ;;
    *) echo "Unexpected port bindings: $http $https" >&2; exit 1 ;;
esac

# Keep the original URL, Host and TLS name while using isolated host ports.
request() {
    curl --noproxy '*' -sS --max-time 8 --cacert .local-tls/server/cert.pem \
        --connect-to ":8443:$https" --connect-to ":8093:$http" "$@"
}
for host in drogular localhost; do
    url="https://$host:8443"
    redirect=$(request -o /dev/null -w '%{http_code} %{redirect_url}' "http://$host:8093/de?q=test")
    test "$redirect" = "308 $url/de?q=test"
    home=$(request -f "$url/")
    echo "$home" | grep -q '<title>Drogular'
    german=$(request -fL "http://$host:8093/de")
    echo "$german" | grep -q 'lang="de"'
    for path in healthz health/ready __drogular; do
        test "$(request -o /dev/null -w '%{http_code}' "$url/$path")" = 404
    done
    echo "$host HTTPS checks passed"
done
test "$(request -o /dev/null -w '%{http_code}' http://127.0.0.1:8093/)" = 404
