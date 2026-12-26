"""Publish the tested native bundles and record the registry's manifest digests."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys

from website_lock import ROOT, SHA, update

TARGETS = {"website": "WEBSITE_IMAGE", "mini-store": "MINISTORE_IMAGE"}
VERSION = r"v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
DIGEST = r"sha256:[0-9a-f]{64}"


def require(condition, message):
    if not condition:
        raise ValueError(message)


PLATFORMS = ("linux/arm64", "linux/amd64")


def linux_platform(cpu):
    return "linux/" + {"aarch64": "arm64", "x86_64": "amd64"}.get(cpu, cpu)


def native_platform():
    target = linux_platform(platform.machine())
    require(target in PLATFORMS, f"Unsupported native platform: {target}")
    return target


def references(repository, version, commit):
    require(re.fullmatch(r"[a-z0-9-]+/[a-z0-9_.-]+", repository), "Invalid repository")
    require(re.fullmatch(VERSION, version), "Expected a release tag vMAJOR.MINOR.PATCH")
    require(re.fullmatch(SHA, commit), "Expected a full hosting commit SHA")
    return {name: [f"{repository}/{name}:{tag}" for tag in (f"sha-{commit}", version)]
            for name in TARGETS}


def check_bundle(folder, revision, target=None):
    target = target or native_platform()
    require(target in PLATFORMS, "Unsupported bundle platform")
    files = {"images.tar.gz", "images.txt", "website.lock"}
    for line in (folder / "SHA256SUMS").read_text().splitlines():
        checksum, name = line.split()
        require(name in files, f"Unexpected checksum entry: {name}")
        files.remove(name)
        digest = hashlib.sha256()
        with (folder / name).open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        require(digest.hexdigest() == checksum, f"Checksum mismatch: {name}")
    require(not files, "Incomplete checksum list")
    require((folder / "website.lock").read_bytes() == (ROOT / "website.lock").read_bytes(),
            "Bundle does not match the hosting checkout")
    images = {}
    for line in (folder / "images.txt").read_text().splitlines():
        tag, image_id, platform = line.split()
        require(platform == target and re.fullmatch(DIGEST, image_id), "Invalid image metadata")
        require(tag not in images, f"Duplicate tag: {tag}")
        images[tag] = image_id
    expected = {f"drogular-{name}:git-{revision}" for name in TARGETS}
    require(set(images) == expected, "Unexpected application tags")
    return images


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def push(tag):
    result = docker("image", "push", tag)
    matches = re.findall(rf"\bdigest: ({DIGEST})\b", result)
    require(len(set(matches)) == 1, f"Missing or ambiguous manifest digest for {tag}")
    return matches[0]


def load_bundle(folder, revision, target):
    images = check_bundle(folder, revision, target)
    docker("image", "load", "-i", str(folder / "images.tar.gz"))
    for source, expected in images.items():
        info = json.loads(docker("image", "inspect", source))[0]
        require(info["Id"] == expected, f"Unexpected image ID for {source}")
        require(info["Os"] + "/" + info["Architecture"] == target, "Wrong image platform")
        labels = info["Config"]["Labels"] or {}
        require(labels.get("org.opencontainers.image.revision") == revision, "Wrong Website revision")

    return images


def stage(images, registry, refs, revision, target, suffix=""):
    pins = {}
    for name, tags in refs.items():
        source = f"drogular-{name}:git-{revision}"
        remote = f"{registry}/{tags[0]}{suffix}"
        docker("image", "tag", images[source], remote)
        pin = remote.rsplit(":", 1)[0] + "@" + push(remote)
        docker("image", "pull", "--platform", target, pin)
        require(docker("image", "inspect", "-f", "{{.Id}}", pin) == images[source],
                f"Registry returned a different image for {name}")
        pins[name] = pin

    return pins


def write_release(out, metadata, pins):
    out.mkdir(parents=True, exist_ok=True)
    (out / "release.json").write_text(json.dumps(metadata, indent=2) + "\n")
    (out / "registry.env").write_text("".join(f"{TARGETS[k]}={v}\n" for k, v in pins.items()))
    print(json.dumps(metadata, indent=2))


def publish(folder, out, registry, refs, revision, commit, version):
    # Single-platform output for the native loopback update and rollback drill.
    target = native_platform()
    images = load_bundle(folder, revision, target)
    pins = stage(images, registry, refs, revision, target)
    # Only promote release aliases after both commit tags round-trip successfully.
    for name, tags in refs.items():
        release = f"{registry}/{tags[1]}"
        docker("image", "tag", pins[name], release)
        require(push(release) == pins[name].split("@")[1], f"Release digest mismatch for {name}")

    write_release(out, {"version": version, "hosting": commit, "website": revision,
                        "platform": target, "images": pins}, pins)


def index_digest(tag):
    text = docker("buildx", "imagetools", "inspect", tag)
    match = re.search(r"^Digest:\s+(" + DIGEST + r")\s*$", text, re.MULTILINE)
    require(match, f"No index digest for {tag}")
    return match[1]


def verify_index(reference, expected):
    index = json.loads(docker("buildx", "imagetools", "inspect", "--raw", reference))
    entries = index.get("manifests", [])
    require(len(entries) == len(PLATFORMS), "Unexpected manifest count")
    actual = {m["platform"]["os"] + "/" + m["platform"]["architecture"]: m["digest"]
              for m in entries}
    require(actual == expected, "Index does not contain the tested platform digests")


def publish_multi(folder, out, registry, refs, revision, commit, version):
    bundles = {}
    for target in PLATFORMS:
        arch = target.split("/")[1]
        images = load_bundle(folder / arch, revision, target)
        # Loading the other archive replaces the shared local git tags.
        for name in TARGETS:
            docker("image", "tag", images[f"drogular-{name}:git-{revision}"],
                   f"drogular-{name}:tested-{arch}-{commit}")
        bundles[target] = images

    platforms = {}
    for target, images in bundles.items():
        platforms[target] = stage(images, registry, refs, revision, target, "-" + target.split("/")[1])

    indexes = {}
    for name, tags in refs.items():
        tag = f"{registry}/{tags[0]}"
        sources = [pins[name] for pins in platforms.values()]
        docker("buildx", "imagetools", "create", "--tag", tag, *sources)
        pin = tag.rsplit(":", 1)[0] + "@" + index_digest(tag)
        verify_index(pin, {key: pair[name].split("@")[1] for key, pair in platforms.items()})
        indexes[name] = pin
    for name, tags in refs.items():
        alias = f"{registry}/{tags[1]}"
        docker("buildx", "imagetools", "create", "--tag", alias, indexes[name])
        require(index_digest(alias) == indexes[name].split("@")[1], "Release index mismatch")

    write_release(out, {"version": version, "hosting": commit, "website": revision,
                        "platforms": platforms}, indexes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["platform", "plan", "publish", "test-local", "test-multi"])
    parser.add_argument("--version", default=os.environ.get("GITHUB_REF_NAME", ""))
    parser.add_argument("--registry", default="ghcr.io")
    parser.add_argument("--output", type=Path, default=ROOT / "dist/registry")
    args = parser.parse_args()
    if args.command == "platform":
        print(native_platform())
        return
    revision = update(ROOT)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    repository = os.environ.get("GITHUB_REPOSITORY", "VSteshenko/drogular-hosting").lower()
    refs = references(repository, args.version, commit)
    if args.command == "plan":
        for tags in refs.values():
            for tag in [tags[0] + "-" + target.split("/")[1] for target in PLATFORMS] + tags:
                print("ghcr.io/" + tag)
        return
    if args.command in ("test-local", "test-multi"):
        require(re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", args.registry), "Expected a loopback registry")
    else:
        require(args.registry == "ghcr.io" and os.getenv("GITHUB_EVENT_NAME") == "push"
                and os.getenv("GITHUB_REF") == "refs/tags/" + args.version
                and os.getenv("GITHUB_SHA") == commit, "Expected the checked-out release tag push")
    if args.command == "test-local":
        publish(ROOT / "dist/images", args.output, args.registry, refs, revision, commit, args.version)
    else:
        publish_multi(ROOT / "dist/bundles", args.output, args.registry, refs, revision, commit, args.version)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
