"""Release selection and deployment guardrails, without Docker or credentials."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import deploy


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.release = {
            "version": "v0.10.0", "hosting": "a" * 40, "website": "b" * 40,
            "platform": "linux/arm64",
            "images": {target: f"ghcr.io/vsteshenko/drogular-hosting/{target}@sha256:" + "c" * 64
                       for target in deploy.TARGETS},
        }

    def test_metadata(self):
        deploy.validate(self.release)
        for override in ({"platform": "linux/amd64"}, {"hosting": "main"}, {"images": {}},
                         {"version": "v0.10.0-rc"}, {"website": "bad"}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                deploy.validate({**self.release, **override})
        ref = self.release["images"]["website"]
        for invalid in (ref.replace("ghcr.io", "other.example"), ref.replace("website", "mini-store"),
                        ref[:-1], ref.split("@")[0] + ":latest"):
            with self.assertRaises(ValueError):
                deploy.validate({**self.release, "images": {**self.release["images"], "website": invalid}})

    def test_no_downgrades_or_rewritten_versions(self):
        deploy.check_version({"version": "v0.9.9"}, self.release)
        deploy.check_version(self.release, self.release)
        for change in ({"version": "v0.9.9"}, {"hosting": "d" * 40}):
            with self.assertRaises(ValueError):
                deploy.check_version(self.release, {**self.release, **change})

    def test_discovery(self):
        sha = self.release["hosting"]
        tags = [{"name": v, "commit": {"sha": sha}} for v in ("v0.9.9", "v2.0.0-rc", "v0.10.0")]
        runs = {"workflow_runs": [{"id": 9, "head_sha": sha, "event": "push", "conclusion": "success"}]}
        artifact = {"name": "registry-linux-arm64-" + sha, "expired": False}

        def download(*args):
            (Path(args[-1]) / "release.json").write_text(json.dumps(self.release))

        with patch.object(deploy, "command", side_effect=download) as fetch:
            with patch.object(deploy, "api", side_effect=[tags, runs, {"artifacts": [artifact]}]):
                self.assertEqual(deploy.latest(), self.release)
            fetch.assert_called_once()
            artifact["expired"] = True
            with patch.object(deploy, "api", side_effect=[tags, runs, {"artifacts": [artifact]}]):
                self.assertIsNone(deploy.latest())
            fetch.assert_called_once()

    def exercise_failure(self, output, checks, replacements, error):
        catalog = {"website": {"host": "website.localhost", "target": "website", "port": 8080}}
        old = {"Config": {"Image": "old"}, "Image": "old-id"}
        proxy = {"Config": {"Labels": {deploy.ROUTE_LABEL: deploy.route_id(catalog)}}}
        new = {"Os": "linux", "Architecture": "arm64", "Id": "new-id",
               "Config": {"Labels": {"org.opencontainers.image.revision": self.release["website"]}}}
        with patch.object(deploy, "running", side_effect=lambda _, name: name), \
                patch.object(deploy, "inspect", side_effect=[old, proxy]), \
                patch.object(deploy, "command", return_value=json.dumps([new])), \
                patch.object(deploy.subprocess, "run"), patch.object(deploy, "require_local_image"), \
                patch.object(deploy, "verify", side_effect=checks) as verify, \
                patch.object(deploy, "replace", side_effect=replacements) as replace, \
                patch("sys.stderr"), patch("sys.stdout"):
            with self.assertRaisesRegex(ValueError, error):
                deploy.apply("website", catalog, output, [], self.release, False)
            self.assertFalse((output / "deployments/website.json").exists())
            return verify, replace

    def test_failed_preflight_leaves_site_untouched(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            _, replace = self.exercise_failure(output, [ValueError("old site unhealthy")], [],
                                               "old site unhealthy")
            replace.assert_not_called()
            self.assertFalse((output / "deployments/website.failed.json").exists())

    def test_https_failure_rolls_back_first_update_and_blocks_watch_retry(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            (output / "deployments").mkdir()
            verify, replace = self.exercise_failure(
                output, [None, ValueError("HTTPS 503"), None], [None, None], "previous image verified")
            self.assertEqual(replace.call_args.args[-1], "old")
            self.assertEqual(verify.call_args.args[2:4], ("old", "old-id"))
            with patch.object(deploy, "running") as running, patch("sys.stdout"):
                deploy.apply("website", {"website": {"target": "website"}}, output, [],
                             self.release, False, watch=True)
                running.assert_not_called()

    def test_rollback_failure_is_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            (output / "deployments").mkdir()
            self.exercise_failure(output, [None], [ValueError("startup"), ValueError("restore")],
                                  "ROLLBACK FAILED")

    def test_watch_retries_transient_failure(self):
        with patch.dict(os.environ, {"SITE": "website", "RELEASE": "/fixture", "INTERVAL": "60"}), \
                patch.object(deploy, "reconcile", side_effect=[OSError("test"), None]) as run, \
                patch.object(deploy.time, "sleep", side_effect=[None, KeyboardInterrupt]), \
                patch("sys.stderr"), self.assertRaises(KeyboardInterrupt):
            deploy.main("site-watch", [])
        self.assertEqual(run.call_count, 2)


if __name__ == "__main__":
    unittest.main()
