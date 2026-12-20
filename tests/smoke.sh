#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
unset HTTP_PORT NGINX_IMAGE COMPOSE_PROJECT_NAME
project="drogular-smoke-$$"

compose() {
    docker compose --env-file "$profile" -p "$project-$environment" "$@"
}

cleanup() {
    compose down
}

check() {
    environment=$1
    profile=$2
    port=$3
    compose config -q
    trap cleanup EXIT
    compose up -d --wait --wait-timeout 45
    compose exec -T nginx nginx -t
    test "$(compose port nginx 8080)" = "127.0.0.1:$port"
    url="http://127.0.0.1:$port"
    test "$(curl -sS -w '%{http_code}' "$url/healthz")" = "$(printf 'ok\n200')"
    test "$(curl -sS -o /dev/null -w '%{http_code}' "$url/")" = 404
    cleanup
    trap - EXIT
    echo "$environment passed"
}

check local .env.example 8090
check staging .env.staging.example 8091
