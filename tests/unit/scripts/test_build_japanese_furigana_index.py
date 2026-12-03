"""Reproducible index construction and source integrity."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from anki_builder_app.languages.ja.analysis.furigana import IndexedFuriganaAlignment
from scripts.build_japanese_furigana_index import build_index


class BuildJapaneseFuriganaIndexTests(unittest.TestCase):
    def test_reproducible_index_excludes_conflicts_and_invalid_alignments(self):
        entries = [
            {"text": "今日", "reading": "きょう", "furigana": [{"ruby": "今日", "rt": "きょう"}]},
            {"text": "猫", "reading": "ねこ", "furigana": [{"ruby": "猫", "rt": "ねこ"}]},
            {"text": "今日", "reading": "きょう", "furigana": [{"ruby": "今", "rt": "きょ"}, {"ruby": "日", "rt": "う"}]},
            {"text": "今日", "reading": "きょう", "furigana": [{"ruby": "今日", "rt": "きょう"}]},
            {"text": "小説家", "reading": "しょうせつか", "furigana": [{"ruby": "小", "rt": "しょう"}]},
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.json"
            source.write_text(json.dumps(entries), encoding="utf-8-sig")
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            first = build_index(source, root / "first.sqlite3", expected_sha256=digest)
            second = build_index(source, root / "second.sqlite3", expected_sha256=digest)
            self.assertEqual(first, second)
            self.assertEqual(first["entries"], 1)
            alignment = IndexedFuriganaAlignment(root / "first.sqlite3", first["index_sha256"])
            self.assertTrue(alignment.segments("猫", "ねこ"))
            self.assertEqual(alignment.segments("今日", "きょう"), ())
            with self.assertRaises(FileExistsError):
                build_index(source, root / "first.sqlite3", expected_sha256=digest)

    def test_source_checksum_failure_creates_no_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source.json", root / "output.sqlite3"
            source.write_text("[]")
            with self.assertRaisesRegex(ValueError, "checksum"):
                build_index(source, output)
            self.assertFalse(output.exists())
