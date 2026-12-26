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
MINISTORE_IMAGE=$(sed -n 's/^MINISTORE_IMAGE=//p' "$work/registry.env")
export MINISTORE_IMAGE
export WEBSITE_IMAGE="$project:previous"
printf 'FROM %s\nLABEL org.drogular.test.previous=true\n' "$base" | docker build -q -t "$WEBSITE_IMAGE" -
trap 'compose down; docker image rm "$WEBSITE_IMAGE" >/dev/null; cleanup' EXIT
compose up -d --wait --wait-timeout 60
test "$(docker inspect -f '{{.Config.Image}}' "$(compose ps -q mini-store)")" = "$MINISTORE_IMAGE"
site monitor > "$work/initial-monitor.json"
proxy=$(identity nginx)
other=$(identity mini-store)
preview=$(identity preview)
original=$(identity website)
old_id=$(docker inspect -f '{{.Image}}' "$(compose ps -q website)")
site site-update-plan SITE=website
test "$(identity website)" = "$original"
# An unrelated Mini Store revision must block a Website update before replacement.
mixed="$address/vsteshenko/drogular-hosting/mini-store:mixed"
echo "ghcr.io/vsteshenko/drogular-hosting/mini-store:mixed" >> "$work/tags"
printf 'FROM %s\nLABEL org.opencontainers.image.revision=wrong\n' "$MINISTORE_IMAGE" | docker build -q -t "$mixed" -
docker image push "$mixed" > "$work/mixed-push.log"
mixed_digest=$(sed -n 's/.*digest: \(sha256:[0-9a-f]*\).*/\1/p' "$work/mixed-push.log")
python3 - "$RELEASE" "$mixed_digest" > "$work/mixed.json" <<'PYTHON'
import json, sys
data = json.load(open(sys.argv[1]))
data["images"]["mini-store"] = data["images"]["mini-store"].split("@")[0] + "@" + sys.argv[2]
print(json.dumps(data))
PYTHON
if site site-update SITE=website RELEASE="$work/mixed.json" >"$work/mixed.log" 2>&1; then
    echo "Expected a mixed release to fail" >&2
    exit 1
fi
grep -Fq 'Unexpected Website revision' "$work/mixed.log"
test "$(identity website)" = "$original"
test "$(identity mini-store)" = "$other"
test ! -e "$MULTI_DIR/deployments/website.failed.json"
echo "Mixed release rejected before container replacement"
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
# Publish a candidate with valid metadata but no HTTP listener.
bad="$address/vsteshenko/drogular-hosting/website:unhealthy"
echo "ghcr.io/vsteshenko/drogular-hosting/website:unhealthy" >> "$work/tags"
printf 'FROM %s\nCMD ["sleep", "300"]\n' "$base" | docker build -q -t "$bad" -
docker image push "$bad" > "$work/push.log"
digest=$(sed -n 's/.*digest: \(sha256:[0-9a-f]*\).*/\1/p' "$work/push.log")
python3 - "$RELEASE" "$digest" <<'PY'
import json, re, sys
from pathlib import Path
path = Path(sys.argv[1])
release = json.loads(path.read_text())
assert re.fullmatch("sha256:[0-9a-f]{64}", sys.argv[2])
release["images"]["website"] = release["images"]["website"].split("@")[0] + "@" + sys.argv[2]
release["version"] = "v0.0.1"
path.write_text(json.dumps(release))
PY
accepted=$(docker inspect -f '{{.Image}}' "$(compose ps -q website)")
cp "$MULTI_DIR/deployments/website.json" "$work/accepted"
if site site-update SITE=website >"$work/failure.log" 2>&1; then
    echo "Expected the unhealthy update to fail" >&2
    exit 1
fi
cat "$work/failure.log"
grep -Fq "previous image verified: $accepted" "$work/failure.log"
cmp "$work/accepted" "$MULTI_DIR/deployments/website.json"
grep -Fq "$digest" "$MULTI_DIR/deployments/website.failed.json"
test "$(docker inspect -f '{{.Config.Image}}' "$(compose ps -q website)")" = "$pin"
test "$(docker inspect -f '{{.Image}}' "$(compose ps -q website)")" = "$accepted"
test "$(identity nginx)" = "$proxy"
test "$(identity mini-store)" = "$other"
test "$(identity preview)" = "$preview"
echo "Unhealthy candidate rejected, previous image and deployment state restored"
site site-down SITE=mini-store
site site-update SITE=mini-store | grep 'stopped, skipping'
test -z "$(compose ps --status running -q mini-store)"
test "$(identity preview)" = "$preview"
test "$(identity nginx)" = "$proxy"
echo "Per-site update, pin persistence and stopped-site checks passed"
