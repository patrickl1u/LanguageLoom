"""Tests for card candidate helper functions."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from anki_builder_app.deck_content.candidate_helpers import (
    build_tags,
    join_alt_forms,
    merge_unique_forms,
    parse_term_batch,
    parse_terms,
    prepare_media_assets,
    slugify_tag,
    split_alt_forms,
)


TRAD_WUSHI = "\u52d9\u5be6"
SIMP_WUSHI = "\u52a1\u5b9e"
TRAD_SHIYONG = "\u5be6\u7528"
TRAD_SHIJI = "\u5be6\u969b"
PUNCTUATED_MAXIM = "\u9ad8\u7bc9\u7246\uff0c\u5ee3\u7a4d\u7ce7\uff0c\u7de9\u7a31\u738b"


class CandidateServiceTests(unittest.TestCase):
    """Verify pure helpers used by Discord card candidate building."""

    def test_parse_terms_deduplicates_nonempty_lines(self) -> None:
        terms = parse_terms(
            f" {TRAD_WUSHI} \r\n\n{SIMP_WUSHI}\n{TRAD_SHIYONG}\r{TRAD_WUSHI}"
        )

        self.assertEqual(terms, [TRAD_WUSHI, SIMP_WUSHI, TRAD_SHIYONG])

    def test_parse_terms_preserves_commas_and_semicolons(self) -> None:
        punctuated_terms = (
            PUNCTUATED_MAXIM,
            "bread, butter; jam",
            f"{TRAD_WUSHI}\uff1b{TRAD_SHIYONG}",
            f"{TRAD_WUSHI}\u3001{TRAD_SHIYONG}",
        )

        for term in punctuated_terms:
            with self.subTest(term=term):
                self.assertEqual(parse_terms(term), [term])

    def test_parse_term_batch_validates_empty_and_oversized_input(self) -> None:
        self.assertEqual(
            parse_term_batch(f"{TRAD_WUSHI}\n{SIMP_WUSHI}\n{TRAD_WUSHI}", 2),
            [TRAD_WUSHI, SIMP_WUSHI],
        )
        with self.assertRaisesRegex(ValueError, "no terms found"):
            parse_term_batch(" \n ", 2)
        with self.assertRaisesRegex(ValueError, "max per command is 1"):
            parse_term_batch(f"{TRAD_WUSHI}\n{SIMP_WUSHI}", 1)
        with self.assertRaisesRegex(ValueError, "max terms must be positive"):
            parse_term_batch(TRAD_WUSHI, 0)

    def test_slugify_tag_returns_safe_fallback(self) -> None:
        self.assertEqual(slugify_tag("Adj / Verb"), "adj_verb")
        self.assertEqual(slugify_tag("???"), "unspecified")

    def test_build_tags_includes_standard_discord_metadata(self) -> None:
        with patch(
            "anki_builder_app.deck_content.candidate_helpers.today_tag",
            return_value="date::2026-05-25",
        ):
            tags = build_tags("Adj", user_id=123, guild_id=456)

        self.assertEqual(
            tags,
            [
                "source::discord",
                "ingest::auto",
                "pos::adj",
                "discord_user::123",
                "discord_guild::456",
                "date::2026-05-25",
            ],
        )

    def test_prepare_media_assets_keeps_only_existing_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            audio_path = Path(temp_dir) / "word.mp3"
            audio_path.write_bytes(b"audio")

            assets = prepare_media_assets(
                str(audio_path),
                str(Path(temp_dir) / "missing.mp3"),
                "",
            )

        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0].filename, "word.mp3")

    def test_alt_form_helpers_preserve_order(self) -> None:
        forms = merge_unique_forms([TRAD_WUSHI], [SIMP_WUSHI, TRAD_WUSHI, TRAD_SHIJI])

        self.assertEqual(forms, [TRAD_WUSHI, SIMP_WUSHI, TRAD_SHIJI])
        self.assertEqual(split_alt_forms(join_alt_forms(forms)), forms)


if __name__ == "__main__":
    unittest.main()
