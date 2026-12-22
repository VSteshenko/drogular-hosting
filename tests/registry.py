"""Registry promotion checks without credentials, network or Docker."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import registry


class RegistryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.commit = "b" * 40
        self.revision = registry.update(registry.ROOT)
        self.refs = registry.references("owner/hosting", "v0.4.0", self.commit)
        self.ids = {f"drogular-{name}:git-{self.revision}": "sha256:" + str(i) * 64
                    for i, name in enumerate(registry.TARGETS)}
        (self.folder / "images.txt").write_text("".join(
            f"{tag} {image} linux/arm64\n" for tag, image in self.ids.items()))
        (self.folder / "images.tar.gz").write_bytes(b"fixture")
        (self.folder / "website.lock").write_bytes((registry.ROOT / "website.lock").read_bytes())
        self.checksum()

    def checksum(self):
        names = ["images.tar.gz", "images.txt", "website.lock"]
        (self.folder / "SHA256SUMS").write_text("".join(
            f"{hashlib.sha256((self.folder / name).read_bytes()).hexdigest()}  {name}\n"
            for name in names))

    def test_release_tags(self):
        self.assertEqual(self.refs["website"], ["owner/hosting/website:sha-" + self.commit,
                                               "owner/hosting/website:v0.4.0"])
        for tag in ("v1", "main", "latest", "v1.2.3-rc.1", "v01.0.0", "v1.2.3\n"):
            with self.assertRaises(ValueError):
                registry.references("owner/hosting", tag, self.commit)

    def test_checksum_and_lock(self):
        self.assertEqual(registry.check_bundle(self.folder, self.revision), self.ids)
        (self.folder / "website.lock").write_text("revision=other")
        with self.assertRaisesRegex(ValueError, "Checksum"):
            registry.check_bundle(self.folder, self.revision)
        self.checksum()
        with self.assertRaisesRegex(ValueError, "checkout"):
            registry.check_bundle(self.folder, self.revision)

    def test_no_release_alias_if_pull_returns_wrong_image(self):
        def fake(*args):
            if args[:2] == ("image", "inspect"):
                if args[2] == "-f":
                    return "wrong"
                return json.dumps([{"Id": self.ids[args[2]], "Os": "linux", "Architecture": "arm64",
                                    "Config": {"Labels": {"org.opencontainers.image.revision": self.revision}}}])
            return ""

        with patch.object(registry, "docker", side_effect=fake), \
                patch.object(registry, "push", return_value="sha256:" + "a" * 64) as push:
            with self.assertRaisesRegex(ValueError, "different image"):
                registry.publish(self.folder, self.folder, "ghcr.io", self.refs,
                                 self.revision, self.commit, "v0.4.0")
            push.assert_called_once_with("ghcr.io/" + self.refs["website"][0])
            self.assertFalse((self.folder / "registry.env").exists())


if __name__ == "__main__":
    unittest.main()
