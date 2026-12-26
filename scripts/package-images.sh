#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
revision=$(python3 scripts/website_lock.py)
native=$(python3 -B scripts/registry.py platform)
out=${IMAGE_OUTPUT:-dist/images}
mkdir -p "$out"
work=$(mktemp -d "$out/.package.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
images=()
for target in website mini-store; do
    tag=$(sh scripts/build-website.sh print "$target")
    test "$(docker image inspect -f '{{.Os}}/{{.Architecture}}' "$tag")" = "$native"
    label=$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$tag")
    if [[ "$label" != "$revision" ]]; then
        echo "Unexpected revision on $tag" >&2
        exit 1
    fi
    docker image inspect -f '{{.Id}} {{.Os}}/{{.Architecture}}' "$tag" | \
        sed "s|^|$tag |" >> "$work/images.txt"
    images+=("$tag")
done
docker image save "${images[@]}" | gzip -n > "$work/images.tar.gz"
cp website.lock "$work/"
(cd "$work" && shasum -a 256 images.tar.gz images.txt website.lock > SHA256SUMS)
mv "$work"/{images.tar.gz,images.txt,website.lock,SHA256SUMS} "$out/"
