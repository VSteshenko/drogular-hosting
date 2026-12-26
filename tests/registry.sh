#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export GITHUB_REPOSITORY=VSteshenko/drogular-hosting
work=$(mktemp -d)
container=
address=
cleanup() {
    if [ -n "$address" ]; then
        while read -r tag; do
            docker image rm "$address/${tag#ghcr.io/}" >/dev/null 2>&1 || true
        done < "$work/tags"
    fi
    if [ -n "$container" ]; then docker rm -fv "$container" >/dev/null; fi
    rm -rf "$work"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
python3 -B scripts/registry.py plan --version v0.0.0 > "$work/tags"
# The Docker daemon resolves registry addresses in its own network namespace.
port=$(python3 -c 'import secrets; print(49152 + secrets.randbelow(16384))')
endpoint="127.0.0.1:$port"
container=$(docker run -d --network host -e REGISTRY_HTTP_ADDR="$endpoint" \
    registry@sha256:a3d8aaa63ed8681a604f1dea0aa03f100d5895b6a58ace528858a7b332415373)
for attempt in 1 2 3 4 5; do
    if docker exec "$container" wget -qO- "http://$endpoint/v2/" >/dev/null; then
        address=$endpoint
        break
    fi
    sleep 1
done
test -n "$address" || { docker logs "$container"; exit 1; }
mode=test-local
if [ "${1:-}" = multi ]; then mode=test-multi; fi
python3 -B scripts/registry.py "$mode" --registry "$address" --version v0.0.0 --output "$work"
unset WEBSITE_IMAGE MINISTORE_IMAGE
export MULTI_DIR="$work/generated"
python3 -B scripts/sites.py
docker compose --env-file .env.production.example --env-file "$work/registry.env" \
    -f compose.multisite.yaml -f "$MULTI_DIR/compose.json" config --images > "$work/images"
while IFS='=' read -r key ref; do
    grep -Fxq "$ref" "$work/images"
done < "$work/registry.env"
echo "Local registry round trip and Compose digest checks passed"
if [ "${1:-}" = updates ]; then
    . ./tests/updates.sh
fi
