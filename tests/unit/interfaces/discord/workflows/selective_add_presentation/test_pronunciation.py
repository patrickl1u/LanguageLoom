"""Tests for selective-add pronunciation decisions."""

from __future__ import annotations

from dataclasses import replace
import unittest

from anki_builder_app.content.dictionaries.entries import (
    mandarin_pronunciation_option,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.pronunciation import (
    ambiguous_bundle_indices,
    pronunciation_provenance_label,
)
from .test_preview import _preview


class SelectiveAddPronunciationTests(unittest.TestCase):
    def test_identifies_ambiguous_bundles_and_register_labels(self) -> None:
        putonghua = mandarin_pronunciation_option(
            "hu2 po1",
            ("putonghua",),
        )
        guoyu = mandarin_pronunciation_option(
            "hu2 bo2",
            ("guoyu",),
        )
        preview = _preview(pronunciations=(putonghua, guoyu))
        preview = replace(
            preview,
            bundles=(
                replace(
                    preview.bundles[0],
                    pronunciation_options=(putonghua, guoyu),
                ),
            ),
        )

        self.assertEqual(ambiguous_bundle_indices(preview), (0,))
        self.assertEqual(
            pronunciation_provenance_label(putonghua),
            "Putonghua",
        )


if __name__ == "__main__":
    unittest.main()
