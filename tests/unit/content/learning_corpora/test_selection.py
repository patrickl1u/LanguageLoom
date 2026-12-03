"""New-source preference is bounded by quality, target POS and dictionary forms."""

from dataclasses import replace
import time
import json
import unittest

from anki_builder_app.content.examples.beginner_forms import BeginnerFormContext, FormFamily
from anki_builder_app.content.learning_corpora.index import LearningCorpusIndex, build_index
from anki_builder_app.content.learning_corpora.models import LearningSentence
from anki_builder_app.content.learning_corpora.selection import LearningExampleSelection
from anki_builder_app.content.learning_corpora.frequencies import CachedManualFrequencies, ManualFrequencyMemo
from anki_builder_app.deck_content.workflows.selective_add_models import SelectiveExampleCandidate
from tests.helpers.learning_corpora import TaggedSentences, RecordingLearningEvents
from tests.helpers.manual_examples import Corpus, candidate as corpus_candidate, lookup, preview


def choice(text="他每天都学习中文。"):
    return SelectiveExampleCandidate("existing:1", text, "He studies Chinese every day.", "Existing", "general", "corpus", "Existing")


def record(source="hsk19", text="我每天都学习中文。", level="2", translation="I study Chinese every day."):
    return LearningSentence(source, text, translation, f"{source}:line-1", text, level)


class LearningSelectionTests(unittest.TestCase):
    def selection(self, rows, tagged):
        index = LearningCorpusIndex(build_index(rows, purpose="research", inputs={}), purpose="research")
        self.addCleanup(index.close)
        ranker = lookup(Corpus()).ranker
        tagger = TaggedSentences(tagged)
        frequencies = ManualFrequencyMemo(ranker.frequencies)
        return LearningExampleSelection(index, tagger, replace(ranker, frequencies=frequencies),
                                        RecordingLearningEvents(), CachedManualFrequencies(frequencies))

    def merge(self, service, *, existing=None, beginner=True, pos="Verb", terms=("学习",), context=None, limit=12, deadline=None, source_ids=None):
        return service.merge(
            (choice(),) if existing is None else existing, terms=terms,
            pos=pos, context=context or BeginnerFormContext((), frozenset()),
            prefix="sense:1", beginner=beginner,
            deadline_monotonic=deadline if deadline is not None else time.monotonic()+5,
            limit=limit, source_ids=source_ids,
        )

    def test_source_filter_precedes_duplicate_grouping_and_pos_analysis(self):
        rows = [record(source) for source in ("hsk19", "hsk-annotated", "cft", "c3")]
        for source in ("hsk19", "hsk-annotated", "cft", "c3"):
            with self.subTest(source=source):
                row = next(row for row in rows if row.source_id == source)
                outside = [record(other, text=f"他们{i}每天都学习中文。")
                           for other in ("hsk19", "hsk-annotated", "cft", "c3") if other != source
                           for i in range(12)]
                service = self.selection(rows + outside, {
                    row.text: [("我", "PN"), ("每天", "NT"), ("都", "AD"), ("学习", "VV"), ("中文", "NN"), ("。", "PU")],
                })
                selected = self.merge(service, existing=(), source_ids=frozenset({source}))
                self.assertEqual(len(selected), 1)
                self.assertEqual(selected[0].source_filter, source)
                self.assertEqual(service.tagger.sentences, [row.text])
                self.assertEqual(service.events.records[-1]["details"]["retrieved"], {source: 1})
                self.assertEqual(selected[0].source_label, self.merge(
                    self.selection([row], {row.text: service.tagger.rows[row.text]}), existing=(),
                )[0].source_label)

    def test_empty_or_unknown_source_selection_preserves_existing_without_tagging(self):
        for source_ids in (frozenset(), frozenset({"unknown"}), frozenset({"hsk19", "unknown"})):
            with self.subTest(source_ids=source_ids):
                service = self.selection([record()], {})
                self.assertEqual(self.merge(service, source_ids=source_ids), (choice(),))
                self.assertEqual(service.tagger.sentences, [])

    def test_all_four_receive_a_beginner_preference_but_append_for_advanced(self):
        for source in ("hsk19", "hsk-annotated", "cft", "c3"):
            with self.subTest(source=source):
                row = record(source, level="2" if source.startswith("hsk") else "")
                service = self.selection([row], {row.text: [("我", "PN"), ("每天", "NT"), ("都", "AD"), ("学习", "VV"), ("中文", "NN"), ("。", "PU")]})
                beginner = self.merge(service)
                advanced = self.merge(service, beginner=False)
                self.assertEqual(beginner[0].source_filter, source)
                self.assertEqual(advanced[0], choice())
                self.assertEqual(beginner[1], choice())
                selected = beginner[0]
                self.assertEqual((selected.text, selected.translation), (row.text, row.translation))
                self.assertIn("excerpt", selected.example_flag)
                self.assertIn("http", selected.example_flag)
                self.assertIn("learning:", selected.option_id)
                self.assertEqual(beginner, self.merge(service))

    def test_source_boost_cannot_promote_clearly_harder_sentence_over_good_existing_choice(self):
        row = record(text="我为了完成复杂的跨学科研究任务，每天都坚持学习大量艰深而陌生的专业知识。")
        before, _, after = row.text.partition("学习")
        tags = [(before, "PN"), ("学习", "VV"), (after, "NN")]
        service = self.selection([row], {row.text: tags})
        result = self.merge(service)
        self.assertEqual(result[0], choice())
        self.assertEqual(len(result), 2)
        self.assertTrue(result[1].difficulty_note)

    def test_pos_compounds_and_missing_analysis_do_not_become_eligible_by_source(self):
        for tags in ([], [("学习", "NN")], [("学习者", "NN")]):
            service = self.selection([record()], {record().text: tags})
            self.assertEqual(self.merge(service), (choice(),))
        row = record(text="银行今天也开门。")
        service = self.selection([row], {row.text: [("银行", "NN"), ("今天", "NT"), ("也", "AD"), ("开门", "VV"), ("。", "PU")]})
        self.assertEqual(self.merge(service, existing=(), terms=("行",), pos="Noun"), ())
        duplicated = self.selection([record("hsk19"), record("hsk-annotated")],
                                    {record().text: [("我", "PN"), ("每天", "NT"), ("都", "AD"), ("学习", "NN"), ("中文", "NN"), ("。", "PU")]})
        self.assertEqual(self.merge(duplicated), (choice(),))
        self.assertEqual(duplicated.tagger.sentences, [record().text])

    def test_conflicting_dictionary_spelling_is_rejected_without_rewriting_source(self):
        row = record(text="他的行为很醜陋。")
        service = self.selection([row], {"他的行为很丑陋。": [("丑", "NN")]})
        context = BeginnerFormContext((FormFamily("丑", frozenset({"丑", "醜"}), ()),), frozenset({"丑"}))
        self.assertEqual(self.merge(service, existing=(), terms=("丑",), pos="Noun", context=context), ())
        self.assertEqual(service.tagger.sentences, [])

        written = record(text="他太醜了。")
        service = self.selection([replace(written, text="他太丑了。"), written],
                                 {"他太丑了。": [("他", "PN"), ("太", "AD"), ("丑", "VA"), ("了", "AS"), ("。", "PU")]})
        ugly = replace(context, allowed=frozenset({"醜"}))
        selected = self.merge(service, existing=(), terms=("丑", "醜"), pos="Adj", context=ugly)
        self.assertEqual([item.text for item in selected], ["他太醜了。"])

    def test_duplicates_keep_existing_record_and_failures_or_deadlines_preserve_choices(self):
        original = choice()
        service = self.selection([record(text=original.text)], {})
        result = self.merge(service)
        self.assertEqual(result[0].source_label, "Existing · HSK teaching L2")
        self.assertEqual(replace(result[0], source_label=original.source_label), original)
        self.assertEqual(service.tagger.sentences, [])
        self.assertEqual(self.merge(service, deadline=0), (original,))
        service.index.close()
        # The connection is deliberately closed; only cleanup of the same object remains.
        self.assertEqual(self.merge(service), (original,))

    def test_new_source_duplicates_keep_available_corpus_english_for_translator_fallback(self):
        translated = record("hsk-annotated")
        service = self.selection([record(translation=""), translated],
                                 {translated.text: [("我", "PN"), ("每天", "NT"), ("都", "AD"), ("学习", "VV"), ("中文", "NN"), ("。", "PU")]})
        choices = self.merge(service, existing=())
        self.assertEqual(len(choices), 1)
        self.assertEqual((choices[0].source_filter, choices[0].translation), ("hsk-annotated", translated.translation))
        self.assertEqual(service.tagger.sentences, [translated.text])

    def test_tatoeba_duplicate_merges_metadata_and_reranks_without_replacing_original(self):
        original = replace(choice(record().text), option_id="sense:tatoeba:1",
                           source_filter="tatoeba", source_label="Tatoeba")
        annotated = replace(record("hsk-annotated"), origin="tatoeba")
        service = self.selection([annotated], {})
        result = self.merge(service, existing=(choice(), original))
        self.assertEqual([row.option_id for row in result], [original.option_id, choice().option_id])
        self.assertEqual(result[0].source_label, "Tatoeba · HSK annotated L2")
        self.assertEqual(replace(result[0], source_label=original.source_label), original)
        self.assertEqual(service.tagger.sentences, [])
        # A second merge cannot stack another bonus or duplicate the source label.
        self.assertEqual(self.merge(service, existing=result), result)

    def test_advanced_duplicate_enriches_label_without_reordering_or_retagging(self):
        original = replace(choice(record().text), option_id="sense:tatoeba:1",
                           source_filter="tatoeba", source_label="Tatoeba")
        service = self.selection([replace(record("hsk-annotated"), origin="tatoeba")], {})
        result = self.merge(service, existing=(choice(), original), beginner=False)
        self.assertEqual([row.option_id for row in result], [choice().option_id, original.option_id])
        self.assertEqual(result[1].source_label, "Tatoeba · HSK annotated L2")
        self.assertEqual(replace(result[1], source_label=original.source_label), original)
        self.assertEqual(service.tagger.sentences, [])

    def test_existing_duplicates_do_not_consume_distinct_sentence_analysis_budget(self):
        existing = tuple(replace(choice(f"他{i}每天都学习中文。"), option_id=f"existing:{i}") for i in range(12))
        rows = [record(text=row.text) for row in existing]
        for source, prefix in (("hsk-annotated", "学生"), ("cft", "老师"), ("c3", "村民")):
            rows.extend(record(source, text=f"{prefix}{i}每天都学习中文。") for i in range(12))
        service = self.selection(rows, {})
        result = self.merge(service, existing=existing)
        self.assertEqual({row.option_id for row in result}, {row.option_id for row in existing})
        self.assertEqual(len(service.tagger.sentences), 20)
        self.assertEqual(len(set(service.tagger.sentences)), 20)
        self.assertTrue({row.text for row in existing}.isdisjoint(service.tagger.sentences))

    def test_annotation_labels_expose_origin_and_higher_level_range(self):
        for source, level, origin, expected in (
            ("hsk-annotated", "2", "tatoeba", "HSK annotated L2 · Tatoeba"),
            ("hsk-annotated", "3", "kaikki", "HSK annotated L3 · Wiktionary"),
            ("hsk-annotated", "1", "leipzig", "HSK annotated L1 · Leipzig"),
            ("hsk19", "7-9", "teaching-text", "HSK teaching L7–9"),
        ):
            with self.subTest(source=source, origin=origin):
                row = replace(record(source, level=level), origin=origin)
                service = self.selection([row], {row.text: [("我", "PN"), ("每天", "NT"), ("都", "AD"), ("学习", "VV"), ("中文", "NN"), ("。", "PU")]})
                selected = self.merge(service, existing=())[0]
                self.assertEqual(selected.source_label, expected)
                self.assertEqual((selected.text, selected.translation), (row.text, row.translation))

    def test_manual_sense_and_whole_card_use_learning_sources_with_original_action_content(self):
        card = preview()
        row = record(text="医生说这是心动过速。", translation="The doctor says this is tachycardia.")
        service = self.selection([row], {row.text: [("医生", "NN"), ("说", "VV"), ("这", "PN"), ("是", "VC"), ("心动过速", "NN"), ("。", "PU")]})
        owner = replace(lookup(Corpus()), learning=service)
        for groups in (owner.fetch_examples(card, (card.options[0].option_id,)), owner.fetch_unsplit(card)):
            selected = next(iter(groups.values()))[0]
            self.assertEqual((selected.text, selected.translation, selected.source_filter), (row.text, row.translation, "hsk19"))
        self.assertEqual(len(service.tagger.sentences), 2)

    def test_manual_duplicate_metadata_preserves_sense_and_whole_card_save_data(self):
        from anki_builder_app.deck_content.workflows.unsplit_examples import language_example

        card = preview()
        row = replace(record("hsk-annotated", text="医生说这是心动过速。"), origin="tatoeba")
        service = self.selection([row], {})
        owner = replace(lookup(Corpus(primary=(corpus_candidate(row.text, translation="Existing corpus English."),))),
                        learning=service)
        for original_groups, merged_groups in (
            (owner.sense_lookup.fetch_examples(card, (card.options[0].option_id,)),
             owner.fetch_examples(card, (card.options[0].option_id,))),
            (owner.whole_lookup.fetch(card), owner.fetch_unsplit(card)),
        ):
            original = next(iter(original_groups.values()))[0]
            merged = next(iter(merged_groups.values()))[0]
            self.assertEqual(merged.option_id, original.option_id)
            self.assertIn("HSK annotated L2 · Tatoeba", merged.source_label)
            self.assertEqual(language_example(merged), language_example(original))
        self.assertEqual(service.tagger.sentences, [])

    def test_diagnostics_distinguish_empty_analysis_and_deadlines_without_sentence_content(self):
        for service, deadline, reason in (
            (self.selection([], {}), None, "no_candidates"),
            (self.selection([record()], {}), None, "analysis_unavailable"),
            (self.selection([record()], {}), 0, "deadline_exhausted"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(self.merge(service, deadline=deadline), (choice(),))
            event = service.events.records[-1]
            self.assertEqual(event['event_type'], 'learning_corpora.lookup')
            self.assertIsNone(event['context'].user_id)
            report = event['details']
            self.assertEqual(report["reasons"], {reason: 1})
            self.assertEqual(report["eligible"], {})
            self.assertEqual(report["returned"], {})
            self.assertNotIn("学习", json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
