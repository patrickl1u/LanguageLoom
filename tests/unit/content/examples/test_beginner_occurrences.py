"""Closed separable-verb matching must not admit arbitrary character gaps."""

import unittest

from anki_builder_app.content.examples.beginner_occurrences import (
    beginner_occurrences, mask_beginner_occurrences, valid_separated_occurrence,
)
from anki_builder_app.languages.chinese.script import to_simplified


class BeginnerOccurrencesTests(unittest.TestCase):
    def test_supported_insertions_preserve_quantity_as_surrounding_language(self):
        for text, target, masked in (
            ("我刷牙。", "刷牙", "我  。"),
            ("我刷過兩次牙。", "刷牙", "我 过两次 。"),
            ("他搬了家。", "搬家", "他 了 。"),
            ("他搬九十九次家。", "搬家", "他 九十九次 。"),
            ("刷99次牙。", "刷牙", " 99次 。"),
        ):
            with self.subTest(text=text):
                normalized = to_simplified(text)
                matches = beginner_occurrences(normalized, (target, target))
                self.assertEqual(len(matches), 1)
                self.assertEqual(mask_beginner_occurrences(normalized, matches), masked)

    def test_unknown_forms_arbitrary_gaps_and_reversed_words_do_not_match(self):
        for text, target in (
            ("这是牙刷。", "刷牙"), ("刷了，牙很白。", "刷牙"),
            ("刷他的牙。", "刷牙"), ("刷一百次牙。", "刷牙"),
            ("搬到了我家附近。", "搬家"), ("学了习。", "学习"),
            ("刷0次牙。", "刷牙"), ("刷100次牙。", "刷牙"),
        ):
            with self.subTest(text=text):
                self.assertEqual(beginner_occurrences(text, (target,)), ())

    def test_pos_proof_requires_aligned_independent_verb_and_object_tokens(self):
        text = "我刷两次牙。"
        matches = beginner_occurrences(text, ("刷牙",))
        tags = [("我", "PN"), ("刷", "VV"), ("两", "CD"), ("次", "M"), ("牙", "NN"), ("。", "PU")]
        self.assertTrue(valid_separated_occurrence(text, matches, tags))
        for bad in ([], tags[1:], [(x, "NN" if x == "刷" else tag) for x, tag in tags], [("我", "PN"), ("刷两次牙", "VV"), ("。", "PU")]):
            with self.subTest(tags=bad):
                self.assertFalse(valid_separated_occurrence(text, matches, bad))
        compound = "搬了家庭用品。"
        self.assertFalse(valid_separated_occurrence(compound, beginner_occurrences(compound, ("搬家",)), [("搬", "VV"), ("了", "AS"), ("家庭用品", "NN"), ("。", "PU")]))

    def test_repeated_occurrences_and_overlapping_forms_are_not_double_counted(self):
        text = "我刷过牙，他也刷牙。"
        self.assertEqual(len(beginner_occurrences(text, ("刷牙", "刷"))), 2)
        self.assertEqual(mask_beginner_occurrences(text, beginner_occurrences(text, ("刷牙",))), "我 过 ，他也  。")
