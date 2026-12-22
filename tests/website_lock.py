"""Round-trip checks for the same pin changes used by CI."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from website_lock import EXAMPLES, update


class PinTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for file in ("website.lock", "compose.yaml", *EXAMPLES):
            shutil.copyfile(ROOT / file, self.root / file)
        (self.root / ".env").write_text("WEBSITE_IMAGE=custom:local\n")
        self.before = self.snapshot()

    def snapshot(self):
        return {p.name: p.read_bytes() for p in self.root.iterdir()}

    def test_update_and_rollback(self):
        old = update(self.root)
        new = "a" * 40 if old != "a" * 40 else "b" * 40
        update(self.root, new)
        self.assertEqual(update(self.root), new)
        self.assertEqual(self.snapshot()[".env"], self.before[".env"])
        update(self.root, old)
        self.assertEqual(self.snapshot(), self.before)

    def test_reject_invalid_revision(self):
        for value in ("", "main", "abc", "z" * 40, "a" * 40 + "\n"):
            with self.assertRaises(ValueError):
                update(self.root, value)
        self.assertEqual(self.snapshot(), self.before)

    def test_reject_drift_before_writes(self):
        (self.root / "compose.yaml").write_text("services: {}\n")
        before = self.snapshot()
        with self.assertRaises(ValueError):
            update(self.root, "b" * 40)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
