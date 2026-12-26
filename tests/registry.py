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
        machine = patch("platform.machine", return_value="aarch64")
        machine.start()
        self.addCleanup(machine.stop)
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

    def test_bundle_requires_selected_architecture(self):
        with self.assertRaisesRegex(ValueError, "metadata"):
            registry.check_bundle(self.folder, self.revision, "linux/amd64")
        path = self.folder / "images.txt"
        path.write_text(path.read_text().replace("linux/arm64", "linux/amd64"))
        self.checksum()
        self.assertEqual(registry.check_bundle(self.folder, self.revision, "linux/amd64"), self.ids)

    def test_validate_both_bundles_before_push(self):
        with patch.object(registry, "load_bundle", side_effect=[self.ids, ValueError("wrong arch")]), \
                patch.object(registry, "docker"), patch.object(registry, "push") as push:
            with self.assertRaisesRegex(ValueError, "wrong arch"):
                registry.publish_multi(self.folder, self.folder, "ghcr.io", self.refs,
                                       self.revision, self.commit, "v0.4.0")
            push.assert_not_called()

    def test_index_rejects_mixed_platforms(self):
        expected = {"linux/arm64": "sha256:" + "a"*64, "linux/amd64": "sha256:" + "b"*64}
        entries = [{"platform": {"os": "linux", "architecture": arch.split("/")[1]}, "digest": digest}
                   for arch, digest in expected.items()]
        with patch.object(registry, "docker") as inspect:
            inspect.return_value = json.dumps({"manifests": entries})
            registry.verify_index("test", expected)
            for invalid in (entries[:1], entries*2, [entries[0], entries[0]],
                            [entries[0], dict(entries[1], digest=entries[0]["digest"])]):
                inspect.return_value = json.dumps({"manifests": invalid})
                with self.assertRaises(ValueError):
                    registry.verify_index("test", expected)

    def test_second_index_failure_blocks_both_version_aliases(self):
        def publish_pair(images, host, refs, revision, target, suffix):
            self.assertEqual(suffix, "-" + target.split("/")[1])
            return {name: host + "/" + name + "@" + digest for name, digest in
                    zip(registry.TARGETS, images.values())}

        with patch.object(registry, "load_bundle", return_value=self.ids), \
                patch.object(registry, "stage", side_effect=publish_pair), \
                patch.object(registry, "index_digest", return_value="sha256:" + "f"*64), \
                patch.object(registry, "verify_index", side_effect=[None, ValueError("wrong digest")]), \
                patch.object(registry, "docker") as docker, self.assertRaisesRegex(ValueError, "wrong digest"):
            registry.publish_multi(self.folder, self.folder, "ghcr.io", self.refs,
                                   self.revision, self.commit, "v0.4.0")
        tags = [c.args[4] for c in docker.call_args_list if c.args[:3] == ("buildx", "imagetools", "create")]
        self.assertEqual(tags, ["ghcr.io/" + pair[0] for pair in self.refs.values()])
        self.assertFalse((self.folder / "release.json").exists())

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
