"""Tests for the Anki 25.09.2 media preservation boundary."""

from __future__ import annotations

import unittest

from anki_builder_app.libs.anki_connect.media import (
    MAX_MEDIA_FILENAME_BYTES,
    MAX_SYNCABLE_MEDIA_BYTES,
    require_no_casefold_media_collisions,
    require_normalized_media_filename,
    require_syncable_media_size,
)


class AnkiMediaValidationTests(unittest.TestCase):
    def test_preservation_safe_names_match_anki_25_09_2_boundaries(self) -> None:
        names = (
            "hello 100%.jpg",
            " leading-space.mp3",
            "con_.jpg",
            "caf\N{LATIN SMALL LETTER E WITH ACUTE}.mp3",
            "x" * MAX_MEDIA_FILENAME_BYTES,
            "\N{CJK UNIFIED IDEOGRAPH-53B2}" * 40,
        )

        self.assertEqual(
            tuple(require_normalized_media_filename(name) for name in names),
            names,
        )

    def test_names_anki_would_normalize_or_skip_are_rejected(self) -> None:
        invalid = (
            "",
            *tuple(f"a{character}b.mp3" for character in '[]<>:\"/?*^\\|'),
            "control\x00.mp3",
            "delete\x7f.mp3",
            "unassigned\u0378.mp3",
            "non\N{NO-BREAK SPACE}breaking.mp3",
            "cafe\N{COMBINING ACUTE ACCENT}.mp3",
            "CON",
            "con.jpg",
            "LPT9.txt",
            "trailing.",
            "trailing ",
            "thumbs.db",
            "THUMBS.DB",
            ".ds_store",
            ".DS_STORE",
            "x" * (MAX_MEDIA_FILENAME_BYTES + 1),
            ("\N{CJK UNIFIED IDEOGRAPH-53B2}" * 40) + "x",
        )
        for name in invalid:
            with self.subTest(name=name), self.assertRaises(ValueError):
                require_normalized_media_filename(name)

    def test_syncable_content_size_is_inclusive(self) -> None:
        self.assertEqual(require_syncable_media_size(1), 1)
        self.assertEqual(
            require_syncable_media_size(MAX_SYNCABLE_MEDIA_BYTES),
            MAX_SYNCABLE_MEDIA_BYTES,
        )
        for size in (0, -1, True, MAX_SYNCABLE_MEDIA_BYTES + 1):
            with self.subTest(size=size), self.assertRaises(ValueError):
                require_syncable_media_size(size)

    def test_casefold_collisions_are_rejected_as_one_batch(self) -> None:
        self.assertEqual(
            require_no_casefold_media_collisions(("one.mp3", "two.mp3")),
            ("one.mp3", "two.mp3"),
        )
        for values in (
            ("same.mp3", "same.mp3"),
            ("Audio.MP3", "audio.mp3"),
            ("stra\N{LATIN SMALL LETTER SHARP S}e.mp3", "STRASSE.mp3"),
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                require_no_casefold_media_collisions(values)


if __name__ == "__main__":
    unittest.main()
