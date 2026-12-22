"""Publish the tested ARM64 bundle and record the registry's manifest digests."""
import argparse
import hashlib
import json
import os
from pathlib import Path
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


def references(repository, version, commit):
    require(re.fullmatch(r"[a-z0-9-]+/[a-z0-9_.-]+", repository), "Invalid repository")
    require(re.fullmatch(VERSION, version), "Expected a release tag vMAJOR.MINOR.PATCH")
    require(re.fullmatch(SHA, commit), "Expected a full hosting commit SHA")
    return {name: [f"{repository}/{name}:{tag}" for tag in (f"sha-{commit}", version)]
            for name in TARGETS}


def check_bundle(folder, revision):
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
        require(platform == "linux/arm64" and re.fullmatch(DIGEST, image_id), "Invalid image metadata")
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


def publish(folder, out, registry, refs, revision, commit, version):
    images = check_bundle(folder, revision)
    docker("image", "load", "-i", str(folder / "images.tar.gz"))
    for source, expected in images.items():
        info = json.loads(docker("image", "inspect", source))[0]
        require(info["Id"] == expected, f"Unexpected image ID for {source}")
        require((info["Os"], info["Architecture"]) == ("linux", "arm64"), "Wrong image platform")
        labels = info["Config"]["Labels"] or {}
        require(labels.get("org.opencontainers.image.revision") == revision, "Wrong Website revision")

    pins = {}
    for name, tags in refs.items():
        source = f"drogular-{name}:git-{revision}"
        remote = f"{registry}/{tags[0]}"
        docker("image", "tag", images[source], remote)
        pin = remote.rsplit(":", 1)[0] + "@" + push(remote)
        docker("image", "pull", pin)
        require(docker("image", "inspect", "-f", "{{.Id}}", pin) == images[source],
                f"Registry returned a different image for {name}")
        pins[name] = pin

    # Only promote release aliases after both commit tags round-trip successfully.
    for name, tags in refs.items():
        release = f"{registry}/{tags[1]}"
        docker("image", "tag", pins[name], release)
        require(push(release) == pins[name].split("@")[1], f"Release digest mismatch for {name}")

    out.mkdir(parents=True, exist_ok=True)
    metadata = {"version": version, "hosting": commit, "website": revision,
                "platform": "linux/arm64", "images": pins}
    (out / "release.json").write_text(json.dumps(metadata, indent=2) + "\n")
    (out / "registry.env").write_text("".join(f"{TARGETS[k]}={v}\n" for k, v in pins.items()))
    print(json.dumps(metadata, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["plan", "publish", "test-local"])
    parser.add_argument("--version", default=os.environ.get("GITHUB_REF_NAME", ""))
    parser.add_argument("--registry", default="ghcr.io")
    parser.add_argument("--output", type=Path, default=ROOT / "dist/registry")
    args = parser.parse_args()
    revision = update(ROOT)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    repository = os.environ.get("GITHUB_REPOSITORY", "VSteshenko/drogular-hosting").lower()
    refs = references(repository, args.version, commit)
    if args.command == "plan":
        for tags in refs.values():
            for tag in tags:
                print("ghcr.io/" + tag)
        return
    if args.command == "test-local":
        require(re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", args.registry), "Expected a loopback registry")
    else:
        require(args.registry == "ghcr.io" and os.getenv("GITHUB_EVENT_NAME") == "push"
                and os.getenv("GITHUB_REF") == "refs/tags/" + args.version
                and os.getenv("GITHUB_SHA") == commit, "Expected the checked-out release tag push")
    publish(ROOT / "dist/images", args.output, args.registry, refs, revision, commit, args.version)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
