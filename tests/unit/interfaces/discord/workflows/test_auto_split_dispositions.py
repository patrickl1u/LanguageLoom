from __future__ import annotations

import unittest

from anki_builder_app.content.auto_split.models import AutoSplitReasonCode
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitSenseDisposition,
    AutoSplitSenseDispositionEntry,
    require_resolved_auto_split_dispositions,
    require_unique_auto_split_examples,
)
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitReviewProvenance,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveExampleCandidate,
    SelectiveSenseOption,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    DiscordAutoSplitReview,
)
from anki_builder_app.interfaces.discord.presentation.budget import (
    TARGET_TOTAL_EMBED_CHARS,
    payload_embed_char_count,
)
from anki_builder_app.interfaces.discord.workflows.auto_split_dispositions import (
    AutoSplitExampleReplacementMenu,
    AutoSplitDispositionCounts,
    auto_split_abstention_message,
    auto_split_confirmation_payload,
    auto_split_disposition_review_payload,
    auto_split_example_replacement_payload,
    auto_split_review_cta_label,
    first_unresolved_auto_split_index,
    next_unresolved_auto_split_index,
    replacement_auto_split_example_candidates,
)


class AutoSplitDispositionPresentationTests(unittest.TestCase):
    def test_script_modes_preserve_review_source_and_decisions(self) -> None:
        from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter
        candidate = _candidate("original:學習", "我喜歡學習。")
        review = _review(recommended_example_id=candidate.option_id)
        preview = _preview()
        for mode, sentence in (("both", "我喜歡學習。"), ("simplified", "我喜欢学习。"), ("traditional", "我喜歡學習。")):
            display = ChineseDisplayFormatter(mode, "zh")
            payload = display.payload(auto_split_confirmation_payload(
                preview, review, index=0, rebuild=False,
                selected_examples={"sense": candidate}, selected_pronunciations={"sense": "term"},
                display=display,
            ))
            self.assertIn(sentence, "\n".join(field.value for field in payload.embeds[0].fields))
            self.assertLessEqual(payload_embed_char_count(payload), TARGET_TOTAL_EMBED_CHARS)
        self.assertEqual(candidate.text, "我喜歡學習。")
        self.assertEqual(candidate.option_id, "original:學習")
        self.assertEqual(review.dispositions[0].disposition, AutoSplitSenseDisposition.ACTIVE)

    def test_replacement_candidates_keep_the_current_choice_when_truncated(
        self,
    ) -> None:
        current = _candidate("current", "current sentence")
        candidates = (
            *(
                _candidate(f"candidate-{index}", f"sentence {index}")
                for index in range(30)
            ),
            current,
        )

        visible = replacement_auto_split_example_candidates(candidates, current)

        self.assertEqual(len(visible), 25)
        self.assertEqual(visible[0], current)
        self.assertEqual(
            tuple(candidate.option_id for candidate in visible[1:]),
            tuple(f"candidate-{index}" for index in range(24)),
        )

    def test_review_navigation_starts_at_first_unresolved_and_wraps_forward(
        self,
    ) -> None:
        dispositions = (
            AutoSplitSenseDispositionEntry(
                "one",
                AutoSplitSenseDisposition.NEEDS_REVIEW,
                AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
            ),
            AutoSplitSenseDispositionEntry(
                "two",
                AutoSplitSenseDisposition.ACTIVE,
            ),
            AutoSplitSenseDispositionEntry(
                "three",
                AutoSplitSenseDisposition.NEEDS_REVIEW,
                AutoSplitReasonCode.POS_REJECTED,
            ),
        )

        self.assertEqual(first_unresolved_auto_split_index(dispositions), 0)
        self.assertEqual(
            next_unresolved_auto_split_index(dispositions, current_index=0),
            2,
        )
        self.assertEqual(
            next_unresolved_auto_split_index(dispositions, current_index=2),
            0,
        )

    def test_resolved_review_stays_on_the_current_sense(self) -> None:
        dispositions = (
            AutoSplitSenseDispositionEntry(
                "one",
                AutoSplitSenseDisposition.ACTIVE,
            ),
            AutoSplitSenseDispositionEntry(
                "two",
                AutoSplitSenseDisposition.SUSPEND,
                AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
            ),
        )

        self.assertEqual(first_unresolved_auto_split_index(dispositions), 0)
        self.assertEqual(
            next_unresolved_auto_split_index(dispositions, current_index=1),
            1,
        )

    def test_review_cta_names_each_safe_transition_state(self) -> None:
        self.assertEqual(
            auto_split_review_cta_label(AutoSplitDispositionCounts(1, 1, 0, 0)),
            "Resolve 1 Sense First",
        )
        self.assertEqual(
            auto_split_review_cta_label(AutoSplitDispositionCounts(0, 2, 0, 0)),
            "Resolve 2 Senses First",
        )
        self.assertEqual(
            auto_split_review_cta_label(AutoSplitDispositionCounts(0, 0, 0, 2)),
            "Keep a Sense to Continue",
        )
        self.assertEqual(
            auto_split_review_cta_label(AutoSplitDispositionCounts(1, 0, 1, 0)),
            "Review cards",
        )

    def test_human_fallbacks_cannot_reuse_a_sibling_sentence(self) -> None:
        def candidate(option_id: str, text: str) -> SelectiveExampleCandidate:
            return SelectiveExampleCandidate(
                option_id,
                text,
                "",
                "UNPC",
                "auto-split",
                "corpus",
                "UNPC",
            )

        examples = {
            "one": candidate("one:candidate", "\u5171\u7528\u7684\u4f8b\u53e5\u3002"),
            "two": candidate("two:candidate", " \u5171\u7528\u7684\u4f8b\u53e5\u3002 "),
        }

        with self.assertRaisesRegex(ValueError, "reuse a sibling sentence"):
            require_unique_auto_split_examples(examples)

    def test_unresolved_sense_cannot_cross_the_persistence_boundary(self) -> None:
        unresolved = (
            AutoSplitSenseDispositionEntry(
                "sense",
                AutoSplitSenseDisposition.NEEDS_REVIEW,
                AutoSplitReasonCode.REVIEWED_CANDIDATES_EXHAUSTED,
            ),
        )

        with self.assertRaisesRegex(ValueError, "unresolved"):
            require_resolved_auto_split_dispositions(unresolved)

    def test_exhausted_review_candidates_have_explicit_feedback(self) -> None:
        self.assertEqual(
            auto_split_abstention_message(
                AutoSplitReasonCode.REVIEWED_CANDIDATES_EXHAUSTED
            ),
            "No reviewed candidate could be confirmed for this sense.",
        )

    def test_unreviewed_ranked_fallback_has_explicit_feedback(self) -> None:
        self.assertEqual(
            auto_split_abstention_message(AutoSplitReasonCode.MANUAL_REVIEW_REQUIRED),
            (
                "This ranked fallback passed structural checks but was not sent "
                "through automatic semantic review."
            ),
        )

    def test_manual_override_is_explicit_in_review_and_confirmation(self) -> None:
        preview = _preview()
        current = _candidate(
            "sense:replacement",
            "manually chosen sentence",
            translation="manual translation",
            source="OpenSubtitles",
        )
        review = _review(
            recommended_example_id="sense:recommended",
            manually_overridden=True,
        )

        disposition = auto_split_disposition_review_payload(
            preview,
            review,
            index=0,
            selected_examples={"sense": current},
        )
        disposition_fields = {
            field.name: field.value for field in disposition.embeds[0].fields
        }
        confirmation = auto_split_confirmation_payload(
            preview,
            review,
            index=0,
            rebuild=False,
            selected_examples={"sense": current},
            selected_pronunciations={"sense": "term"},
        )
        confirmation_fields = {
            field.name: field.value for field in confirmation.embeds[0].fields
        }

        self.assertEqual(
            disposition_fields["Manual example"],
            "manually chosen sentence",
        )
        self.assertIn("manually selected", disposition_fields["Current outcome"])
        self.assertIn("Change Example", disposition_fields["Current outcome"])
        self.assertNotIn("Reviewed example", disposition_fields)
        self.assertIn("manually selected", confirmation_fields["Outcome"])
        self.assertIn("did not confirm", confirmation_fields["Outcome"])

    def test_unchanged_recommendation_remains_auto_split_confirmed(self) -> None:
        preview = _preview()
        current = _candidate("sense:recommended", "reviewed sentence")
        review = _review(recommended_example_id=current.option_id)

        disposition = auto_split_disposition_review_payload(
            preview,
            review,
            index=0,
            selected_examples={"sense": current},
        )
        disposition_fields = {
            field.name: field.value for field in disposition.embeds[0].fields
        }
        confirmation = auto_split_confirmation_payload(
            preview,
            review,
            index=0,
            rebuild=False,
            selected_examples={"sense": current},
            selected_pronunciations={"sense": "term"},
        )
        confirmation_fields = {
            field.name: field.value for field in confirmation.embeds[0].fields
        }

        self.assertEqual(disposition_fields["Reviewed example"], "reviewed sentence")
        self.assertEqual(disposition_fields["Source"], "UNPC")
        self.assertEqual(disposition_fields["ExampleSource"], "corpus")
        self.assertIn("Auto-Split confirmed", disposition_fields["Current outcome"])
        self.assertIn("Auto-Split-confirmed", confirmation_fields["Outcome"])

    def test_confirmation_prefers_dataset_flag_over_generic_source(self) -> None:
        current = SelectiveExampleCandidate(
            "sense:recommended",
            "reviewed sentence",
            "translation",
            "corpus",
            "selective-add",
            "corpus",
            "UNPC",
        )
        confirmation = auto_split_confirmation_payload(
            _preview(),
            _review(recommended_example_id=current.option_id),
            index=0,
            rebuild=False,
            selected_examples={"sense": current},
            selected_pronunciations={"sense": "term"},
        )
        fields = {field.name: field.value for field in confirmation.embeds[0].fields}

        self.assertEqual(fields["Source"], "UNPC")
        self.assertEqual(fields["ExampleSource"], "corpus")

    def test_confirmation_preserves_non_corpus_source_display(self) -> None:
        current = SelectiveExampleCandidate(
            "sense:recommended",
            "reviewed sentence",
            "translation",
            "Tatoeba",
            "tatoeba",
            "tatoeba",
            "",
        )

        confirmation = auto_split_confirmation_payload(
            _preview(),
            _review(recommended_example_id=current.option_id),
            index=0,
            rebuild=False,
            selected_examples={"sense": current},
            selected_pronunciations={"sense": "term"},
        )
        disposition = auto_split_disposition_review_payload(
            _preview(),
            _review(recommended_example_id=current.option_id),
            index=0,
            selected_examples={"sense": current},
        )
        fields = {field.name: field.value for field in confirmation.embeds[0].fields}
        disposition_fields = {
            field.name: field.value for field in disposition.embeds[0].fields
        }

        self.assertEqual(fields["Source"], "Tatoeba")
        self.assertNotIn("ExampleSource", fields)
        self.assertEqual(disposition_fields["Source"], "Tatoeba")
        self.assertNotIn("ExampleSource", disposition_fields)

    def test_replacement_payload_is_bounded_and_preserves_review_context(
        self,
    ) -> None:
        preview = _preview(definition="definition " + "D" * 2_000)
        current = _candidate(
            "sense:recommended",
            "current sentence " + "C" * 2_000,
            translation="current translation " + "T" * 2_000,
            source="UNPC",
        )
        alternatives = tuple(
            _candidate(
                f"sense:alternative:{index}",
                f"alternative {index} " + "S" * 2_000,
                translation=f"translation {index} " + "R" * 2_000,
                source=f"Corpus {index}",
            )
            for index in range(1, 13)
        )

        payload = auto_split_example_replacement_payload(
            preview,
            _review(recommended_example_id=current.option_id),
            option_id="sense",
            current_example=current,
            candidates=(current, *alternatives),
        )
        fields = {field.name: field.value for field in payload.embeds[0].fields}

        self.assertIn("Any replacement is a manual choice", payload.content)
        self.assertIn("Choose a numbered replacement", payload.content)
        self.assertIn("Only this sense's example will change", payload.content)
        self.assertIn("all other sense outcomes and examples", payload.content)
        self.assertIn("Nothing has been saved yet", payload.content)
        self.assertIn("Sentence: current sentence", fields["Current example"])
        self.assertIn("Translation: current translation", fields["Current example"])
        self.assertIn("Source: UNPC", fields["Current example"])
        self.assertIn("ExampleSource: corpus", fields["Current example"])
        self.assertIn("Sentence: alternative 1", fields["Alternative 1"])
        self.assertIn("Translation:", fields["Alternative 1"])
        self.assertIn("Source: Corpus 1", fields["Alternative 1"])
        self.assertIn("ExampleSource: corpus", fields["Alternative 1"])
        self.assertLessEqual(
            payload_embed_char_count(payload),
            TARGET_TOTAL_EMBED_CHARS,
        )

    def test_replacement_payload_refuses_a_non_active_sense(self) -> None:
        current = _candidate("sense:current", "current")

        with self.assertRaisesRegex(ValueError, "requires an active sense"):
            auto_split_example_replacement_payload(
                _preview(),
                _review(
                    recommended_example_id="",
                    disposition=AutoSplitSenseDisposition.SUSPEND,
                ),
                option_id="sense",
                current_example=current,
                candidates=(current,),
            )

    def test_replacement_menu_marks_the_current_choice(self) -> None:
        current = _candidate("sense:current", "current", source="UNPC")
        alternative = _candidate(
            "sense:alternative",
            "alternative",
            translation="translation",
            source="Tatoeba",
        )

        async def on_select(_interaction: object, _example_id: str) -> None:
            raise AssertionError("callback should not run during construction")

        menu = AutoSplitExampleReplacementMenu(
            (current, alternative),
            selected_example=current,
            recommended_example_id=current.option_id,
            on_select=on_select,
        )

        self.assertEqual(menu.placeholder, "Choose a replacement example...")
        self.assertTrue(menu.options[0].default)
        self.assertFalse(menu.options[1].default)
        self.assertEqual(menu.options[0].label, "Current (Auto-Split) — current")
        self.assertEqual(menu.options[1].label, "1. alternative")
        self.assertEqual(
            menu.options[1].description,
            "translation | Source: Tatoeba",
        )

        reopened = AutoSplitExampleReplacementMenu(
            (current, alternative),
            selected_example=alternative,
            recommended_example_id=current.option_id,
            on_select=on_select,
        )
        self.assertEqual(
            reopened.options[0].label,
            "1. Auto-Split original — current",
        )
        self.assertEqual(
            reopened.options[1].label,
            "Current (manual) — alternative",
        )

    def test_replacement_menu_requires_the_current_choice_in_candidates(
        self,
    ) -> None:
        current = _candidate("sense:current", "current")
        alternative = _candidate("sense:alternative", "alternative")

        async def on_select(_interaction: object, _example_id: str) -> None:
            raise AssertionError("callback should not run during construction")

        with self.assertRaisesRegex(ValueError, "include the current example"):
            AutoSplitExampleReplacementMenu(
                (alternative,),
                selected_example=current,
                recommended_example_id=current.option_id,
                on_select=on_select,
            )


class AutoSplitExampleReplacementMenuTests(unittest.IsolatedAsyncioTestCase):
    async def test_replacement_menu_passes_the_selected_candidate_id(self) -> None:
        current = _candidate("sense:current", "current")
        alternative = _candidate("sense:alternative", "alternative")
        calls: list[tuple[object, str]] = []

        async def on_select(interaction: object, example_id: str) -> None:
            calls.append((interaction, example_id))

        menu = AutoSplitExampleReplacementMenu(
            (current, alternative),
            selected_example=current,
            recommended_example_id=current.option_id,
            on_select=on_select,
        )
        interaction = object()
        menu._values = [alternative.option_id]

        await menu.callback(interaction)

        self.assertEqual(calls, [(interaction, alternative.option_id)])


def _candidate(
    candidate_id: str,
    text: str,
    *,
    translation: str = "",
    source: str = "UNPC",
) -> SelectiveExampleCandidate:
    return SelectiveExampleCandidate(
        candidate_id,
        text,
        translation,
        source,
        "corpus",
        "corpus",
        source,
    )


def _review(
    *,
    recommended_example_id: str,
    manually_overridden: bool = False,
    disposition: AutoSplitSenseDisposition = AutoSplitSenseDisposition.ACTIVE,
) -> DiscordAutoSplitReview:
    recommended_option_ids = ("sense",) if recommended_example_id else ()
    recommended_example_ids = (
        (("sense", recommended_example_id),) if recommended_example_id else ()
    )
    return DiscordAutoSplitReview(
        revision=1,
        provenance=AutoSplitReviewProvenance(
            "policy",
            "model",
            "digest",
            "analyzer",
            "artifact",
            "corpus",
            len(recommended_option_ids),
            0 if recommended_option_ids else 1,
        ),
        recommended_option_ids=recommended_option_ids,
        recommended_example_ids=recommended_example_ids,
        dispositions=(
            AutoSplitSenseDispositionEntry(
                "sense",
                disposition,
                (
                    None
                    if disposition is AutoSplitSenseDisposition.ACTIVE
                    else AutoSplitReasonCode.NO_CORPUS_CANDIDATE
                ),
            ),
        ),
        manually_overridden_option_ids=(("sense",) if manually_overridden else ()),
    )


def _preview(*, definition: str = "meaning") -> SelectiveAddPreview:
    option = SelectiveSenseOption(
        "sense",
        0,
        1,
        "noun",
        "Noun",
        definition,
        "dictionary",
        "term",
        (),
        "base",
        "base:s1",
    )
    return SelectiveAddPreview(
        "term",
        "term",
        "term",
        "",
        "term",
        (),
        (),
        "term",
        (),
        (),
        "",
        (option,),
    )


if __name__ == "__main__":
    unittest.main()
