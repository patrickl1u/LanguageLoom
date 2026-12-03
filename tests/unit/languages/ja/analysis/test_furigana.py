"""Observable exact-reading, fallback and immutable-resource contracts."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from anki_builder_app.composition.audio_provider import AudioProvider
from anki_builder_app.languages.ja.analysis.furigana import IndexedFuriganaAlignment, validated_segments
from tests.unit.languages.ja.analysis.test_reading_hints import reading_service


class FuriganaTests(unittest.TestCase):
    def test_packaged_readings_keep_irregular_groups_and_exact_context(self):
        alignment = AudioProvider().japanese_furigana_alignment()
        for text, reading, expected in (
            ("小説家", "ショウセツカ", (("小", "しょう"), ("説", "せつ"), ("家", "か"))),
            ("大人", "おとな", (("大人", "おとな"),)),
            ("今日", "きょう", (("今日", "きょう"),)),
            ("今日", "こんにち", (("今", "こん"), ("日", "にち"))),
            ("食べる", "たべる", (("食", "た"), ("べる", ""))),
        ):
            with self.subTest(text=text, reading=reading):
                self.assertEqual(tuple((part.text, part.kana) for part in alignment.segments(text, reading)), expected)
        self.assertEqual(alignment.segments("小説家", "ねこ"), ())
        self.assertEqual(alignment.segments("小说家", "しょうせつか"), ())

    def test_reading_service_keeps_whole_word_on_missing_or_failed_alignment(self):
        class Missing:
            def segments(self, text, reading):
                return ()
        class Failed:
            def segments(self, text, reading):
                raise OSError("private diagnostic")
        for alignment in (Missing(), Failed()):
            result = replace(reading_service(), alignment=alignment).analyze("小説家")
            self.assertEqual(result.spans[0].kana, "しょうせつか")
            self.assertEqual(result.spans[0].segments, ())
            self.assertEqual(result.unresolved, ())

    def test_bad_missing_or_corrupt_asset_never_changes_known_readings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broken.sqlite3"
            self.assertEqual(IndexedFuriganaAlignment(path, "0" * 64).segments("猫", "ねこ"), ())
            path.write_bytes(b"not a database")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            for expected in (digest, "0" * 64):
                self.assertEqual(IndexedFuriganaAlignment(path, expected).segments("猫", "ねこ"), ())

    def test_invalid_partial_alignment_is_rejected(self):
        for values in (None, [], [{"ruby": "小", "rt": "しょう"}], [{"ruby": "小説家", "rt": "ねこ"}], [{"ruby": 1}]):
            self.assertEqual(validated_segments("小説家", "しょうせつか", values), ())

    def test_packaged_index_is_integral_and_queries_are_thread_safe(self):
        root = Path(__file__).resolve().parents[5] / "anki_builder_app/languages/ja/resources"
        # The manifest is independently compared to packaged bytes, including
        # failures before any lookup; a writable connection is never required.
        manifest = json.loads((root / "furigana.json").read_text())
        before = hashlib.sha256((root / "furigana.sqlite3").read_bytes()).hexdigest()
        self.assertEqual(before, manifest["index_sha256"])
        alignment = AudioProvider().japanese_furigana_alignment()
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(lambda _: alignment.segments("小説家", "しょうせつか"), range(12)))
        self.assertTrue(all(len(value) == 3 for value in results))
        self.assertEqual(hashlib.sha256((root / "furigana.sqlite3").read_bytes()).hexdigest(), before)
