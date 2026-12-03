"""Preparation refuses changed snapshots before parsing source content."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.evaluation.prepare_learning_corpora import prepare


class LearningPreparationTests(unittest.TestCase):
    def test_hash_pin_is_checked_before_parsing(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "hsk19.zip").write_bytes(b"changed snapshot")
            with self.assertRaisesRegex(ValueError, "input hash mismatch"):
                prepare(path, ("hsk19",), purpose="bot")

    def test_choosing_all_four_does_not_skip_a_changed_source_hash(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "hsk-sentences.csv").write_bytes(b"changed annotated export")
            with self.assertRaisesRegex(ValueError, "input hash mismatch"):
                prepare(path, ("hsk-annotated", "c3", "hsk19", "cft"), purpose="bot")


if __name__ == "__main__":
    unittest.main()
