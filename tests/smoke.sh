#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
unset WEBSITE_IMAGE HTTP_PORT NGINX_IMAGE COMPOSE_PROJECT_NAME COMPOSE_FILE
. ./tests/integration.sh
project="drogular-smoke-$$"
image=$(sh scripts/build-website.sh print)
expected=$(docker image inspect --format '{{.Id}}' "$image")
test "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")" = "${image##*:git-}"

compose() {
    if [ "$environment" = production ]; then
        set -- -f compose.yaml -f compose.production.yaml "$@"
    fi
    docker compose --env-file "$profile" -p "$project-$environment" "$@"
}

cleanup() {
    compose down
}

check_runtime() {
    container=$(compose ps -q "$1")
    security=$(docker inspect --format '{{.Config.User}} {{.HostConfig.ReadonlyRootfs}} {{json .HostConfig.CapDrop}} {{json .HostConfig.SecurityOpt}}' "$container")
    if [ "$security" != "$2 "'true ["ALL"] ["no-new-privileges:true"]' ]; then
        echo "$environment $1: unexpected runtime settings: $security" >&2
        exit 1
    fi
    if [ "$environment" = production ]; then
        limits=$(docker inspect --format '{{with .HostConfig}}{{.RestartPolicy.Name}} {{.NanoCpus}} {{.Memory}} {{.PidsLimit}}{{end}}' "$container")
        if [ "$limits" != "unless-stopped 500000000 $3 $4" ]; then
            echo "$environment $1: unexpected limits: $limits" >&2
            exit 1
        fi
    fi
}

check() {
    environment=$1
    profile=$2
    unset HTTP_PORT
    test "$(compose config --images | grep '^nginx@')" = "$(sed -n 's/^NGINX_IMAGE=//p' .env.production.example)"
    compose config --images | grep -Fxq "$image"
    compose config -q
    export HTTP_PORT=0
    trap cleanup EXIT
    compose up -d --wait --wait-timeout 45
    test "$(docker inspect --format '{{.Image}}' "$(compose ps -q website)")" = "$expected"
    compose exec -T nginx nginx -t
    address=$(compose port nginx 8080)
    case "$address" in
        127.0.0.1:*) ;;
        *) exit 1 ;;
    esac
    test -z "$(docker port "$(compose ps -q website)")"
    check_runtime nginx nginx 134217728 64
    check_runtime website 10001:10001 805306368 96
    url="http://$address"
    test "$(curl -sS -w '%{http_code}' "$url/healthz")" = "$(printf 'ok\n200')"
    home=$(curl -fsS "$url/")
    echo "$home" | grep -q '<title>Drogular'
    # Check the runtime user's access and reject PNG or HTML fallbacks.
    compose exec -T website test -r public/favicon.ico
    icon=$(mktemp)
    trap 'rm -f "$icon"; cleanup' EXIT
    test "$(curl -fsS -o "$icon" -w '%{http_code} %{content_type}' "$url/assets/favicon.ico")" = "200 image/x-icon"
    test "$(od -An -tx1 -N4 "$icon" | tr -d '[:space:]')" = 00000100
    compose exec -T website cat public/favicon.ico | cmp - "$icon"
    rm -f "$icon"
    trap cleanup EXIT
    for path in health/ready health/live __drogular; do
        test "$(curl -sS -o /dev/null -w '%{http_code}' "$url/$path")" = 404
    done
    headers=$(curl -sS -D - -o /dev/null "$url/")
    echo "$headers" | grep -iq '^X-Content-Type-Options: nosniff'
    echo "$headers" | grep -iq '^Referrer-Policy: strict-origin-when-cross-origin'
    if [ "$suite" = integration ]; then
        integration
    fi
    cleanup
    trap - EXIT
    echo "$environment passed"
}

suite=${1:-smoke}
check local .env.example
check staging .env.staging.example
check production .env.production.example
