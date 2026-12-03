"""Chinese profile difficulty in the selective sense example picker."""

from __future__ import annotations

from anki_builder_app.content.examples.beginner_tatoeba import BeginnerCandidateResult
from anki_builder_app.content.examples.beginner_forms import BeginnerFormPolicy
from tests.helpers.beginner_forms import FormDictionaryFixture
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.content.corpora.example_retrieval import (
    LATENCY_SYNC,
    CorpusExampleCandidate,
    CorpusExampleLookupResult,
)
from anki_builder_app.content.examples.beginner import ChineseBeginnerExampleRanker, INITIAL_BEGINNER_POLICY
from anki_builder_app.content.examples.providers import ExampleResult
from anki_builder_app.languages.chinese.script import to_simplified
from anki_builder_app.deck_content.positioning import FrequencyLookupResult
from anki_builder_app.deck_content.workflows.selective_add_examples import (
    SelectiveSenseExampleWorkflow,
)
from tests.helpers.selective_add_views import OPTION_ID, selective_preview


class SelectiveSenseExampleDifficultyTests(unittest.TestCase):
    def test_beginner_ranks_full_window_once_then_caps_tatoeba_and_preserves_records(self):
        preview = replace(selective_preview(), term="公园", primary="公園", secondary="公园")
        corpus = Mock()
        duplicate = CorpusExampleCandidate(
            text="我在公园散步。", translation="", source="Wiki", source_id="zhwiki",
            lookup_term="公园", example_source="corpus", example_flag="Wiki",
            source_type="sqlite_index", latency_class=LATENCY_SYNC,
        )
        corpus.lookup.return_value = CorpusExampleLookupResult((duplicate,), ())
        registry = Mock()
        registry.source_ids_for_edit_filter.return_value = frozenset({"zhwiki"})
        standard = Mock()
        standard.find.return_value = ExampleResult("我去公园。", "", "tatoeba", "I go to the park.")
        beginner = Mock()
        beginner.find_candidates.return_value = BeginnerCandidateResult((
            standard.find.return_value,
            ExampleResult("我喜欢公园。", "", "tatoeba", "I like the park."),
            ExampleResult("今天我去公园。", "", "tatoeba", "I go to the park today."),
            ExampleResult("我在公園散步。", "", "tatoeba", "I take a walk in the park."),
        ), "complete")
        pack = Mock(pack_id="chinese")
        pack.example_lookup_terms.return_value = ["公园", "公園"]
        frequencies = Mock()
        frequencies.frequencies.return_value = FrequencyLookupResult(
            {word: 10000 for word in ("我", "在", "去", "喜欢", "今天", "散步")}, "",
        )
        ranker = Mock(wraps=ChineseBeginnerExampleRanker(frequencies, to_simplified, INITIAL_BEGINNER_POLICY))
        workflow = SelectiveSenseExampleWorkflow(
            pack, corpus, registry, standard, Mock(), beginner,
            difficulty="beginner", beginner_ranker=ranker,
            beginner_forms=BeginnerFormPolicy(FormDictionaryFixture()),
        )
        choices = workflow.fetch_examples(preview, (OPTION_ID,))[OPTION_ID]
        self.assertEqual(len(choices), 3)
        self.assertEqual(choices[0].text, "我在公園散步。")
        self.assertEqual(choices[0].translation, "I take a walk in the park.")
        self.assertEqual(choices[0].example_source, "tatoeba")
        ranker.rank.assert_called_once()
        self.assertEqual(len(ranker.rank.call_args.args[0]), 4)
        beginner.find_candidates.assert_called_once()
        standard.find.assert_not_called()
        # Neither Advanced nor Japanese invokes the Beginner candidate port.
        for language, difficulty in (("chinese", "advanced"), ("japanese", "beginner")):
            pack.pack_id = language
            beginner.reset_mock()
            ranker.reset_mock()
            control = replace(workflow, difficulty=difficulty)
            selected = control.fetch_examples(preview, (OPTION_ID,))[OPTION_ID]
            self.assertEqual([row.text for row in selected], [duplicate.text, "我去公园。"])
            beginner.find_candidates.assert_not_called()
            ranker.rank.assert_not_called()

    def test_beginner_duplicate_uses_original_translated_candidate(self) -> None:
        preview = replace(
            selective_preview(), term="喝水", primary="喝水", secondary="喝水"
        )
        corpus_candidate = CorpusExampleCandidate(
            text="我每天喝水。", translation="", source="Wiki", source_id="zhwiki",
            lookup_term="喝水", example_source="corpus", example_flag="Wiki",
            source_type="sqlite_index", latency_class=LATENCY_SYNC,
        )
        corpus = Mock()
        corpus.lookup.return_value = CorpusExampleLookupResult((corpus_candidate,), ())
        registry = Mock()
        registry.source_ids_for_edit_filter.return_value = frozenset({"zhwiki"})
        tatoeba = Mock()
        tatoeba.find.return_value = SimpleNamespace(
            text="我每天喝水。", translation="I drink water every day.",
            source="tatoeba", flag="",
        )
        pack = Mock()
        pack.pack_id = "chinese"
        pack.example_lookup_terms.return_value = ["喝水"]
        frequencies = Mock()
        frequencies.frequencies.return_value = FrequencyLookupResult({"我": 100}, "")
        workflow = SelectiveSenseExampleWorkflow(
            pack, corpus, registry, tatoeba, Mock(),
            Mock(find_candidates=Mock(return_value=BeginnerCandidateResult((tatoeba.find.return_value,), "complete"))),
            difficulty="beginner",
            beginner_ranker=ChineseBeginnerExampleRanker(
                frequencies, to_simplified, INITIAL_BEGINNER_POLICY
            ),
            beginner_forms=BeginnerFormPolicy(FormDictionaryFixture()),
        )

        beginner = workflow.fetch_examples(preview, (OPTION_ID,))[OPTION_ID]
        self.assertEqual(len(beginner), 1)
        self.assertEqual(beginner[0].translation, "I drink water every day.")
        self.assertEqual(beginner[0].example_source, "tatoeba")

        advanced_workflow = replace(workflow, difficulty="advanced", beginner_ranker=None)
        advanced = advanced_workflow.fetch_examples(preview, (OPTION_ID,))[OPTION_ID]
        self.assertEqual(advanced[0].translation, "")
        self.assertEqual(advanced[0].example_source, "corpus")

    def test_beginner_keeps_a_translated_choice_when_twelve_untranslated_rank_higher(self) -> None:
        preview = replace(
            selective_preview(), term="牙线", primary="牙线", secondary="牙線"
        )
        rows = tuple(
            CorpusExampleCandidate(
                text=f"我每天用牙线清洁牙齿{i}次。",
                translation="",
                source="Wiki",
                source_id="zhwiki",
                lookup_term="牙线",
                example_source="corpus",
                example_flag="Wiki",
                source_type="sqlite_index",
                latency_class=LATENCY_SYNC,
            )
            for i in range(12)
        )
        corpus = Mock()
        corpus.lookup.return_value = CorpusExampleLookupResult(rows, ())
        registry = Mock()
        registry.source_ids_for_edit_filter.return_value = frozenset({"zhwiki"})
        tatoeba = Mock()
        tatoeba.find.return_value = SimpleNamespace(
            text="湯姆和瑪莉每天都用牙線。",
            translation="Tom and Mary floss their teeth every day.",
            source="tatoeba",
            flag="",
        )
        pack = Mock()
        pack.pack_id = "chinese"
        pack.example_lookup_terms.return_value = ["牙线", "牙線"]
        frequencies = Mock()
        frequencies.frequencies.return_value = FrequencyLookupResult(
            {"我": 100_000, "每天": 100_000, "用": 100_000,
             "清洁": 100_000, "牙齿": 100_000, "次": 100_000},
            "",
        )
        workflow = SelectiveSenseExampleWorkflow(
            pack, corpus, registry, tatoeba, Mock(),
            Mock(find_candidates=Mock(return_value=BeginnerCandidateResult((tatoeba.find.return_value,), "complete"))),
            difficulty="beginner",
            beginner_ranker=ChineseBeginnerExampleRanker(
                frequencies, to_simplified, INITIAL_BEGINNER_POLICY
            ),
            beginner_forms=BeginnerFormPolicy(FormDictionaryFixture()),
        )

        choices = workflow.fetch_examples(preview, (OPTION_ID,))[OPTION_ID]

        self.assertEqual(len(choices), 12)
        self.assertEqual(choices[-1].text, "湯姆和瑪莉每天都用牙線。")
        self.assertEqual(sum(bool(x.translation) for x in choices), 1)
        self.assertEqual(choices[-1].example_source, "tatoeba")

        advanced = replace(workflow, difficulty="advanced", beginner_ranker=None)
        advanced_choices = advanced.fetch_examples(preview, (OPTION_ID,))[OPTION_ID]
        self.assertEqual(len(advanced_choices), 12)
        self.assertTrue(all(not x.translation for x in advanced_choices))

    def test_beginner_reranks_valid_candidates_and_labels_harder_fallback(self) -> None:
        preview = replace(
            selective_preview(), term="包容", primary="包容", secondary="包容"
        )
        hard = CorpusExampleCandidate(
            text="他雖然一直強調包容的重要性，卻始終無法接受那些與自己不同的意見。", translation="", source="UNPC", source_id="general",
            lookup_term="包容", example_source="corpus", example_flag="UNPC",
            source_type="sqlite_index", latency_class=LATENCY_SYNC,
        )
        easier = replace(hard, text="媽媽很包容孩子的錯誤。")
        corpus = Mock()
        corpus.lookup.return_value = CorpusExampleLookupResult((hard, easier), ())
        source_registry = Mock()
        source_registry.source_ids_for_edit_filter.return_value = frozenset({"general"})
        tatoeba = Mock()
        tatoeba.find.return_value = None
        language_pack = Mock()
        language_pack.pack_id = "chinese"
        language_pack.example_lookup_terms.return_value = ["包容"]
        frequencies = Mock()
        frequencies.frequencies.return_value = FrequencyLookupResult({}, "")
        workflow = SelectiveSenseExampleWorkflow(
            language_pack, corpus, source_registry, tatoeba, Mock(),
            Mock(find_candidates=Mock(return_value=BeginnerCandidateResult((), "complete"))),
            difficulty="beginner", beginner_ranker=ChineseBeginnerExampleRanker(frequencies, to_simplified, INITIAL_BEGINNER_POLICY),
            beginner_forms=BeginnerFormPolicy(FormDictionaryFixture()),
        )

        candidates = workflow.fetch_examples(preview, (OPTION_ID,))[OPTION_ID]

        self.assertEqual(candidates[0].text, easier.text)
        self.assertEqual(candidates[0].difficulty_note, "")
        self.assertIn("harder than Beginner", candidates[1].difficulty_note)
        self.assertEqual(corpus.lookup.call_args.args[0].max_results, 100)
        self.assertEqual(corpus.lookup.call_args.args[0].selection_policy, "chinese_beginner_v1")
        self.assertLessEqual(
            frequencies.frequencies.call_args.kwargs["deadline_monotonic"],
            corpus.lookup.call_args.args[0].deadline_monotonic,
        )

        frequencies.reset_mock()
        clock = [100.0]

        def exhausted_lookup(query):
            clock[0] = query.deadline_monotonic
            return CorpusExampleLookupResult((hard, easier), ())

        corpus.lookup.side_effect = exhausted_lookup
        with patch("time.monotonic", side_effect=lambda: clock[0]):
            expired = workflow.fetch_examples(preview, (OPTION_ID,))[OPTION_ID]
        self.assertEqual(expired[0].text, easier.text)
        frequencies.frequencies.assert_called_once()
        self.assertEqual(frequencies.frequencies.call_args.kwargs["deadline_monotonic"], 111.0)

        for language, difficulty in (("chinese", "advanced"), ("japanese", "beginner")):
            with self.subTest(language=language, difficulty=difficulty):
                language_pack.pack_id = language
                standard = replace(workflow, difficulty=difficulty, beginner_ranker=None)
                candidates = standard.fetch_examples(preview, (OPTION_ID,))[OPTION_ID]
                self.assertEqual([x.text for x in candidates], [hard.text, easier.text])
                self.assertTrue(all(not x.difficulty_note for x in candidates))
                self.assertEqual(corpus.lookup.call_args.args[0].selection_policy, "standard")
                self.assertEqual(corpus.lookup.call_args.args[0].max_results, 12)


if __name__ == "__main__":
    unittest.main()
