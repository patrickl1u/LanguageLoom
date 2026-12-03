"""Tests for atomic non-JSON file publication."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from anki_builder_app.persistence import atomic_file


class AtomicFileTests(unittest.TestCase):
    def test_text_and_bytes_are_published_without_temporary_files(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "nested" / "value.txt"
            atomic_file.write_text_atomic(path, "first")
            self.assertEqual(path.read_text(encoding="utf-8"), "first")

            atomic_file.write_bytes_atomic(path, b"second")
            self.assertEqual(path.read_bytes(), b"second")
            self.assertEqual(list(path.parent.glob("*.tmp")), [])

    def test_failed_replace_preserves_previous_file_and_cleans_temporary_file(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "value.txt"
            path.write_text("previous", encoding="utf-8")
            with patch.object(atomic_file.os, "replace", side_effect=OSError("blocked")):
                with self.assertRaisesRegex(OSError, "blocked"):
                    atomic_file.write_text_atomic(path, "replacement")

            self.assertEqual(path.read_text(encoding="utf-8"), "previous")
            self.assertEqual(list(path.parent.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
