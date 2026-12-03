"""Duplicate copies retain evidence without multiplying sentence preferences."""

from dataclasses import replace
import unittest

from anki_builder_app.content.examples.beginner_forms import BeginnerFormContext
from anki_builder_app.content.learning_corpora.duplicates import (
    LearningSentenceGroup, group_learning_sentences,
)
from anki_builder_app.content.learning_corpora.models import LearningSentence


class LearningDuplicateTests(unittest.TestCase):
    def test_preference_is_one_bounded_value_and_known_levels_are_not_ungraded(self):
        for levels, expected in (
            (("",), 0.01), (("", "", ""), 0.01),
            (("1",), 0.025), (("2", "3", "1"), 0.025),
            (("4",), 0.0), (("7-9",), 0.0),
            (("7-9", ""), 0.0), (("2", "7-9"), 0.025),
        ):
            with self.subTest(levels=levels):
                rows = tuple(LearningSentence("hsk19", "我学习中文。", "", str(i), "original", level)
                             for i, level in enumerate(levels))
                group = LearningSentenceGroup("我学习中文。", rows)
                self.assertEqual(group.beginner_preference, expected)

    def test_script_duplicates_keep_intact_translated_record_and_all_source_evidence(self):
        teaching = LearningSentence("hsk19", "我学习中文。", "", "textbook:1", "A：我学习中文。", "4")
        annotated = LearningSentence("hsk-annotated", "我學習中文。", "I study Chinese.",
                                     "csv:2", "我學習中文。", "2", "tatoeba")
        groups = group_learning_sentences((teaching, annotated), BeginnerFormContext((), frozenset()))
        self.assertEqual(len(groups), 1)
        group = groups[0]
        self.assertEqual(group.representative, annotated)
        self.assertEqual(set(group.records), {teaching, annotated})
        self.assertEqual(group.source_label(), "HSK annotated L2 · Tatoeba · HSK teaching L4")
        self.assertEqual(group.source_label(prefix="Tatoeba"), "Tatoeba · HSK annotated L2 · HSK teaching L4")

    def test_punctuation_and_wording_differences_are_not_duplicates(self):
        row = LearningSentence("cft", "我学习中文。", "", "story:1", "original")
        rows = (row, replace(row, text="我学习中文？"), replace(row, text="我每天学习中文。"))
        groups = group_learning_sentences(rows, BeginnerFormContext((), frozenset()))
        self.assertEqual(len(groups), 3)
        self.assertEqual(tuple(group.representative for group in groups), rows)


if __name__ == "__main__":
    unittest.main()
