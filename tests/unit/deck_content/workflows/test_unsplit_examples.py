"""Automatic draft defaults retain ranked candidates and explicit choices."""

import unittest
from dataclasses import replace

from anki_builder_app.deck_content.workflows.selective_add_models import (
    custom_selective_example_candidate,
)
from anki_builder_app.deck_content.workflows.unsplit_examples import (
    UnsplitExampleSelection, UnsplitExampleTarget,
)


class RankedDefaultsTests(unittest.TestCase):
    def test_ranked_defaults_preserve_choices_and_focus_first_missing_card(self):
        targets = tuple(UnsplitExampleTarget(i, str(i), "Verb", ("definition",)) for i in range(3))
        best = custom_selective_example_candidate("best", "她走進房間。")
        alternative = custom_selective_example_candidate("other", "他走進房間。")
        blank = replace(best, text="  ")
        draft = UnsplitExampleSelection(
            targets, (("0", (blank, best, alternative)), ("1", ()), ("2", (best, alternative))),
            chosen=(("2", alternative),),
        )
        suggested = draft.with_ranked_defaults()
        self.assertEqual(dict(suggested.chosen), {"0": best, "2": alternative})
        self.assertEqual(suggested.index, 1)
        self.assertFalse(suggested.complete)
        self.assertEqual(suggested.groups, draft.groups)
        self.assertEqual(suggested.with_ranked_defaults(), suggested)
        completed = suggested.with_candidates((alternative,)).choose(alternative.option_id)
        self.assertTrue(completed.complete)
        self.assertEqual(completed.with_ranked_defaults(), completed)
