"""Whole-entry retrieval preserves the existing source and difficulty policy."""

from anki_builder_app.content.examples.beginner_tatoeba import BeginnerCandidateResult
from anki_builder_app.content.examples.beginner_forms import BeginnerFormPolicy
from tests.helpers.beginner_forms import FormDictionaryFixture
import unittest
from dataclasses import fields, replace
from unittest.mock import Mock, patch

from anki_builder_app.content.corpora.example_retrieval import (
    LATENCY_SYNC,
    CorpusExampleCandidate,
    CorpusExampleLookupResult,
    CorpusSourceReport,
)
from anki_builder_app.content.examples.beginner import (
    INITIAL_BEGINNER_POLICY,
    ChineseBeginnerExampleRanker,
)
from anki_builder_app.content.examples.providers import ExampleResult
from anki_builder_app.deck_content.positioning import FrequencyLookupResult
from anki_builder_app.deck_content.workflows.selective_add_examples import (
    SelectiveSenseExampleWorkflow,
)
from anki_builder_app.deck_content.workflows.unsplit_example_lookup import (
    UnsplitExampleLookup,
)
from anki_builder_app.languages.chinese.script import to_simplified
from tests.helpers.selective_add_views import (
    BASE_NOTE_KEY,
    OPTION_ID,
    selective_preview,
)


class UnsplitLookupTests(unittest.TestCase):
    def test_same_pos_pool_is_retrieved_once_but_filtered_for_each_dictionary_target(self):
        from anki_builder_app.languages import DictionarySenseData

        preview = selective_preview()
        bundles = tuple(replace(
            preview.bundles[0], part_of_speech_key="character", part_of_speech_label="Character",
            definitions=(definition,), senses=(DictionarySenseData(definition, ()),),
            entries=({"word": word, "senses": [{"glosses": [definition]}]},),
        ) for word, definition in (("丑", "earthly branch"), ("醜", "ugly")))
        options = tuple(replace(preview.options[0], option_id=f"sense{i}", bundle_index=i,
                                pos_label="Character", definition=b.definitions[0])
                        for i, b in enumerate(bundles))
        preview = replace(preview, term="丑", primary="丑", secondary="", bundles=bundles,
                          options=options, entries=tuple(e for b in bundles for e in b.entries),
                          unsplit_target_identities=((0, "branch", "Character"), (1, "ugly", "Character")))
        dictionary = FormDictionaryFixture({"丑": [
            {"trad": t, "simp": "丑", "glosses": []} for t in ("丑", "醜")
        ]})
        corpus = Mock()
        corpus.lookup.return_value = CorpusExampleLookupResult(tuple(
            CorpusExampleCandidate(t, "", "general", "general", "丑", "corpus", "",
                                   "sqlite_index", "sync")
            for t in ("我很醜。", "我很丑。", "這把椅子很醜。")
        ), ())
        registry = Mock()
        registry.source_ids_for_edit_filter.return_value = frozenset({"general"})
        pack = Mock(pack_id="chinese")
        pack.example_lookup_terms.return_value = ["丑", "醜"]
        frequency = Mock()
        frequency.frequencies.return_value = FrequencyLookupResult({}, "")
        tatoeba = Mock()
        tatoeba.find_candidates.return_value = BeginnerCandidateResult((ExampleResult("真是個醜聞！", "", "tatoeba", "scandal"),), "complete")
        workflow = SelectiveSenseExampleWorkflow(
            pack, corpus, registry, Mock(), Mock(), tatoeba, difficulty="beginner",
            beginner_ranker=ChineseBeginnerExampleRanker(frequency, to_simplified, INITIAL_BEGINNER_POLICY),
            beginner_forms=BeginnerFormPolicy(dictionary),
        )
        split = workflow.fetch_examples(preview, ("sense0", "sense1"))
        self.assertEqual([c.text for c in split["sense0"]], ["我很丑。"])
        self.assertIn("我很醜。", [c.text for c in split["sense1"]])
        corpus.lookup.assert_called_once()
        self.assertTrue(corpus.lookup.call_args.args[0].preserve_script_distinctions)
        tatoeba.find_candidates.assert_called_once()
        whole = UnsplitExampleLookup(**{f.name: getattr(workflow, f.name) for f in fields(UnsplitExampleLookup)})
        corpus.reset_mock()
        with patch.object(dictionary, "records", wraps=dictionary.records) as records:
            unsplit = whole.fetch(preview)
        records.assert_called_once_with("丑")
        self.assertEqual([c.text for c in unsplit["branch"]], ["我很丑。"])
        self.assertIn("我很醜。", [c.text for c in unsplit["ugly"]])
        corpus.lookup.assert_called_once()

    def test_stage_budgets_survive_exhausted_corpus_and_tatoeba_failure(self):
        preview = replace(selective_preview(), term="公园", primary="公園", secondary="公园")
        candidate = CorpusExampleCandidate(
            "我在公园散步。", "", "Wiki", "zhwiki", "公园", "corpus", "Wiki", "sqlite_index", "sync",
        )
        for chooser in ("selected", "whole"):
            for status in ("partial", "unavailable", "complete"):
                with self.subTest(chooser=chooser, status=status):
                    clock = [100.0]
                    corpus, registry, beginner, frequencies = Mock(), Mock(), Mock(), Mock()
                    def corpus_lookup(query, clock=clock):
                        self.assertEqual(query.deadline_monotonic, 110.0)
                        clock[0] = 110.0
                        return CorpusExampleLookupResult((candidate,), ())
                    def candidates(clock=clock, status=status, **kwargs):
                        self.assertEqual(kwargs["deadline_monotonic"], 112.0)
                        clock[0] = 112.0
                        return BeginnerCandidateResult((), status)
                    def frequency_lookup(terms, *, deadline_monotonic, clock=clock):
                        self.assertEqual(deadline_monotonic, 113.0)
                        clock[0] = 113.0
                        return FrequencyLookupResult({}, "timeout")
                    corpus.lookup.side_effect = corpus_lookup
                    beginner.find_candidates.side_effect = candidates
                    frequencies.frequencies.side_effect = frequency_lookup
                    registry.source_ids_for_edit_filter.return_value = frozenset({"zhwiki"})
                    pack = Mock(pack_id="chinese")
                    pack.example_lookup_terms.return_value = ["公园", "公園"]
                    workflow = SelectiveSenseExampleWorkflow(
                        pack, corpus, registry, Mock(), Mock(), beginner,
                        difficulty="beginner", example_lookup_timeout_seconds=10.0,
                        beginner_forms=BeginnerFormPolicy(FormDictionaryFixture()),
                        beginner_ranker=ChineseBeginnerExampleRanker(frequencies, to_simplified, INITIAL_BEGINNER_POLICY),
                    )
                    with patch("time.monotonic", side_effect=lambda clock=clock: clock[0]):
                        if chooser == "selected":
                            choices = workflow.fetch_examples(preview, (OPTION_ID,))[OPTION_ID]
                        else:
                            whole = UnsplitExampleLookup(**{f.name: getattr(workflow, f.name) for f in fields(UnsplitExampleLookup)})
                            choices = whole.fetch(preview)[BASE_NOTE_KEY]
                    self.assertEqual([c.text for c in choices], [candidate.text])
                    frequencies.frequencies.assert_called_once()
                    # No second query on deadline/unavailability, including a
                    # complete miss that has consumed this stage's budget.
                    beginner.find_candidates.assert_called_once()
                    self.assertEqual(clock[0], 113.0)

    def test_same_source_window_order_and_metadata_as_existing_manual_selector(self):
        for language, difficulty in [
            ("chinese", "beginner"),
            ("chinese", "advanced"),
            ("japanese", "beginner"),
        ]:
            with self.subTest(language=language, difficulty=difficulty):
                preview = replace(
                    selective_preview(), term="公园", primary="公園", secondary="公园"
                )
                corpus = Mock()
                corpus.lookup.return_value = CorpusExampleLookupResult(
                    tuple(
                        CorpusExampleCandidate(
                            text=text,
                            translation="",
                            source="Wiki",
                            source_id="zhwiki",
                            lookup_term="公园",
                            example_source="corpus",
                            example_flag="Wiki",
                            source_type="sqlite_index",
                            latency_class=LATENCY_SYNC,
                        )
                        for text in ["我在公园散步。", "今天我们去公园。"]
                    ),
                    (CorpusSourceReport(
                        source_id="zhwiki", source_type="sqlite_index",
                        latency_class=LATENCY_SYNC, status="timeout", elapsed_ms=9000,
                        timed_out=True, accepted_candidates=2,
                    ),),
                )
                registry = Mock()
                registry.source_ids_for_edit_filter.return_value = frozenset({"zhwiki"})
                tatoeba = Mock()
                tatoeba.find.return_value = ExampleResult(
                    "我在公園散步。", "", "tatoeba", "I walk in the park."
                )
                beginner = Mock()
                beginner.find_candidates.return_value = BeginnerCandidateResult((tatoeba.find.return_value,), "complete")
                frequencies = Mock()
                frequencies.frequencies.return_value = FrequencyLookupResult(
                    {
                        "我": 1000,
                        "今天": 1000,
                        "我们": 1000,
                        "去": 1000,
                        "在": 1000,
                        "散步": 1000,
                    },
                    "",
                )
                pack = Mock(pack_id=language)
                pack.example_lookup_terms.return_value = ["公园", "公園"]
                original = SelectiveSenseExampleWorkflow(
                    pack,
                    corpus,
                    registry,
                    tatoeba,
                    Mock(),
                    beginner,
                    difficulty=difficulty,
                    beginner_ranker=ChineseBeginnerExampleRanker(
                        frequencies, to_simplified, INITIAL_BEGINNER_POLICY
                    ),
                    beginner_forms=BeginnerFormPolicy(FormDictionaryFixture()),
                )
                owner = UnsplitExampleLookup(
                    **{
                        f.name: getattr(original, f.name)
                        for f in fields(UnsplitExampleLookup)
                    }
                )
                expected = original.fetch_examples(preview, (OPTION_ID,))[OPTION_ID]
                actual = owner.fetch(preview)[BASE_NOTE_KEY]
                self.assertEqual(owner.sense_fallback_provider.mock_calls, [])
                self.assertEqual(
                    [replace(c, option_id="") for c in actual],
                    [replace(c, option_id="") for c in expected],
                )
                # An exhausted source budget must not erase its valid partial
                # results from either chooser when Tatoeba also returns a hit.
                self.assertIn("今天我们去公园。", [c.text for c in actual])
                if language == "chinese" and difficulty == "beginner":
                    self.assertEqual({c.source_filter for c in actual}, {"zhwiki", "tatoeba"})
                queries = [call.args[0] for call in corpus.lookup.call_args_list]
                self.assertEqual(
                    queries[0].selection_policy, queries[1].selection_policy
                )
                self.assertEqual(queries[0].max_results, queries[1].max_results)
