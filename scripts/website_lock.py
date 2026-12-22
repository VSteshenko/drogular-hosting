"""Check and update the Website revision and all default Compose references."""
import argparse
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = (".env.example", ".env.staging.example", ".env.production.example")
SHA = r"[0-9a-f]{40}"


def update(root, revision=None):
    lock = root / "website.lock"
    original = lock.read_text()
    match = re.fullmatch(rf"revision=({SHA})\nbase=ubuntu@sha256:[0-9a-f]{{64}}\n?", original)
    if not match:
        raise ValueError("Invalid website.lock")
    current = match[1]
    if revision is not None and not re.fullmatch(SHA, revision):
        raise ValueError("Expected a full lowercase 40-character Website commit SHA")

    # Check every pin before writing any files. Never edit private .env overrides.
    image = "drogular-website:git-" + current
    files = {lock: original}
    for filename in (*EXAMPLES, "compose.yaml"):
        path = root / filename
        text = path.read_text()
        expected = ("image: ${WEBSITE_IMAGE:-" + image + "}" if filename == "compose.yaml"
                    else "WEBSITE_IMAGE=" + image)
        if sum(line.strip() == expected for line in text.splitlines()) != 1 or text.count(image) != 1:
            raise ValueError(f"{filename} does not match website.lock")
        files[path] = text
    if revision is not None and revision != current:
        for path, text in files.items():
            value = (text.replace("revision=" + current, "revision=" + revision) if path == lock
                     else text.replace(image, "drogular-website:git-" + revision))
            path.write_text(value)
    return revision or current


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set", dest="revision", metavar="SHA")
    args = parser.parse_args()
    try:
        print(update(ROOT, args.revision))
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
