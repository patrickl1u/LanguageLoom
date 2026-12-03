"""Tests for configured indexed corpus example sources."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
from dataclasses import replace
from tempfile import TemporaryDirectory
import sqlite3
import time
import unittest
from unittest.mock import patch

from anki_builder_app.content.corpora.example_retrieval import CorpusExampleQuery
from anki_builder_app.content.corpora.index import (
    ChineseOnlyIndexedCorpusSearcher,
    CorpusSearchSettings,
    IndexedCorpusSearcher,
    IndexedCorpusTermSearchResult,
)
from anki_builder_app.content.corpora.indexed_examples import (
    DefaultIndexedCorpusExampleProvider,
    EXAMPLE_SOURCE_GENERAL,
    EXAMPLE_SOURCE_LITERARY,
    EXAMPLE_SOURCE_MNBVC,
    EXAMPLE_SOURCE_OPUS_LOCAL,
    EXAMPLE_SOURCE_WMT,
    EXAMPLE_SOURCE_ZHWIKI,
    IndexedCorpusSource,
    configured_indexed_corpus_sources,
)
from anki_builder_app.content.corpora.models import Example, SearchResult
from tests.helpers.beginner_corpus import corpus_index, TaggedTarget


class IndexedCorpusSourceTests(unittest.TestCase):
    """Verify every source path comes from explicit configuration."""

    def test_beginner_collision_mode_retains_both_original_spellings(self):
        with TemporaryDirectory() as directory:
            index = corpus_index(Path(directory), {"bwb": [
                ("我觉得这个人很醜。", "ugly"), ("我觉得这个人很丑。", "ambiguous"),
            ]})
            provider = DefaultIndexedCorpusExampleProvider(
                (IndexedCorpusSource("general", index),), CorpusSearchSettings(100, 0, 1, False),
                validate_term=lambda *args, **kwargs: True,
            )
            for preserve, expected in ((True, 2), (False, 1)):
                result = provider.lookup(CorpusExampleQuery(
                    ("丑", "醜"), "Character", max_results=100,
                    selection_policy="chinese_beginner_v1", preserve_script_distinctions=preserve,
                ))
                self.assertEqual(len(result.candidates), expected)

    def test_beginner_retains_translated_duplicate_before_distinct_pool_cap(self):
        translation = (
            "After I have finished my studying for the day, I always take a "
            "moment to drink some water."
        )
        for translated_text in ("学习后喝水。", "學習後喝水。"):
            with self.subTest(translated_text=translated_text), TemporaryDirectory() as directory:
                index = corpus_index(Path(directory), {"bwb": [
                    ("学习后喝水。", "fixture placeholder"),
                    (translated_text, translation),
                    ("请大家喝水。", "fixture placeholder"),
                ]})
                # Aligned-text import skips blank lines; model untranslated
                # indexed records directly without shifting source alignment.
                with closing(sqlite3.connect(index)) as connection:
                    connection.execute("UPDATE examples SET en = '' WHERE line_no IN (1, 3)")
                    connection.commit()
                provider = DefaultIndexedCorpusExampleProvider(
                    (IndexedCorpusSource("general", index),),
                    CorpusSearchSettings(500, 0, 1, False), candidate_limit=500,
                )
                with patch(
                    "anki_builder_app.content.corpora.hanlp_filter.get_hanlp",
                    return_value=TaggedTarget("喝水"),
                ):
                    result = provider.lookup(CorpusExampleQuery(
                        ("喝水",), "Verb", max_results=2,
                        selection_policy="chinese_beginner_v1",
                    ))

                # An extreme length difference lowers preference but cannot
                # erase the only translation of an otherwise duplicate record.
                self.assertEqual(
                    [(row.text, row.translation, row.ref) for row in result.candidates],
                    [("请大家喝水。", "", "bwb:3"),
                     (translated_text, translation, "bwb:2")],
                )
                self.assertEqual(result.candidates[1].source_id, "general")
                self.assertEqual(result.candidates[1].source, "bwb")
                self.assertEqual(result.candidates[1].example_source, "corpus")

    def test_beginner_keeps_time_to_validate_matches_after_sql_deadline(self):
        clock = [0.0]

        def search_corpora(tasks, *, limit, settings):
            del limit
            clock[0] = settings.deadline_monotonic
            return [IndexedCorpusTermSearchResult(
                task=tasks[0], term="开", matches=[_match("请开门。", source="general")],
                timed_out=True,
            )]

        with TemporaryDirectory() as directory:
            index = Path(directory) / "general.sqlite3"
            index.touch()
            provider = DefaultIndexedCorpusExampleProvider(
                (IndexedCorpusSource("general", index),),
                CorpusSearchSettings(500, 10, 1, False), candidate_limit=500,
                search_corpora=search_corpora,
                validate_term=lambda text, term, card_pos=None: term in text,
            )
            with patch("anki_builder_app.content.corpora.indexed_examples.time.monotonic", side_effect=lambda: clock[0]):
                result = provider.lookup(CorpusExampleQuery(
                    terms=("开",), pos="Verb", max_results=100,
                    deadline_monotonic=10.0, selection_policy="chinese_beginner_v1",
                ))

        self.assertEqual([candidate.text for candidate in result.candidates], ["请开门。"])
        self.assertTrue(result.source_reports[0].timed_out)

    def test_beginner_validates_promising_matches_across_sources_before_deadline(self):
        clock = [0.0]

        def search_corpora(tasks, *, limit, settings):
            del limit
            clock[0] = settings.deadline_monotonic
            return [
                IndexedCorpusTermSearchResult(
                    task=tasks[0], term="开",
                    matches=[_match(f"第{i}章：请开门。", source="general") for i in range(40)],
                ),
                IndexedCorpusTermSearchResult(
                    task=tasks[1], term="开",
                    matches=[_match("请开门。", source="literary")],
                ),
            ]

        def validate(text, term, *, card_pos=None):
            del card_pos
            clock[0] += 1.0
            return term in text

        with TemporaryDirectory() as directory:
            indexes = [Path(directory) / f"{name}.sqlite3" for name in ("general", "literary")]
            for index in indexes:
                index.touch()
            provider = DefaultIndexedCorpusExampleProvider(
                tuple(IndexedCorpusSource(name, index) for name, index in zip(("general", "literary"), indexes, strict=True)),
                CorpusSearchSettings(500, 10, 1, False), candidate_limit=500,
                search_corpora=search_corpora, validate_term=validate,
            )
            with patch("anki_builder_app.content.corpora.indexed_examples.time.monotonic", side_effect=lambda: clock[0]):
                result = provider.lookup(CorpusExampleQuery(
                    terms=("开",), pos="Verb", max_results=100,
                    deadline_monotonic=10.0, selection_policy="chinese_beginner_v1",
                ))

        self.assertIn("请开门。", [candidate.text for candidate in result.candidates])
        self.assertEqual(result.candidates[0].source_id, "literary")

    def test_beginner_reaches_later_corpus_and_short_sentences_with_real_pos_validation(self):
        with TemporaryDirectory() as directory:
            index = corpus_index(Path(directory), {
                "unpc": [(f"第{i}章：大家一起喝水。", "A chapter.") for i in range(110)],
                "bwb": [("我想喝水。", "I want water."), ("他喝水果汁。", "He drinks juice.")],
            })
            provider = DefaultIndexedCorpusExampleProvider(
                (IndexedCorpusSource("general", index),),
                CorpusSearchSettings(500, 0, 1, False), candidate_limit=500,
            )
            with patch("anki_builder_app.content.corpora.hanlp_filter.get_hanlp", return_value=TaggedTarget("喝水")):
                baseline = provider.lookup(CorpusExampleQuery(("喝水",), "Verb", max_results=12))
                beginner = provider.lookup(CorpusExampleQuery(("喝水",), "Verb", max_results=100,
                    selection_policy="chinese_beginner_v1"))
            self.assertNotIn("我想喝水。", [x.text for x in baseline.candidates])
            self.assertEqual(beginner.candidates[0].text, "我想喝水。")
            self.assertEqual(beginner.candidates[0].ref, "bwb:1")
            self.assertEqual(beginner.candidates[0].translation, "I want water.")
            self.assertNotIn("他喝水果汁。", [x.text for x in beginner.candidates])
            self.assertEqual(len(beginner.candidates), 100)
            self.assertGreater(beginner.source_reports[0].pos_rejected_candidates, 0)

    def test_beginner_one_character_term_uses_exact_tagged_token(self):
        with TemporaryDirectory() as directory:
            index = corpus_index(Path(directory), {
                "bwb": [
                    ("请开门。", "Please open the door."),
                    ("我打开门了。", "I opened the door."),
                    ("他离开了。", "He left."),
                ]
            })
            provider = DefaultIndexedCorpusExampleProvider(
                (IndexedCorpusSource("general", index),),
                CorpusSearchSettings(500, 0, 1, False),
                candidate_limit=500,
            )
            tokens = {
                "请开门。": ["请", "开", "门", "。"],
                "我打开门了。": ["我", "打开", "门", "了", "。"],
                "他离开了。": ["他", "离开", "了", "。"],
            }

            def tagged(sentences, *, tasks):
                self.assertEqual(tasks, ["tok", "pos"])
                return {
                    "tok": [tokens[sentence] for sentence in sentences],
                    "pos": [["VV"] * len(tokens[sentence]) for sentence in sentences],
                }

            with patch("anki_builder_app.content.corpora.hanlp_filter.get_hanlp", return_value=tagged):
                result = provider.lookup(CorpusExampleQuery(
                    terms=("开",), pos="Verb", max_results=100,
                    selection_policy="chinese_beginner_v1",
                ))

            self.assertEqual([candidate.text for candidate in result.candidates], ["请开门。"])
            self.assertEqual(result.source_reports[0].pos_rejected_candidates, 2)

    def test_beginner_single_corpus_can_fill_all_twelve_and_standard_monolingual_is_unchanged(self):
        with TemporaryDirectory() as directory:
            rows = [(f"他每天喝水{i}杯。", "He drinks water.") for i in range(12)]
            index = corpus_index(Path(directory), {"bwb": rows + [("我想喝水。", "Water.")]})
            provider = DefaultIndexedCorpusExampleProvider(
                (IndexedCorpusSource("zhwiki", index, ChineseOnlyIndexedCorpusSearcher),),
                CorpusSearchSettings(500, 0, 1, False), candidate_limit=500,
            )
            with patch("anki_builder_app.content.corpora.hanlp_filter.get_hanlp", return_value=TaggedTarget("喝水")):
                baseline = provider.lookup(CorpusExampleQuery(("喝水",), "Verb", max_results=12))
                beginner = provider.lookup(CorpusExampleQuery(("喝水",), "Verb", max_results=12,
                    selection_policy="chinese_beginner_v1"))
            self.assertEqual(len(beginner.candidates), 12)
            self.assertTrue(all(x.ref.startswith("bwb:") for x in beginner.candidates))
            self.assertNotIn("我想喝水。", [x.text for x in baseline.candidates])

    def test_configured_sources_preserve_paths_and_searcher_types(self) -> None:
        paths = {
            EXAMPLE_SOURCE_GENERAL: Path("indexes/general.sqlite3"),
            EXAMPLE_SOURCE_LITERARY: Path("indexes/literary.sqlite3"),
            EXAMPLE_SOURCE_ZHWIKI: Path("indexes/zhwiki.sqlite3"),
            EXAMPLE_SOURCE_MNBVC: Path("indexes/mnbvc.sqlite3"),
            EXAMPLE_SOURCE_OPUS_LOCAL: Path("indexes/opus.sqlite3"),
            EXAMPLE_SOURCE_WMT: Path("indexes/wmt.sqlite3"),
        }

        sources = configured_indexed_corpus_sources(
            general_index_path=paths[EXAMPLE_SOURCE_GENERAL],
            literary_index_path=paths[EXAMPLE_SOURCE_LITERARY],
            zhwiki_index_path=paths[EXAMPLE_SOURCE_ZHWIKI],
            mnbvc_index_path=paths[EXAMPLE_SOURCE_MNBVC],
            opus_local_index_path=paths[EXAMPLE_SOURCE_OPUS_LOCAL],
            wmt_index_path=paths[EXAMPLE_SOURCE_WMT],
        )

        self.assertEqual({source.label: source.index_path for source in sources}, paths)
        searchers = {source.label: source.searcher_cls for source in sources}
        self.assertIs(searchers[EXAMPLE_SOURCE_GENERAL], IndexedCorpusSearcher)
        self.assertIs(searchers[EXAMPLE_SOURCE_LITERARY], IndexedCorpusSearcher)
        self.assertIs(searchers[EXAMPLE_SOURCE_ZHWIKI], ChineseOnlyIndexedCorpusSearcher)
        self.assertIs(searchers[EXAMPLE_SOURCE_MNBVC], ChineseOnlyIndexedCorpusSearcher)
        self.assertIs(searchers[EXAMPLE_SOURCE_OPUS_LOCAL], ChineseOnlyIndexedCorpusSearcher)
        self.assertIs(searchers[EXAMPLE_SOURCE_WMT], ChineseOnlyIndexedCorpusSearcher)

    def test_configured_sources_require_every_index_path(self) -> None:
        with self.assertRaises(TypeError):
            configured_indexed_corpus_sources()

    def test_provider_passes_explicit_settings_to_batch_search(self) -> None:
        settings = CorpusSearchSettings(
            candidate_limit=321,
            query_timeout_seconds=2.5,
            parallelism=3,
            debug=True,
        )
        calls: list[tuple[int, CorpusSearchSettings]] = []

        def search_corpora(tasks, *, limit, settings):
            calls.append((limit, settings))
            self.assertEqual(len(tasks), 1)
            return []

        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "general.sqlite3"
            index_path.touch()
            provider = DefaultIndexedCorpusExampleProvider(
                (IndexedCorpusSource("general", index_path),),
                settings,
                candidate_limit=17,
                search_corpora=search_corpora,
            )

            self.assertEqual(
                provider.lookup(CorpusExampleQuery(terms=("term",), pos="Noun")).candidates,
                (),
            )

        self.assertEqual(
            calls,
            [
                (
                    17,
                    CorpusSearchSettings(
                        candidate_limit=17,
                        query_timeout_seconds=2.5,
                        parallelism=3,
                        debug=True,
                    ),
                )
            ],
        )

    def test_provider_bounds_sqlite_candidates_from_requested_results(self) -> None:
        calls: list[tuple[int, CorpusSearchSettings]] = []

        def search_corpora(tasks, *, limit, settings):
            calls.append((limit, settings))
            return [
                IndexedCorpusTermSearchResult(
                    task=tasks[0],
                    term="term",
                    matches=[],
                    timed_out=True,
                )
            ]

        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "general.sqlite3"
            index_path.touch()
            provider = DefaultIndexedCorpusExampleProvider(
                (IndexedCorpusSource("general", index_path),),
                CorpusSearchSettings(100_000, 10.0, 4, False),
                candidate_limit=500,
                search_corpora=search_corpora,
            )
            deadline = time.monotonic() + 2

            result = provider.lookup(
                CorpusExampleQuery(
                    terms=("term",),
                    pos="Noun",
                    max_results=1,
                    deadline_monotonic=deadline,
                )
            )

        self.assertEqual(calls[0][0], 30)
        self.assertEqual(calls[0][1].candidate_limit, 30)
        self.assertEqual(calls[0][1].deadline_monotonic, deadline)
        self.assertEqual(result.source_reports[0].status, "timeout")
        self.assertTrue(result.source_reports[0].timed_out)

    def test_provider_oversamples_from_per_source_cap_without_global_limit(self) -> None:
        calls: list[int] = []

        def search_corpora(tasks, *, limit, settings):
            del tasks, settings
            calls.append(limit)
            return []

        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "general.sqlite3"
            index_path.touch()
            provider = DefaultIndexedCorpusExampleProvider(
                (IndexedCorpusSource("general", index_path),),
                CorpusSearchSettings(100_000, 10.0, 1, False),
                candidate_limit=500,
                search_corpora=search_corpora,
            )

            provider.lookup(
                CorpusExampleQuery(
                    terms=("term",),
                    pos="Noun",
                    max_results_per_source=25,
                )
            )

        self.assertEqual(calls, [250])

    def test_provider_reports_already_expired_sources_as_timeouts(self) -> None:
        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "general.sqlite3"
            index_path.touch()
            provider = DefaultIndexedCorpusExampleProvider(
                (IndexedCorpusSource("general", index_path),),
                CorpusSearchSettings(100_000, 10.0, 1, False),
                candidate_limit=500,
            )

            result = provider.lookup(
                CorpusExampleQuery(
                    terms=("term",),
                    pos="Noun",
                    deadline_monotonic=time.monotonic() - 1,
                )
            )

        report = result.source_reports[0]
        self.assertEqual(report.status, "timeout")
        self.assertTrue(report.skipped)
        self.assertTrue(report.timed_out)

    def test_caller_owned_validation_defers_term_checks_and_requires_review(self) -> None:
        def search_corpora(tasks, *, limit, settings):
            del limit, settings
            return [
                IndexedCorpusTermSearchResult(
                    task=tasks[0],
                    term="term",
                    matches=[_match("candidate", source="general")],
                )
            ]

        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "general.sqlite3"
            index_path.touch()
            provider = DefaultIndexedCorpusExampleProvider(
                (IndexedCorpusSource("general", index_path),),
                CorpusSearchSettings(100_000, 10.0, 1, False),
                search_corpora=search_corpora,
            )
            with patch(
                "anki_builder_app.content.corpora.indexed_examples.sentence_has_valid_term",
                return_value=False,
            ) as validate_term:
                provider = replace(provider, validate_term=validate_term)
                standard = provider.lookup(
                    CorpusExampleQuery(terms=("term",), pos="Noun")
                )
                caller_owned = provider.lookup(
                    CorpusExampleQuery(
                        terms=("term",),
                        pos="Noun",
                        validation_mode="caller_owned",
                    )
                )

        self.assertEqual(standard.candidates, ())
        self.assertEqual(caller_owned.candidates[0].text, "candidate")
        self.assertTrue(
            caller_owned.candidates[0].requires_review_before_auto_apply
        )
        validate_term.assert_called_once()

    def test_per_source_cap_does_not_starve_later_sources_or_count_duplicates(self) -> None:
        def search_corpora(tasks, *, limit, settings):
            del limit, settings
            return [
                IndexedCorpusTermSearchResult(
                    task=tasks[0],
                    term="first",
                    matches=[
                        _match("shared", source="general"),
                        _match("general-extra", source="general"),
                    ],
                ),
                IndexedCorpusTermSearchResult(
                    task=tasks[0],
                    term="second",
                    matches=[_match("general-second", source="general")],
                ),
                IndexedCorpusTermSearchResult(
                    task=tasks[1],
                    term="first",
                    matches=[
                        _match("shared", source="literary"),
                        _match("literary-only", source="literary"),
                        _match("literary-extra", source="literary"),
                    ],
                ),
            ]

        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sources = (
                IndexedCorpusSource("general", root / "general.sqlite3"),
                IndexedCorpusSource("literary", root / "literary.sqlite3"),
            )
            for source in sources:
                source.index_path.touch()
            provider = DefaultIndexedCorpusExampleProvider(
                sources,
                CorpusSearchSettings(100_000, 10.0, 1, False),
                search_corpora=search_corpora,
            )

            result = provider.lookup(
                CorpusExampleQuery(
                    terms=("first", "second"),
                    pos="Noun",
                    validation_mode="caller_owned",
                    max_results_per_source=1,
                )
            )

        self.assertEqual(
            [candidate.text for candidate in result.candidates],
            ["shared", "literary-only"],
        )
        reports = {report.source_id: report for report in result.source_reports}
        self.assertEqual(reports["general"].accepted_candidates, 1)
        self.assertEqual(reports["literary"].accepted_candidates, 1)
        self.assertEqual(reports["literary"].duplicate_candidates, 1)

    def test_global_limit_can_end_lookup_before_per_source_cap(self) -> None:
        def search_corpora(tasks, *, limit, settings):
            del limit, settings
            return [
                IndexedCorpusTermSearchResult(
                    task=task,
                    term="term",
                    matches=[_match(f"{task.label}-candidate", source=task.label)],
                )
                for task in tasks
            ]

        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sources = (
                IndexedCorpusSource("general", root / "general.sqlite3"),
                IndexedCorpusSource("literary", root / "literary.sqlite3"),
            )
            for source in sources:
                source.index_path.touch()
            result = DefaultIndexedCorpusExampleProvider(
                sources,
                CorpusSearchSettings(100_000, 10.0, 1, False),
                search_corpora=search_corpora,
            ).lookup(
                CorpusExampleQuery(
                    terms=("term",),
                    pos="Noun",
                    max_results=1,
                    validation_mode="caller_owned",
                    max_results_per_source=2,
                )
            )

        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.candidates[0].source_id, "general")


def _match(text: str, *, source: str) -> SearchResult:
    return SearchResult(
        example=Example(
            zh=text,
            en=f"{text} translation",
            source=source,
            ref=f"{source}:{text}",
        ),
        score=10.0,
        reasons=(),
    )


if __name__ == "__main__":
    unittest.main()
