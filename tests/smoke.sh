#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
unset HTTP_PORT NGINX_IMAGE COMPOSE_PROJECT_NAME COMPOSE_FILE
project="drogular-smoke-$$"

compose() {
    if [ "$environment" = production ]; then
        set -- -f compose.yaml -f compose.production.yaml "$@"
    fi
    docker compose --env-file "$profile" -p "$project-$environment" "$@"
}

cleanup() {
    compose down
}

check() {
    environment=$1
    profile=$2
    port=$3
    test "$(compose config --images)" = "$(sed -n 's/^NGINX_IMAGE=//p' .env.production.example)"
    compose config -q
    trap cleanup EXIT
    compose up -d --wait --wait-timeout 45
    compose exec -T nginx nginx -t
    test "$(compose port nginx 8080)" = "127.0.0.1:$port"
    security=$(docker inspect --format '{{.Config.User}} {{.HostConfig.ReadonlyRootfs}} {{json .HostConfig.CapDrop}} {{json .HostConfig.SecurityOpt}}' "$(compose ps -q nginx)")
    test "$security" = 'nginx true ["ALL"] ["no-new-privileges:true"]'
    url="http://127.0.0.1:$port"
    test "$(curl -sS -w '%{http_code}' "$url/healthz")" = "$(printf 'ok\n200')"
    test "$(curl -sS -o /dev/null -w '%{http_code}' "$url/")" = 404
    headers=$(curl -sSI "$url/")
    echo "$headers" | grep -iq '^X-Content-Type-Options: nosniff'
    echo "$headers" | grep -iq '^Referrer-Policy: strict-origin-when-cross-origin'
    if [ "$environment" = production ]; then
        limits=$(docker inspect --format '{{with .HostConfig}}{{.RestartPolicy.Name}} {{.NanoCpus}} {{.Memory}} {{.PidsLimit}} {{.ReadonlyRootfs}}{{end}}' "$(compose ps -q nginx)")
        test "$limits" = "unless-stopped 500000000 134217728 64 true"
    fi
    cleanup
    trap - EXIT
    echo "$environment passed"
}

check local .env.example 8090
check staging .env.staging.example 8091
check production .env.production.example 8092
