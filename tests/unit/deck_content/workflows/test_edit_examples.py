"""Tests for edit-card example source orchestration."""

from __future__ import annotations

import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleCandidate, CorpusExampleLookupResult, CorpusSourceOption,
)
from anki_builder_app.content.examples import ExampleResult
from anki_builder_app.content.corpora.indexed_examples import (
    EXAMPLE_SOURCE_GENERAL,
)
from anki_builder_app.content.examples.readability import ChineseReadabilityRanker
from anki_builder_app.deck_content.positioning import FrequencyLookupResult
from anki_builder_app.deck_content.workflows.edit_examples import (
    EXAMPLE_SOURCE_ALL,
    EXAMPLE_SOURCE_LLM,
    EXAMPLE_SOURCE_TATOEBA,
    DefaultEditExampleProvider,
    EditExampleCandidate,
    EditExamplePicker,
    EditExampleSourceResult,
    _add_example_result,
)


class EditExampleProviderTests(unittest.TestCase):
    def test_beginner_explicit_source_limits_and_expired_readability_budget(self) -> None:
        for source_filter in ("general", "tatoeba"):
            with self.subTest(source_filter=source_filter):
                clock = [100.0]
                corpus, registry, tatoeba, frequencies = (Mock() for _ in range(4))
                registry.source_ids_for_edit_filter.return_value = frozenset({"general"}) if source_filter == "general" else frozenset()

                def lookup(query, clock=clock):
                    clock[0] = query.deadline_monotonic
                    return CorpusExampleLookupResult(tuple(
                        CorpusExampleCandidate(
                            text=f"這是第{index}句例句。", translation="", source="UNPC", source_id="general",
                            lookup_term="句", example_source="corpus", example_flag="UNPC",
                            source_type="sqlite_index", latency_class="sync",
                        ) for index in range(8)
                    ), ())

                # The fake providers consume the budget; ranking must not start
                # a fresh frequency timeout once either source has finished.
                def find(*, term, clock=clock, **kwargs):
                    clock[0] = 200.0
                    return ExampleResult(f"這是第{term}句例句。", "", "tatoeba")

                corpus.lookup.side_effect = lookup
                tatoeba.find.side_effect = find
                provider = DefaultEditExampleProvider(
                    corpus, registry, tatoeba, difficulty="beginner",
                    readability_ranker=ChineseReadabilityRanker(frequencies),
                )
                with patch("time.monotonic", side_effect=lambda clock=clock: clock[0]):
                    results = provider.fetch(
                        primary="句", secondary="", part_of_speech="Noun",
                        pronunciation="jù", definition="sentence", definition_source="dictionary",
                        source_filter=source_filter, example_terms=[str(i) for i in range(8)],
                        language_pack=Mock(), sense_fallback_provider=Mock(),
                    )
                self.assertEqual(len(results), 7)
                self.assertTrue(all(r.source_filter == source_filter for r in results))
                frequencies.frequencies.assert_not_called()
                if source_filter == "general":
                    tatoeba.find.assert_not_called()
                else:
                    corpus.lookup.assert_not_called()

    def test_beginner_picker_keeps_full_choices_with_optional_tatoeba(self) -> None:
        base = CorpusExampleCandidate(
            text="", translation="", source="UNPC", source_id="general",
            lookup_term="包容", example_source="corpus", example_flag="UNPC",
            source_type="sqlite_index", latency_class="sync",
        )
        corpus_examples = tuple(replace(base, text=f"媽媽很包容孩子在第{index}次練習時犯下的錯誤。") for index in range(8))
        first = ExampleResult("媽媽很包容我。", "", "tatoeba")
        second = ExampleResult("爸爸很包容我。", "", "tatoeba")
        duplicate = ExampleResult(corpus_examples[0].text, "", "tatoeba")
        cases = (
            ((None, None), 0), ((first, None), 1), ((first, second), 2),
            ((first, first), 1), ((duplicate, None), 0),
            ((RuntimeError("offline"), RuntimeError("offline")), 0),
        )
        for responses, tatoeba_count in cases:
            with self.subTest(responses=responses):
                corpus, registry, tatoeba, generated, frequencies = (Mock() for _ in range(5))
                corpus.lookup.return_value = CorpusExampleLookupResult(corpus_examples, ())
                registry.source_ids_for_edit_filter.return_value = frozenset({"general"})
                tatoeba.find.side_effect = responses
                frequencies.frequencies.return_value = FrequencyLookupResult({})
                provider = DefaultEditExampleProvider(
                    corpus, registry, tatoeba, difficulty="beginner",
                    readability_ranker=ChineseReadabilityRanker(frequencies),
                )
                results = provider.fetch(
                    primary="包容", secondary="包容", part_of_speech="Verb",
                    pronunciation="bāoróng", definition="acceptance",
                    definition_source="dictionary", source_filter=EXAMPLE_SOURCE_ALL,
                    example_terms=["包容"], language_pack=Mock(),
                    sense_fallback_provider=generated,
                )
                self.assertEqual(len(results), 7)
                self.assertEqual(len({r.text for r in results}), 7)
                self.assertEqual(sum(r.source_filter == "tatoeba" for r in results), tatoeba_count)
                self.assertTrue(all(r.example_flag == "UNPC" and r.translation == "" for r in results if r.source_filter == "general"))
                self.assertEqual(corpus.lookup.call_args.args[0].max_results, 20)
                frequencies.frequencies.assert_called_once()
                self.assertLessEqual(
                    frequencies.frequencies.call_args.kwargs["deadline_monotonic"],
                    corpus.lookup.call_args.args[0].deadline_monotonic,
                )
                generated.generate_examples.assert_not_called()

    def test_source_options_and_labels_use_registry_policy(self) -> None:
        registry = Mock()
        registry.edit_source_options.return_value = (
            CorpusSourceOption("general", "General"),
        )
        registry.source_label.return_value = "Registry label"
        provider = DefaultEditExampleProvider(Mock(), registry, Mock())

        options = provider.source_options()

        self.assertEqual(
            [(option.source_id, option.label) for option in options],
            [("general", "General"), (EXAMPLE_SOURCE_TATOEBA, "Tatoeba"), (EXAMPLE_SOURCE_LLM, "LLM")],
        )
        self.assertEqual(provider.source_label(EXAMPLE_SOURCE_TATOEBA), "Tatoeba")
        self.assertEqual(provider.source_label(EXAMPLE_SOURCE_LLM), "LLM")
        self.assertEqual(provider.source_label("general"), "Registry label")
        registry.source_label.assert_called_once_with("general", all_filter=EXAMPLE_SOURCE_ALL)

    def test_fetch_derives_terms_and_runs_the_configured_source_chain(self) -> None:
        language_pack = Mock()
        language_pack.example_lookup_terms.return_value = ["primary", "secondary"]
        sense_fallback = Mock()
        provider = DefaultEditExampleProvider(Mock(), Mock(), Mock())

        with (
            patch(
                "anki_builder_app.deck_content.workflows.edit_examples._fetch_indexed_corpus_examples"
            ) as fetch_corpus,
            patch(
                "anki_builder_app.deck_content.workflows.edit_examples._fetch_tatoeba_examples"
            ) as fetch_tatoeba,
            patch(
                "anki_builder_app.deck_content.workflows.edit_examples._fetch_unfiltered_tatoeba_examples"
            ) as fetch_unfiltered,
            patch(
                "anki_builder_app.deck_content.workflows.edit_examples._fetch_llm_generated_examples"
            ) as fetch_llm,
        ):
            result = provider.fetch(
                primary="primary",
                secondary="secondary",
                part_of_speech="Noun",
                pronunciation="reading",
                definition="definition",
                definition_source="dictionary",
                source_filter=EXAMPLE_SOURCE_ALL,
                example_terms=[],
                language_pack=language_pack,
                sense_fallback_provider=sense_fallback,
            )

        self.assertEqual(result, ())
        language_pack.example_lookup_terms.assert_called_once_with(
            "primary", "secondary", "primary"
        )
        fetch_corpus.assert_called_once()
        fetch_tatoeba.assert_called_once()
        fetch_unfiltered.assert_called_once()
        fetch_llm.assert_called_once()

    def test_fetch_stops_when_corpus_fills_the_result_limit(self) -> None:
        provider = DefaultEditExampleProvider(Mock(), Mock(), Mock())

        def fill_results(_terms, _pos, results, *_args, **_kwargs) -> None:
            results.extend(_candidate(str(index)) for index in range(7))

        with (
            patch(
                "anki_builder_app.deck_content.workflows.edit_examples._fetch_indexed_corpus_examples",
                side_effect=fill_results,
            ),
            patch(
                "anki_builder_app.deck_content.workflows.edit_examples._fetch_tatoeba_examples"
            ) as fetch_tatoeba,
        ):
            result = provider.fetch(
                primary="primary",
                secondary="secondary",
                part_of_speech="Noun",
                pronunciation="reading",
                definition="definition",
                definition_source="dictionary",
                source_filter=EXAMPLE_SOURCE_ALL,
                example_terms=["primary"],
                language_pack=Mock(),
                sense_fallback_provider=Mock(),
            )

        self.assertEqual(len(result), 7)
        fetch_tatoeba.assert_not_called()

    def test_picker_derives_cached_sources_without_mutating_previous_state(self) -> None:
        general = _candidate("general", source_filter=EXAMPLE_SOURCE_GENERAL)
        tatoeba = _candidate("tatoeba", source_filter=EXAMPLE_SOURCE_TATOEBA)
        picker = EditExamplePicker(
            selected_source=EXAMPLE_SOURCE_ALL,
            source_results=(
                EditExampleSourceResult(EXAMPLE_SOURCE_ALL, (general, tatoeba)),
            ),
        )

        self.assertEqual(picker.candidates, (general, tatoeba))
        self.assertEqual(picker.cached_candidates(EXAMPLE_SOURCE_GENERAL), (general,))
        self.assertIsNone(picker.cached_candidates(EXAMPLE_SOURCE_LLM))

        selected = picker.with_source(
            EXAMPLE_SOURCE_GENERAL,
            picker.cached_candidates(EXAMPLE_SOURCE_GENERAL) or (),
        )
        empty = selected.with_source(EXAMPLE_SOURCE_LLM, ())

        self.assertEqual(picker.selected_source, EXAMPLE_SOURCE_ALL)
        self.assertEqual(selected.selected_source, EXAMPLE_SOURCE_GENERAL)
        self.assertIs(selected.candidate_at(0), general)
        self.assertEqual(empty.cached_candidates(EXAMPLE_SOURCE_LLM), ())
        for index in (-1, 1):
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "out of range"):
                selected.candidate_at(index)

    def test_picker_and_candidate_reject_invalid_aggregate_state(self) -> None:
        with self.assertRaisesRegex(ValueError, "text cannot be empty"):
            _candidate(" ")
        with self.assertRaisesRegex(ValueError, "source filter cannot be empty"):
            _candidate("text", source_filter=" ")
        with self.assertRaisesRegex(ValueError, "selected example source"):
            EditExamplePicker("", ())
        with self.assertRaisesRegex(ValueError, "must have a cached result"):
            EditExamplePicker(EXAMPLE_SOURCE_ALL, ())
        duplicate = EditExampleSourceResult(EXAMPLE_SOURCE_ALL, ())
        with self.assertRaisesRegex(ValueError, "must be unique"):
            EditExamplePicker(EXAMPLE_SOURCE_ALL, (duplicate, duplicate))

    def test_picker_models_canonicalize_external_sequences_and_identifiers(self) -> None:
        candidate = _candidate("  sentence  ", source_filter=" general ")
        source_result = EditExampleSourceResult(" general ", (candidate,))
        picker = EditExamplePicker(" general ", (source_result,))

        self.assertEqual(candidate.text, "sentence")
        self.assertEqual(candidate.source_filter, EXAMPLE_SOURCE_GENERAL)
        self.assertEqual(source_result.candidates, (candidate,))
        self.assertEqual(picker.selected_source, EXAMPLE_SOURCE_GENERAL)
        self.assertEqual(picker.source_results, (source_result,))
        replaced = picker.with_source(" general ", (candidate,))
        self.assertEqual(replaced.source_results, (source_result,))
        self.assertEqual(
            picker.cached_candidates(" general "),
            (candidate,),
        )
        with self.assertRaisesRegex(ValueError, "source filter cannot be empty"):
            picker.cached_candidates(" ")

    def test_add_example_result_normalizes_metadata_and_deduplicates(self) -> None:
        results: list[EditExampleCandidate] = []
        seen: set[str] = set()

        _add_example_result(
            results,
            seen,
            " generated ",
            "translation",
            "LLM",
            EXAMPLE_SOURCE_LLM,
            example_source="LLM",
            example_flag="AI",
        )
        _add_example_result(
            results,
            seen,
            "generated",
            "duplicate",
            "other",
            EXAMPLE_SOURCE_ALL,
        )
        _add_example_result(
            results,
            seen,
            "corpus",
            "",
            "opus:MultiUN",
            EXAMPLE_SOURCE_GENERAL,
        )
        _add_example_result(
            results,
            seen,
            "tatoeba",
            "",
            "tatoeba (unfiltered)",
            EXAMPLE_SOURCE_TATOEBA,
        )
        _add_example_result(
            results,
            seen,
            "news",
            "",
            "News-Commentary11",
            EXAMPLE_SOURCE_GENERAL,
        )
        _add_example_result(
            results,
            seen,
            "subtitle",
            "",
            "OpenSubtitles",
            EXAMPLE_SOURCE_GENERAL,
        )

        self.assertEqual(len(results), 5)
        self.assertEqual(
            (results[0].example_source, results[0].example_flag),
            ("LLM", "AI"),
        )
        self.assertEqual(
            (results[1].example_source, results[1].example_flag),
            ("corpus", "MultiUN"),
        )
        self.assertEqual(
            (results[2].example_source, results[2].example_flag),
            ("tatoeba", "unfiltered"),
        )
        self.assertEqual(
            (results[3].example_source, results[3].example_flag),
            ("corpus", "NewsComm"),
        )
        self.assertEqual(
            (results[4].example_source, results[4].example_flag),
            ("corpus", "OpenSub"),
        )


def _candidate(
    text: str,
    *,
    source_filter: str = EXAMPLE_SOURCE_ALL,
) -> EditExampleCandidate:
    return EditExampleCandidate(
        text=text,
        translation="",
        source="source",
        source_filter=source_filter,
        example_source="corpus",
        example_flag="SRC",
    )


if __name__ == "__main__":
    unittest.main()
