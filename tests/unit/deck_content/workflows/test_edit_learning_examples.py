"""Saved-note example editing reaches real learning indices without model I/O."""

from dataclasses import dataclass, replace
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.content.corpora.example_retrieval import CorpusExampleSourceRegistry
from anki_builder_app.content.examples import ExampleResult
from anki_builder_app.content.examples.beginner import (
    ChineseBeginnerExampleRanker,
    INITIAL_BEGINNER_POLICY,
)
from anki_builder_app.content.examples.beginner_forms import BeginnerFormPolicy
from anki_builder_app.content.examples.readability import ChineseReadabilityRanker
from anki_builder_app.content.learning_corpora.frequencies import (
    CachedManualFrequencies,
    ManualFrequencyMemo,
)
from anki_builder_app.content.learning_corpora.index import LearningCorpusIndex, build_index
from anki_builder_app.content.learning_corpora.models import LearningSentence, SOURCE_BY_ID
from anki_builder_app.content.learning_corpora.selection import LearningExampleSelection
from anki_builder_app.content.llm.sense_fallback.models import (
    ExampleGenerationResult,
    ExampleJudgementResult,
    LlmGeneratedExampleCandidate,
    LlmJudgedExampleCandidate,
)
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.edit_examples import EXAMPLE_SOURCE_ALL, DefaultEditExampleProvider
from anki_builder_app.deck_content.workflows.edit_learning_examples import LearningEditExampleProvider
from anki_builder_app.deck_content.workflows.editing.learning_examples import LearningEditExampleService
from anki_builder_app.deck_content.workflows.editing.note_query import EditNoteQueryService
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.languages.chinese.script import to_simplified
from tests.helpers.beginner_forms import FormDictionaryFixture
from tests.helpers.language_packs import chinese_language_pack
from tests.helpers.learning_corpora import RecordingLearningEvents, TaggedSentences
from tests.helpers.manual_examples import Corpus, Frequencies, NoExamples, NoModels, candidate


_ROWS = (
    LearningSentence("hsk19", "我每天都學習中文。", "I study Chinese every day.",
                     "lesson:2:1", "我每天都學習中文。", "2"),
    LearningSentence("hsk-annotated", "他每天都学习中文。", "He studies Chinese every day.",
                     "annotated:1", "他每天都学习中文。", "3", "tatoeba"),
    LearningSentence("cft", "妹妹今天學習畫畫。", "My sister studies drawing today.",
                     "story:1", "妹妹今天學習畫畫。"),
    LearningSentence("c3", "老師每天學習新知識。", "The teacher learns new things daily.",
                     "passage:1", "老師每天學習新知識。"),
)
_TAGS = {
    "我每天都学习中文。": [("我", "PN"), ("每天", "NT"), ("都", "AD"),
                         ("学习", "VV"), ("中文", "NN"), ("。", "PU")],
    "他每天都学习中文。": [("他", "PN"), ("每天", "NT"), ("都", "AD"),
                         ("学习", "VV"), ("中文", "NN"), ("。", "PU")],
    "妹妹今天学习画画。": [("妹妹", "NN"), ("今天", "NT"), ("学习", "VV"),
                         ("画画", "VV"), ("。", "PU")],
    "老师每天学习新知识。": [("老师", "NN"), ("每天", "NT"), ("学习", "VV"),
                         ("新", "JJ"), ("知识", "NN"), ("。", "PU")],
}


class _RecordingModels(NoModels):
    def __init__(self):
        self.calls = []

    def generate_examples(self, *args, **kwargs):
        self.calls.append("generate")
        return super().generate_examples(*args, **kwargs)

    def judge_examples(self, *args, **kwargs):
        self.calls.append("judge")
        return super().judge_examples(*args, **kwargs)


class _GeneratedModels:
    def __init__(self, generation, judgement):
        self.generation = generation
        self.judgement = judgement
        self.calls = []
        self.tasks = []
        self.judged_generations = []

    def generate_examples(self, task):
        self.calls.append("generate")
        self.tasks.append(task)
        return self.generation

    def judge_examples(self, task, generation):
        self.calls.append("judge")
        self.tasks.append(task)
        self.judged_generations.append(generation)
        return self.judgement


class _TatoebaResponses:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def find(self, *, term, primary, secondary, pos):
        self.calls.append((term, primary, secondary, pos))
        return self.rows.get((term, pos))


class _FailingDictionary:
    def records(self, term):
        raise RuntimeError("dictionary unavailable")


class _FailingTagger(TaggedSentences):
    def pos_tag_sentence(self, sentence, *, deadline_monotonic=None):
        super().pos_tag_sentence(sentence, deadline_monotonic=deadline_monotonic)
        raise RuntimeError("POS unavailable")


class _DeadlineTagger(TaggedSentences):
    def __init__(self, rows, clock):
        super().__init__(rows)
        self.clock = clock

    def pos_tag_sentence(self, sentence, *, deadline_monotonic=None):
        tagged = super().pos_tag_sentence(sentence, deadline_monotonic=deadline_monotonic)
        self.clock[0] = deadline_monotonic
        return tagged


@dataclass
class _EditorFixture:
    provider: LearningEditExampleProvider
    tagger: TaggedSentences
    corpus: Corpus
    models: _RecordingModels


class EditLearningExampleTests(unittest.TestCase):
    def setUp(self):
        self.clock = [100.0]
        clock = patch("time.monotonic", side_effect=lambda: self.clock[0])
        clock.start()
        self.addCleanup(clock.stop)

    def editor(self, *, rows=_ROWS, tags=None, existing=(), language="chinese",
               difficulty="advanced", tagger=None, dictionary=None, tatoeba=None, models=None):
        index = LearningCorpusIndex(build_index(rows, purpose="bot", inputs={}), purpose="bot")
        self.addCleanup(index.close)
        frequencies = ManualFrequencyMemo(Frequencies())
        tagger = tagger if tagger is not None else TaggedSentences(_TAGS if tags is None else tags)
        learning = LearningExampleSelection(
            index, tagger,
            ChineseBeginnerExampleRanker(frequencies, to_simplified, INITIAL_BEGINNER_POLICY),
            RecordingLearningEvents(), CachedManualFrequencies(frequencies),
        )
        corpus = Corpus(supplemental=existing)
        tatoeba = tatoeba if tatoeba is not None else NoExamples()
        provider = LearningEditExampleProvider(
            corpus, CorpusExampleSourceRegistry(corpus.source_policies()), tatoeba,
            learning, BeginnerFormPolicy(dictionary or FormDictionaryFixture()), language,
            DefaultEditExampleProvider(
                corpus, CorpusExampleSourceRegistry(corpus.source_policies()), tatoeba,
                difficulty="advanced", readability_ranker=ChineseReadabilityRanker(frequencies),
            ),
            difficulty=difficulty, readability_ranker=ChineseReadabilityRanker(frequencies),
        )
        return _EditorFixture(provider, tagger, corpus, models if models is not None else _RecordingModels())

    def service(self, editor, *, primary="學習", secondary="学习", pos="Verb"):
        pack = chinese_language_pack()
        template = ChineseVocabTemplate()
        query = EditNoteQueryService(Mock(), template, pack)
        state = NoteEditState.from_template(
            note_id=42, revision="fixture-revision", card_template=template,
            fields={"Traditional": primary, "Simplified": secondary, "POS": pos,
                    "Definition": "a saved note definition", "Pinyin": "xué xí"},
        )
        return LearningEditExampleService(query, Mock(), pack, editor.provider, editor.models), state

    def fetch(self, editor, source=EXAMPLE_SOURCE_ALL, *, primary="學習", secondary="学习",
              pos="Verb", terms=None):
        return editor.provider.fetch(
            primary=primary, secondary=secondary, part_of_speech=pos,
            pronunciation="xué xí", definition="a saved note definition", definition_source="dictionary",
            source_filter=source, example_terms=terms if terms is not None else [primary, secondary],
            language_pack=chinese_language_pack(), sense_fallback_provider=editor.models,
        )

    def test_learning_sources_are_named_options_only_for_chinese(self):
        for language in ("chinese", "japanese"):
            with self.subTest(language=language):
                provider = self.editor(language=language).provider
                options = {option.source_id: option.label for option in provider.source_options()}
                self.assertTrue({"all", "general", "review", "tatoeba", "llm"} <= options.keys())
                if language == "chinese":
                    for source in SOURCE_BY_ID.values():
                        self.assertEqual(options[source.source_id], source.label)
                        self.assertEqual(provider.source_label(source.source_id), source.label)
                else:
                    self.assertTrue(SOURCE_BY_ID.keys().isdisjoint(options))

    def test_chinese_source_options_reflect_the_installed_bundle(self):
        for rows, expected in (((), set()), ((_ROWS[2],), {"cft"})):
            with self.subTest(expected=expected):
                provider = self.editor(rows=rows).provider
                options = {option.source_id for option in provider.source_options()}
                self.assertEqual(set(SOURCE_BY_ID) & options, expected)
                self.assertTrue({"all", "general", "tatoeba", "llm"} <= options)

    def test_each_source_filters_before_pos_and_preserves_written_form_and_attribution(self):
        for row in _ROWS:
            with self.subTest(source=row.source_id):
                editor = self.editor()
                choices = self.fetch(editor, row.source_id)
                self.assertEqual(len(choices), 1)
                chosen = choices[0]
                self.assertEqual((chosen.text, chosen.translation, chosen.source_filter),
                                 (row.text, row.translation, row.source_id))
                source = SOURCE_BY_ID[row.source_id]
                self.assertIn(source.label, chosen.source)
                self.assertEqual(chosen.example_source, "corpus")
                self.assertIn(source.attribution.partition(";")[0], chosen.example_flag)
                self.assertIn(source.url, chosen.example_flag)
                self.assertIn("excerpt", chosen.example_flag)
                if row.source_id == "hsk-annotated":
                    self.assertEqual(chosen.source, "HSK annotated L3 · Tatoeba")
                self.assertEqual(editor.tagger.sentences, [to_simplified(row.text)])
                self.assertEqual(editor.corpus.queries, [])
                self.assertEqual(editor.models.calls, [])

    def test_all_includes_learning_when_existing_corpus_already_fills_the_picker(self):
        existing = tuple(candidate(f"這是舊資料的第{number}個例句。") for number in range(7))
        editor = self.editor(existing=existing)
        choices = self.fetch(editor)
        self.assertEqual(len(choices), 7)
        self.assertEqual(len({choice.text for choice in choices}), 7)
        self.assertTrue(any(choice.source_filter in SOURCE_BY_ID for choice in choices))
        retained = [choice for choice in choices if choice.source_filter == "general"]
        self.assertTrue(retained)
        for choice in retained:
            original = next(row for row in existing if row.text == choice.text)
            self.assertEqual((choice.translation, choice.example_source, choice.example_flag),
                             (original.translation, original.example_source, original.example_flag))
        self.assertCountEqual(editor.tagger.sentences, _TAGS)
        self.assertEqual(editor.models.calls, [])

    def test_learning_only_all_results_do_not_invoke_llm_fallback(self):
        for difficulty in ("beginner", "advanced"):
            with self.subTest(difficulty=difficulty):
                editor = self.editor(difficulty=difficulty)
                choices = self.fetch(editor)
                self.assertEqual({choice.source_filter for choice in choices}, set(SOURCE_BY_ID))
                self.assertCountEqual([choice.text for choice in choices], [row.text for row in _ROWS])
                self.assertEqual(editor.models.calls, [])

    def test_note_primary_and_secondary_forms_exclude_conflicting_dictionary_spelling(self):
        rows = (
            LearningSentence("cft", "這件衣服很乾。", "These clothes are dry.", "dry:1", "這件衣服很乾。"),
            LearningSentence("cft", "他幹這件工作。", "He does this job.", "work:1", "他幹這件工作。"),
        )
        dictionary = FormDictionaryFixture({"干": [
            {"simp": "干", "trad": "乾", "glosses": ["dry"]},
            {"simp": "干", "trad": "幹", "glosses": ["to do"]},
        ]})
        tags = {"这件衣服很干。": [("这", "PN"), ("件", "M"), ("衣服", "NN"),
                                    ("很", "AD"), ("干", "VA"), ("。", "PU")]}
        for primary, secondary in (("乾", "干"), ("干", "乾")):
            with self.subTest(primary=primary, secondary=secondary):
                editor = self.editor(rows=rows, tags=tags, dictionary=dictionary)
                service, state = self.service(editor, primary=primary, secondary=secondary, pos="Adj")
                choices = service.create_picker(state, "cft").candidates
                self.assertEqual([choice.text for choice in choices], [rows[0].text])
                self.assertEqual(editor.tagger.sentences, ["这件衣服很干。"])

    def test_missing_or_wrong_pos_analysis_cannot_create_a_learning_choice(self):
        row = _ROWS[0]
        normalized = to_simplified(row.text)
        wrong_pos = [(token, "NN" if token == "学习" else pos) for token, pos in _TAGS[normalized]]
        for tags in ([], wrong_pos):
            with self.subTest(analysis=tags):
                editor = self.editor(rows=(row,), tags={normalized: tags})
                self.assertEqual(self.fetch(editor, row.source_id), ())
                self.assertEqual(editor.tagger.sentences, [normalized])

    def test_learning_deadline_leaves_existing_choices_and_remaining_corpus_budget(self):
        existing = tuple(candidate(f"舊資料第{number}句。") for number in range(7))
        tagger = _DeadlineTagger(_TAGS, self.clock)
        editor = self.editor(existing=existing, tagger=tagger)
        choices = self.fetch(editor)
        self.assertEqual([choice.text for choice in choices], [row.text for row in existing])
        self.assertEqual(len(tagger.sentences), 1)
        self.assertLess(self.clock[0], editor.corpus.queries[0].deadline_monotonic)
        self.assertEqual(editor.models.calls, [])

    def test_learning_port_failures_preserve_existing_choices(self):
        existing = tuple(candidate(f"舊資料第{number}句。") for number in range(7))
        for failure in ("tagger", "forms"):
            with self.subTest(failure=failure):
                editor = self.editor(
                    existing=existing,
                    tagger=_FailingTagger(_TAGS) if failure == "tagger" else None,
                    dictionary=_FailingDictionary() if failure == "forms" else None,
                )
                choices = self.fetch(editor)
                self.assertEqual([choice.text for choice in choices], [row.text for row in existing])
                self.assertTrue(all(choice.source_filter == "general" for choice in choices))
                self.assertEqual(editor.models.calls, [])

    def test_learning_source_needs_its_own_cache_even_when_all_contains_a_match(self):
        editor = self.editor()
        service, state = self.service(editor)
        picker = service.create_picker(state)
        all_choices = picker.candidates
        for source in SOURCE_BY_ID:
            with self.subTest(source=source):
                self.assertTrue(any(choice.source_filter == source for choice in all_choices))
                editor.tagger.sentences.clear()
                selected = service.load_picker_source(state, picker, source)
                self.assertFalse(selected.cache_hit)
                self.assertEqual(len(editor.tagger.sentences), 1)
                self.assertEqual({choice.source_filter for choice in selected.picker.candidates}, {source})
                editor.tagger.sentences.clear()
                cached = service.load_picker_source(state, selected.picker, source)
                self.assertTrue(cached.cache_hit)
                self.assertEqual(cached.picker.candidates, selected.picker.candidates)
                self.assertEqual(editor.tagger.sentences, [])
                self.assertEqual(picker.candidates, all_choices)
                empty = service.load_picker_source(state, selected.picker.with_source(source, ()), source)
                self.assertTrue(empty.cache_hit)
                self.assertEqual(empty.picker.candidates, ())

    def test_explicit_corpus_query_skips_blanks_and_preserves_or_derives_card_metadata(self):
        original = replace(candidate("我學習中文。", translation="I study Chinese."),
                           source="Reviewed collection", example_source="corpus",
                           example_flag="Original attribution")
        unlabelled = replace(candidate("他學習中文。", translation="He studies Chinese."),
                            source="opus:MultiUN", example_source="", example_flag="")
        tatoeba = _TatoebaResponses({})
        editor = self.editor(existing=(candidate(" \n"), original,
                                      replace(original, translation="Duplicate translation"), unlabelled),
                             tatoeba=tatoeba)
        choices = self.fetch(editor, "general")
        self.assertEqual([(row.text, row.translation, row.source, row.example_source, row.example_flag)
                          for row in choices],
                         [(original.text, original.translation, "Reviewed collection", "corpus", "Original attribution"),
                          (unlabelled.text, unlabelled.translation, "opus:MultiUN", "corpus", "MultiUN")])
        query, = editor.corpus.queries
        self.assertEqual((query.terms, query.pos, query.enabled_source_ids, query.max_results),
                         (("學習", "学习"), "Verb", frozenset({"general"}), 7))
        self.assertEqual(query.deadline_monotonic, 110.0)
        self.assertEqual(tatoeba.calls, [])
        self.assertEqual(editor.tagger.sentences, [])
        self.assertEqual(editor.models.calls, [])

    def test_tatoeba_filter_runs_pos_then_unfiltered_without_replacing_duplicate_metadata(self):
        first = ExampleResult(text=" 我學習中文。 ", flag="", source="tatoeba", translation="I study Chinese.")
        extra = ExampleResult(text="他在學習中文。", flag="", source="tatoeba", translation="He is studying Chinese.")
        duplicate = ExampleResult(text=first.text.strip(), flag="", source="tatoeba", translation="Duplicate translation")
        tatoeba = _TatoebaResponses({
            ("學習", "Verb"): first, ("学习", "Verb"): duplicate,
            ("學習", ""): duplicate, ("学习", ""): extra,
        })
        editor = self.editor(tatoeba=tatoeba)
        choices = self.fetch(editor, "tatoeba")
        self.assertEqual([(row.text, row.translation, row.source, row.source_filter,
                           row.example_source, row.example_flag) for row in choices],
                         [("我學習中文。", "I study Chinese.", "tatoeba", "tatoeba", "tatoeba", ""),
                          (extra.text, extra.translation, "tatoeba (unfiltered)", "tatoeba", "tatoeba", "unfiltered")])
        self.assertEqual(tatoeba.calls, [("學習", "學習", "", "Verb"), ("学习", "学习", "", "Verb"),
                                        ("學習", "學習", "", ""), ("学习", "学习", "", "")])
        self.assertEqual(editor.corpus.queries, [])
        self.assertEqual(editor.tagger.sentences, [])
        self.assertEqual(editor.models.calls, [])

    def test_real_llm_provider_requires_generation_and_review_only_for_empty_all_or_explicit_llm(self):
        accepted = "我每天學習中文。"
        rejected = "他每天學習中文。"
        generation = ExampleGenerationResult("ok", candidates=(
            LlmGeneratedExampleCandidate(accepted), LlmGeneratedExampleCandidate(rejected),
        ))
        judgement = ExampleJudgementResult("ok", row_decision="llm_review_candidate", candidates=(
            LlmJudgedExampleCandidate(accepted, "review_candidate", 1, 1, 1, 1, 0),
            LlmJudgedExampleCandidate(rejected, "reject", 0, 0, 0, 0, 1),
        ))
        cases = (
            ("all", (), generation, judgement, ["generate", "judge"], accepted),
            ("llm", (), generation, judgement, ["generate", "judge"], accepted),
            ("general", (), generation, judgement, [], None),
            ("tatoeba", (), generation, judgement, [], None),
            ("hsk19", (), generation, judgement, [], None),
            ("all", (candidate("舊資料例句。"),), generation, judgement, [], "舊資料例句。"),
            ("all", (), replace(generation, status="unavailable"), judgement, ["generate"], None),
            ("all", (), replace(generation, candidates=()), judgement, ["generate"], None),
            ("all", (), generation, replace(judgement, status="unavailable"), ["generate", "judge"], None),
            ("all", (), generation, replace(judgement, row_decision="manual_review"), ["generate", "judge"], None),
        )
        for source, existing, generated, judged, calls, expected in cases:
            with self.subTest(source=source, existing=bool(existing), generation=generated.status,
                              judge=judged.status, decision=judged.row_decision):
                models = _GeneratedModels(generated, judged)
                # Explicit LLM must stay explicit even if learning sources could answer.
                editor = self.editor(rows=_ROWS if source == "llm" else (), existing=existing,
                                     models=models, difficulty="beginner")
                choices = self.fetch(editor, source)
                self.assertEqual(models.calls, calls)
                self.assertEqual([choice.text for choice in choices], [expected] if expected else [])
                if expected == accepted:
                    self.assertEqual((choices[0].source_filter, choices[0].example_source, choices[0].example_flag),
                                     ("llm", "llm", "LLM-generated"))
                    self.assertEqual(models.tasks[0], models.tasks[1])
                    self.assertEqual(models.judged_generations, [generated])
                if source == "llm":
                    self.assertEqual(editor.corpus.queries, [])
                    self.assertEqual(editor.tagger.sentences, [])


if __name__ == "__main__":
    unittest.main()
