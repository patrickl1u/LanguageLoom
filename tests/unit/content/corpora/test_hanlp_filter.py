from __future__ import annotations

import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.content.corpora import hanlp_filter


class HanLPFilterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.original_pipeline = hanlp_filter._hanlp_pipeline
        hanlp_filter._hanlp_pipeline = None
        self.addCleanup(self._restore)

    def _restore(self) -> None:
        hanlp_filter._hanlp_pipeline = self.original_pipeline

    def test_cached_load_failure_returns_none(self) -> None:
        hanlp_filter._hanlp_pipeline = False

        self.assertIsNone(hanlp_filter.get_hanlp())
        self.assertEqual(hanlp_filter.pos_tag_sentence("term sentence"), [])
        self.assertTrue(
            hanlp_filter.sentence_has_valid_term(
                "this sentence contains term",
                "term",
                card_pos="Verb",
            )
        )

    def test_card_pos_mapping_normalizes_aliases(self) -> None:
        self.assertEqual(hanlp_filter.card_pos_to_ctb("Name"), {"NN", "NR", "NT"})
        self.assertEqual(hanlp_filter.card_pos_to_ctb("Proper Noun"), {"NN", "NR", "NT"})
        self.assertEqual(hanlp_filter.card_pos_to_ctb("Verb"), {"VV", "VC", "VE"})
        self.assertEqual(hanlp_filter.card_pos_to_ctb("unknown"), set())

    def test_get_hanlp_import_failure_and_success_are_cached(self) -> None:
        with patch.dict(sys.modules, {"hanlp": None}), patch("builtins.print"):
            self.assertIsNone(hanlp_filter.get_hanlp())
            self.assertFalse(hanlp_filter._hanlp_pipeline)

        pipeline = Mock()
        fake_hanlp = SimpleNamespace(
            pretrained=SimpleNamespace(
                mtl=SimpleNamespace(
                    OPEN_TOK_POS_NER_SRL_DEP_SDP_CON_ELECTRA_SMALL_ZH="model-id"
                )
            ),
            load=Mock(return_value=pipeline),
        )
        hanlp_filter._hanlp_pipeline = None
        with patch.dict(sys.modules, {"hanlp": fake_hanlp}), patch("builtins.print"):
            self.assertIs(hanlp_filter.get_hanlp(), pipeline)
            self.assertIs(hanlp_filter.get_hanlp(), pipeline)
        fake_hanlp.load.assert_called_once_with("model-id", devices=-1)

    def test_pos_tag_sentence_returns_tags_and_handles_errors(self) -> None:
        pipeline = Mock(
            side_effect=[
                {"tok": [["\u8a8d\u540c"]], "pos": [["VV"]]},
                RuntimeError("failed"),
            ]
        )
        hanlp_filter._hanlp_pipeline = pipeline

        self.assertEqual(hanlp_filter.pos_tag_sentence("\u6211\u8a8d\u540c\u3002"), [("\u8a8d\u540c", "VV")])
        with patch("builtins.print"):
            self.assertEqual(hanlp_filter.pos_tag_sentence("\u6211\u8a8d\u540c\u3002"), [])

    def test_find_term_match_modes(self) -> None:
        self.assertEqual(
            hanlp_filter.find_term_match([("\u8a8d\u540c", "VV")], "\u8a8d\u540c"),
            hanlp_filter.TermMatch(tag="VV", mode="exact", token="\u8a8d\u540c"),
        )
        self.assertEqual(
            hanlp_filter.find_term_match([("\u8a8d", "VV"), ("\u540c", "VV")], "\u8a8d\u540c").mode,
            "multi-token",
        )
        self.assertIsNone(hanlp_filter.find_term_match([("\u8a8d\u540c\u611f", "NN")], "\u8a8d\u540c"))
        self.assertEqual(
            hanlp_filter.find_term_match([("\u8a8d\u540c\u611f", "NN")], "\u8a8d\u540c", allow_compound=True).mode,
            "prefix-compound",
        )
        self.assertEqual(
            hanlp_filter.find_term_match([("\u4e0d\u8a8d\u540c", "VV")], "\u8a8d\u540c", allow_compound=True).mode,
            "infix-compound",
        )
    def test_sentence_has_valid_term_uses_hanlp_tags_and_fallback(self) -> None:
        with patch.object(hanlp_filter, "pos_tag_sentence", return_value=[("\u8a8d\u540c", "VV")]):
            self.assertTrue(hanlp_filter.sentence_has_valid_term("\u6211\u8a8d\u540c\u3002", "\u8a8d\u540c", card_pos="Verb"))
            self.assertFalse(hanlp_filter.sentence_has_valid_term("\u6211\u8a8d\u540c\u3002", "\u8a8d\u540c", card_pos="Noun"))
            self.assertTrue(hanlp_filter.sentence_has_valid_term("\u6211\u8a8d\u540c\u3002", "\u8a8d\u540c"))

        with patch.object(hanlp_filter, "pos_tag_sentence", return_value=[("\u8a8d\u540c\u611f", "NN")]):
            self.assertFalse(hanlp_filter.sentence_has_valid_term("\u8a8d\u540c\u611f", "\u8a8d\u540c"))
            self.assertTrue(
                hanlp_filter.sentence_has_valid_term(
                    "\u8a8d\u540c\u611f",
                    "\u8a8d\u540c",
                    card_pos="Noun",
                    allow_prefix_compound=True,
                )
            )


if __name__ == "__main__":
    unittest.main()
