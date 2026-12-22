# Sourced by registry.sh after both images have been published on loopback.
project="drogular-update-test-$$"
export TEST_REGISTRY="$address" RELEASE="$work/release.json"
compose() {
    docker compose -p "$project" --env-file .env.production.example \
        -f compose.multisite.yaml -f "$MULTI_DIR/compose.json" -f tests/compose.https.yaml "$@"
}
site() {
    make -s MULTI_DIR="$MULTI_DIR" multi_project="$project" multi_extra="-f tests/compose.https.yaml" "$@"
}
identity() {
    docker inspect --format '{{.Id}} {{.State.StartedAt}}' "$(compose ps -q "$1")"
}
export SITES_DIR="$work/sites"
mkdir "$SITES_DIR"
cp sites/website.json sites/mini-store.json "$SITES_DIR/"
echo '{"host":"preview.localhost","target":"website","port":8080}' > "$SITES_DIR/preview.json"
python3 -B scripts/sites.py
sh scripts/local-tls.sh multisite
# Start from a distinct local image without changing the catalog or release tag.
base=$(sh scripts/build-website.sh print website)
export WEBSITE_IMAGE="$project:previous"
printf 'FROM %s\nLABEL org.drogular.test.previous=true\n' "$base" | docker build -q -t "$WEBSITE_IMAGE" -
trap 'compose down; docker image rm "$WEBSITE_IMAGE" >/dev/null; cleanup' EXIT
compose up -d --wait --wait-timeout 60
proxy=$(identity nginx)
other=$(identity mini-store)
preview=$(identity preview)
original=$(identity website)
old_id=$(docker inspect -f '{{.Image}}' "$(compose ps -q website)")
site site-update-plan SITE=website
test "$(identity website)" = "$original"
site site-update SITE=website
updated=$(identity website)
test "$updated" != "$original"
test "$(docker inspect -f '{{.Image}}' "$(compose ps -q website)")" != "$old_id"
test "$(identity nginx)" = "$proxy"
test "$(identity mini-store)" = "$other"
test "$(identity preview)" = "$preview"
site site-update SITE=website | grep 'Already current'
test "$(identity website)" = "$updated"
site site-restart SITE=website
pin=$(sed -n 's/^WEBSITE_IMAGE=//p' "$work/registry.env")
test "$(docker inspect -f '{{.Config.Image}}' "$(compose ps -q website)")" = "$pin"
python3 - "$MULTI_DIR/deployments/website.json" "$pin" "$WEBSITE_IMAGE" "$old_id" <<'PY'
import json, sys
state = json.load(open(sys.argv[1]))
assert state["current"]["image"] == sys.argv[2]
assert state["previous"]["image"] == sys.argv[3]
assert state["previous"]["image_id"] == sys.argv[4]
PY
site site-down SITE=mini-store
site site-update SITE=mini-store | grep 'stopped, skipping'
test -z "$(compose ps --status running -q mini-store)"
test "$(identity preview)" = "$preview"
test "$(identity nginx)" = "$proxy"
echo "Per-site update, pin persistence and stopped-site checks passed"
