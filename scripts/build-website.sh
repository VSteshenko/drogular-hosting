#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
. ./website.lock
repo=${WEBSITE_DIR:-../drogular-website}
target=${2:-website}
case "$target" in
    website) probe=public/favicon.ico ;;
    mini-store) probe=/opt/drogular/mini-store/overlay/templates/demo_welcome.html ;;
    *) exit 2 ;;
esac
image="drogular-$target:git-$revision"
case "${1:-build}" in
    print) echo "$image"; exit ;;
    build|verify) ;;
    *) exit 2 ;;
esac
test "$(git -C "$repo" rev-parse --verify "$revision^{commit}")" = "$revision"
native=$(python3 -B scripts/registry.py platform)
epoch=$(git -C "$repo" show -s --format=%ct "$revision")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git -C "$repo" -c tar.umask=0022 archive "$revision" > "$work/source.tar"
mkdir "$work/src"
(umask 022; tar -xf "$work/source.tar" -C "$work/src")
file="$work/src/deploy/Dockerfile"
test "$(grep -c '^FROM ubuntu:24.04 AS ' "$file")" = 2
sed "s|^FROM ubuntu:24.04 AS |FROM $base AS |" "$file" > "$work/Dockerfile"

build() {
    docker buildx build "$@" --platform "$native" --target "$target" --provenance=false \
        --output type=docker,rewrite-timestamp=true --iidfile "$work/id" \
        --build-arg "SOURCE_DATE_EPOCH=$epoch" \
        --label "org.opencontainers.image.revision=$revision" \
        --label "org.opencontainers.image.base.digest=${base#*@}" \
        -f "$work/Dockerfile" "$work/src"
    test "$(docker image inspect -f '{{.Os}}/{{.Architecture}}' "$(cat "$work/id")")" = "$native"
    docker run --rm --network none "$(cat "$work/id")" test -r "$probe"
}
build
id=$(cat "$work/id")
if [ "${1:-build}" = verify ]; then
    # Invalidate the application compile step without rebuilding the toolchain.
    grep -q '^RUN cmake -S /src ' "$work/Dockerfile"
    sed '/^RUN cmake -S \/src /i\
ARG WEBSITE_REBUILD
' "$work/Dockerfile" > "$work/verify"
    mv "$work/verify" "$work/Dockerfile"
    build --build-arg "WEBSITE_REBUILD=${work##*/}"
    if [ "$id" != "$(cat "$work/id")" ]; then
        echo "Image IDs differ: $id and $(cat "$work/id")" >&2
        exit 1
    fi
fi
previous=$(docker image inspect --format '{{.Id}}' "$image" 2>/dev/null || true)
if [ -n "$previous" ] && [ "$previous" != "$id" ]; then
    echo "Refusing to overwrite $image ($previous) with $id" >&2
    exit 1
fi
docker image tag "$id" "$image"
echo "$image $id"
