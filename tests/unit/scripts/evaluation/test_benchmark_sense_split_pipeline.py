"""Tests for the sense-split benchmark harness."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from anki_builder_app.content.llm.sense_fallback.models import (
    ExampleGenerationResult,
    ExampleJudgementResult,
    LlmGeneratedExampleCandidate,
    LlmJudgedExampleCandidate,
)
from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureKind,
)
from anki_builder_app.external.http import ExternalHttpResponse
from scripts.evaluation import benchmark_sense_split_pipeline as benchmark


class BenchmarkSenseSplitPipelineTests(unittest.TestCase):
    def test_sample_gold_file_loads(self) -> None:
        cases = benchmark.load_cases(benchmark.DEFAULT_INPUT)

        self.assertEqual(
            [case.case_id for case in cases],
            ["rentong-verb", "panjue-noun", "panjue-verb", "renwu-xuanang-idiom"],
        )
        self.assertEqual(cases[0].term, "\u8a8d\u540c")
        self.assertEqual(cases[0].expected_sense_count, 2)
        self.assertEqual(len(cases[0].labels), 3)
        self.assertEqual(cases[2].pos, "Verb")

    def test_regression_gold_file_loads(self) -> None:
        cases = benchmark.load_cases(Path("tests/fixtures/sense_split_gold_regression.jsonl"))

        self.assertEqual(
            [case.case_id for case in cases],
            ["gaishan-verb", "yanjiu-verb", "yanjiu-noun", "zhuchi-verb", "neijuan-noun"],
        )
        self.assertEqual(cases[3].expected_sense_count, 2)
        self.assertEqual(cases[3].search_cues, ("\u4e3b\u6301\u6703\u8b70", "\u4e3b\u6301\u6b63\u7fa9"))

    def test_auto_pos_filter_falls_back_to_substring_when_hanlp_missing(self) -> None:
        with patch.object(benchmark, "get_hanlp", return_value=None):
            config = benchmark.configure_pos_filter(SimpleNamespace(pos_filter="auto"))

        self.assertEqual(config.effective, "substring")
        self.assertFalse(config.hanlp_available)

        result = benchmark.candidate_matches_pos(
            "\u6211\u8a8d\u540c\u9019\u500b\u8aaa\u6cd5\u3002",
            "\u8a8d\u540c",
            card_pos="Verb",
            pos_filter=config,
        )

        self.assertTrue(result.accepted)
        self.assertEqual(result.status, "substring")

    def test_hanlp_pos_filter_accepts_matching_pos_and_rejects_mismatch(self) -> None:
        class FakePipeline:
            def __call__(self, _sentences, *, tasks):
                assert tasks == ["tok", "pos"]
                return {"tok": [["\u8a8d\u540c"]], "pos": [["VV"]]}

        config = benchmark.PosFilterConfig(
            requested="hanlp",
            effective="hanlp",
            hanlp_available=True,
            fallback_on_error=False,
            load_seconds=0.0,
        )
        with patch.object(benchmark, "get_hanlp", return_value=FakePipeline()):
            accepted = benchmark.candidate_matches_pos(
                "\u8a8d\u540c",
                "\u8a8d\u540c",
                card_pos="Verb",
                pos_filter=config,
            )
            rejected = benchmark.candidate_matches_pos(
                "\u8a8d\u540c",
                "\u8a8d\u540c",
                card_pos="Noun",
                pos_filter=config,
            )

        self.assertTrue(accepted.accepted)
        self.assertEqual(accepted.status, "hanlp")
        self.assertFalse(rejected.accepted)
        self.assertEqual(rejected.status, "hanlp_pos_mismatch")

    def test_summary_counts_timeouts_sources_and_pos_filter_statuses(self) -> None:
        summary = benchmark.summary_payload(
            [
                {
                    "case_timeout_reached": True,
                    "timings": [{"stage": "lookup_total", "seconds": 1.0}],
                    "sources": [
                        {
                            "missing": True,
                            "skipped": False,
                            "query_timeouts": 2,
                            "pos_filter_status_counts": {"substring": 2},
                        },
                        {
                            "missing": False,
                            "skipped": True,
                            "query_timeouts": 0,
                            "pos_filter_status_counts": {"hanlp": 1},
                        },
                    ],
                    "decisions": [
                        {"decision": "keep"},
                        {"decision": "review"},
                        {"decision": "drop"},
                    ],
                    "ratings": [
                        {"rating": {"decision": "accept"}},
                        {"rating": {"decision": "error"}},
                    ],
                    "split": {"actual_sense_count": 3},
                    "write_outcomes": [
                        {
                            "outcome": "active_corpus",
                            "active": True,
                            "active_corpus_gate": {"accepted": True, "status": "verb_surface_ok"},
                        },
                        {
                            "outcome": "suspended_unresolved",
                            "suspended": True,
                            "queue_required": True,
                            "active_corpus_gate": {
                                "accepted": False,
                                "status": "verb_nominalized_corpus_use",
                            },
                        },
                        {
                            "outcome": "suspended_unresolved",
                            "suspended": True,
                            "queue_required": True,
                            "drop_candidate_without_approval": True,
                        },
                    ],
                    "write_outcome_accuracy": {
                        "false_active_labeled_rejects": 1,
                        "active_labeled_outcomes": 2,
                        "active_labeled_correct": 1,
                    },
                    "fallback_summary": {
                        "fallback_attempt_count": 1,
                        "fallback_selected_count": 1,
                        "fallback_error_count": 0,
                        "fallback_generation_status_counts": {"ok": 1},
                        "fallback_judgement_decision_counts": {"llm_review_candidate": 1},
                    },
                    "accuracy": {},
                }
            ],
            elapsed=1.5,
        )

        self.assertEqual(summary["case_timeouts"], 1)
        self.assertEqual(summary["missing_source_reports"], 1)
        self.assertEqual(summary["skipped_source_reports"], 1)
        self.assertEqual(summary["query_timeout_reports"], 2)
        self.assertEqual(summary["pos_filter_status_counts"], {"hanlp": 1, "substring": 2})
        self.assertEqual(summary["decision_counts"], {"drop": 1, "keep": 1, "review": 1})
        self.assertEqual(summary["keep_or_review_decisions"], 2)
        self.assertEqual(summary["drop_decisions"], 1)
        self.assertEqual(summary["drop_decision_rate"], 1 / 3)
        self.assertEqual(summary["rating_count"], 2)
        self.assertEqual(summary["rating_decision_counts"], {"accept": 1, "error": 1})
        self.assertEqual(summary["rating_error_count"], 1)
        self.assertEqual(summary["split_family_created_cases"], 1)
        self.assertEqual(summary["split_family_created_rate"], 1.0)
        self.assertEqual(summary["write_outcome_counts"], {"active_corpus": 1, "suspended_unresolved": 2})
        self.assertEqual(summary["sense_write_outcomes"], 3)
        self.assertEqual(summary["active_sense_outcomes"], 1)
        self.assertEqual(summary["suspended_unresolved_outcomes"], 2)
        self.assertEqual(summary["suspended_unresolved_rate"], 2 / 3)
        self.assertEqual(summary["queue_required_outcomes"], 2)
        self.assertEqual(summary["mandatory_user_action_required"], 0)
        self.assertEqual(summary["drop_candidates_without_approval"], 1)
        self.assertEqual(summary["active_corpus_gate_blocked"], 1)
        self.assertEqual(
            summary["active_corpus_gate_status_counts"],
            {"verb_nominalized_corpus_use": 1, "verb_surface_ok": 1},
        )
        self.assertEqual(summary["false_active_labeled_rejects"], 1)
        self.assertEqual(summary["active_labeled_accuracy"], 0.5)
        self.assertEqual(summary["fallback_attempt_count"], 1)
        self.assertEqual(summary["fallback_selected_count"], 1)
        self.assertEqual(summary["fallback_error_count"], 0)
        self.assertEqual(summary["fallback_generation_status_counts"], {"ok": 1})
        self.assertEqual(summary["fallback_judgement_decision_counts"], {"llm_review_candidate": 1})

    def test_reject_label_fails_any_accept_decision(self) -> None:
        label = benchmark.ExampleLabel(zh="sentence", sense_index=1, decision="reject")

        self.assertFalse(
            benchmark.rating_matches_label(
                {"decision": "accept", "matched_sense_indices": [2], "best_sense_index": 2},
                label,
            )
        )
        self.assertTrue(
            benchmark.rating_matches_label(
                {"decision": "maybe", "matched_sense_indices": [1], "best_sense_index": 1},
                label,
            )
        )

    def test_format_markdown_includes_drop_and_rating_counts(self) -> None:
        text = benchmark.format_markdown(
            {
                "schema_version": "test",
                "environment": {"pos_filter": {}},
                "sources": [],
                "summary": {
                    "case_runs": 1,
                    "drop_decisions": 1,
                    "drop_decision_rate": 0.25,
                    "keep_or_review_decisions": 3,
                    "rating_count": 2,
                    "rating_error_count": 1,
                    "rating_labeled_candidates": 1,
                    "rating_correct": 0,
                    "split_family_created_rate": 1.0,
                    "sense_write_outcomes": 2,
                    "active_sense_outcomes": 1,
                    "suspended_unresolved_outcomes": 1,
                    "suspended_unresolved_rate": 0.5,
                    "queue_required_outcomes": 1,
                    "mandatory_user_action_required": 0,
                    "active_corpus_gate_blocked": 1,
                    "false_active_labeled_rejects": 1,
                    "active_labeled_accuracy": 0.0,
                    "fallback_attempt_count": 1,
                    "fallback_selected_count": 1,
                    "fallback_error_count": 0,
                    "corpus_provider_candidate_count": 3,
                    "corpus_provider_retained_candidate_count": 2,
                    "corpus_provider_sync_candidate_count": 1,
                    "corpus_provider_background_only_candidate_count": 1,
                    "corpus_provider_review_required_candidate_count": 1,
                    "corpus_provider_candidate_source_counts": {"corpus:MultiUN": 1, "corpus:zhwiki": 1},
                    "decision_counts": {"drop": 1, "keep": 2, "review": 1},
                    "write_outcome_counts": {"active_llm_fallback": 1, "suspended_unresolved": 1},
                    "fallback_generation_status_counts": {"ok": 1},
                    "fallback_judgement_decision_counts": {"llm_review_candidate": 1},
                    "rating_decision_counts": {"accept": 1, "error": 1},
                    "pos_filter_status_counts": {},
                    "timings": [],
                },
                "cases": [
                    {
                        "case": {"id": "case-a", "term": "word"},
                        "accuracy": {
                            "rating_label_count": 1,
                            "rated_labeled_candidates": 1,
                            "rating_correct": 0,
                            "missing_labeled_sentences": [],
                        },
                        "sources": [],
                        "decisions": [],
                        "candidate_count": 2,
                        "write_outcomes": [
                            {"sense_index": 1, "definition": "first", "outcome": "active_llm_fallback"},
                            {"sense_index": 2, "definition": "second", "outcome": "suspended_unresolved"},
                        ],
                        "write_outcome_summary": {
                            "active_sense_count": 1,
                            "suspended_unresolved_count": 1,
                            "queue_required_count": 1,
                            "mandatory_user_action_required_count": 0,
                            "active_corpus_gate_blocked_count": 1,
                            "write_outcome_counts": {"active_llm_fallback": 1, "suspended_unresolved": 1},
                        },
                        "write_outcome_accuracy": {
                            "false_active_labeled_rejects": 1,
                        },
                        "fallbacks": [
                            {
                                "sense_index": 1,
                                "generation": {"status": "ok"},
                                "judgement": {"status": "ok", "row_decision": "llm_review_candidate"},
                                "selected_candidate": {"zh": "generated sentence"},
                            }
                        ],
                        "fallback_summary": {
                            "fallback_attempt_count": 1,
                            "fallback_selected_count": 1,
                            "fallback_error_count": 0,
                            "fallback_generation_status_counts": {"ok": 1},
                            "fallback_judgement_decision_counts": {"llm_review_candidate": 1},
                        },
                        "ratings": [
                            {
                                "candidate_index": 1,
                                "accuracy": {
                                    "labeled": True,
                                    "correct": False,
                                    "expected_decision": "reject",
                                    "expected_sense_index": 1,
                                },
                                "rating": {
                                    "decision": "accept",
                                    "best_sense_index": 1,
                                    "matched_sense_indices": [1],
                                },
                            }
                        ],
                        "rating_summary": {
                            "rating_count": 2,
                            "rating_error_count": 1,
                            "rating_decision_counts": {"accept": 1, "error": 1},
                        },
                        "corpus_provider_probe": {
                            "summary": {
                                "candidate_count": 3,
                                "retained_candidate_count": 2,
                                "sync_candidate_count": 1,
                                "background_only_candidate_count": 1,
                                "review_required_candidate_count": 1,
                            }
                        },
                    }
                ],
            }
        )

        self.assertIn("drop_decisions: 1", text)
        self.assertIn("drop_decision_rate: 25.0%", text)
        self.assertIn("rating_error_count: 1", text)
        self.assertIn("split_family_created_rate: 100.0%", text)
        self.assertIn("suspended_unresolved_rate: 50.0%", text)
        self.assertIn("active_corpus_gate_blocked: 1", text)
        self.assertIn("false_active_labeled_rejects: 1", text)
        self.assertIn("fallback_attempt_count: 1", text)
        self.assertIn("fallback_selected_count: 1", text)
        self.assertIn("corpus_provider_candidates: 3", text)
        self.assertIn("## Corpus Provider Probe", text)
        self.assertIn("review_required_candidates: 1", text)
        self.assertIn("rating_labeled_candidates: 1", text)
        self.assertIn("## Write Outcomes", text)
        self.assertIn("## Fallback Generation", text)
        self.assertIn('"suspended_unresolved": 1', text)
        self.assertIn('"llm_review_candidate": 1', text)
        self.assertIn(
            "write outcomes: active=1 suspended_unresolved=1 queued_replacement=0 "
            "queue=1 user_action=0 gate_blocked=1 false_active_rejects=1",
            text,
        )
        self.assertIn("fallbacks: attempts=1 selected=1 errors=0", text)
        self.assertIn("## Rating Decisions", text)
        self.assertIn("labels=1 rated_labels=1 correct_labels=0 missing_labels=0", text)
        self.assertIn('rating decisions: {"accept": 1, "error": 1}', text)
        self.assertIn("corpus provider probe: candidates=3 retained=2 sync=1 background_only=1 review_required=1", text)
        self.assertIn("labeled rating wrong: candidate=1 expected=reject sense=1 got=accept", text)
        self.assertIn("write sense 1: active_llm_fallback - first (gate=- source=: queue=False)", text)
        self.assertIn("write sense 2: suspended_unresolved - second (gate=- source=: queue=False)", text)
        self.assertIn("fallback sense 1: generation=ok judgement=llm_review_candidate selected=True", text)

    def test_active_corpus_gate_rejects_common_verb_nominalizations(self) -> None:
        rentong = benchmark.BenchmarkCase(
            case_id="rentong",
            term="\u8a8d\u540c",
            traditional="\u8a8d\u540c",
            simplified="\u8ba4\u540c",
            pos="Verb",
            pinyin="",
            definitions=("to agree with",),
        )
        panjue = benchmark.BenchmarkCase(
            case_id="panjue",
            term="\u5224\u6c7a",
            traditional="\u5224\u6c7a",
            simplified="\u5224\u51b3",
            pos="Verb",
            pinyin="",
            definitions=("to judge a case",),
        )
        sense = benchmark.DefinitionSense(1, "definition")

        cases = [
            (rentong, "\u570b\u65d7\u7684\u8a8d\u540c\u9010\u6b65\u5efa\u7acb\u3002"),
            (rentong, "\u4ed6\u5f88\u6709\u8a8d\u540c\u611f\u3002"),
            (rentong, "\u6587\u5316\u8a8d\u540c\u662f\u91cd\u8981\u8b70\u984c\u3002"),
            (panjue, "\u6b64\u4e8b\u53ca\u4e4b\u5f8c\u7684\u4e00\u5be9\u7121\u7f6a\u5224\u6c7a\u5f15\u767c\u4e86\u722d\u8b70\u3002"),
            (panjue, "\u6b64\u9805\u5224\u6c7a\u5ba3\u5e03\u5f8c\uff0c\u516c\u53f8\u505c\u6b62\u63d0\u51fa\u8a34\u8a1f\u3002"),
            (panjue, "\u6cd5\u9662\u80fd\u5920\u4f5c\u51fa\u6700\u7d42\u7684\u5224\u6c7a\u3002"),
        ]

        for case, sentence in cases:
            with self.subTest(sentence=sentence):
                result = benchmark.active_corpus_gate_for_case(case, sense, sentence=sentence)

            self.assertFalse(result.accepted)
            self.assertEqual(result.status, "verb_nominalized_corpus_use")

    def test_active_corpus_gate_keeps_predicate_verbs_for_unseen_words(self) -> None:
        sense = benchmark.DefinitionSense(1, "definition")
        examples = [
            ("\u6539\u5584", "\u6539\u5584", "\u6539\u5584", "\u6211\u5011\u9700\u8981\u6539\u5584\u6d41\u7a0b\u3002"),
            ("\u7814\u7a76", "\u7814\u7a76", "\u7814\u7a76", "\u4ed6\u7814\u7a76\u9019\u500b\u554f\u984c\u591a\u5e74\u3002"),
            ("\u8a0e\u8ad6", "\u8a0e\u8ad6", "\u8ba8\u8bba", "\u4ed6\u5011\u8a0e\u8ad6\u4e86\u65b0\u8a08\u756b\u3002"),
            ("\u8a8d\u540c", "\u8a8d\u540c", "\u8ba4\u540c", "\u4ed6\u8a8d\u540c\u7684\u89c0\u9ede\u5f88\u6709\u8aaa\u670d\u529b\u3002"),
            ("\u5224\u6c7a", "\u5224\u6c7a", "\u5224\u51b3", "\u6cd5\u9662\u5224\u6c7a\u88ab\u544a\u6557\u8a34\u3002"),
        ]
        for term, traditional, simplified, sentence in examples:
            case = benchmark.BenchmarkCase(
                case_id=term,
                term=term,
                traditional=traditional,
                simplified=simplified,
                pos="Verb",
                pinyin="",
                definitions=("definition",),
            )
            with self.subTest(sentence=sentence):
                result = benchmark.active_corpus_gate_for_case(case, sense, sentence=sentence)

            self.assertTrue(result.accepted)
            self.assertEqual(result.status, "verb_surface_ok")

    def test_parse_opus_hits_extracts_result_rows(self) -> None:
        html = """
        <html><body>
        <div class="result">Query string: '&quot;\u4e3b\u6301&quot;'<br><b>2</b> hits found
        <table cellspacing="0"><caption></caption>
        <tr><td>6570166</td> <td>\u5c06\u7531 Riz Khan ( CNN \u56fd\u9645\u90e8 ) <b>\u4e3b\u6301</b> \uff0c\u4e3e\u884c\u4f1a\u8bae\u3002</td></tr>
        <tr><td>6632365</td> <td>\u7531\u4f11\u4f2f\u7279\u5148\u751f<b>\u4e3b\u6301</b>\uff0c\u4e3e\u884c\u534f\u5546\u3002</td></tr>
        </table></div>
        </body></html>
        """

        hits = benchmark.parse_opus_hits(html, corpus="MultiUN", query="\u4e3b\u6301")

        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0].ref, "6570166")
        self.assertEqual(hits[0].total_hits, 2)
        self.assertIn("Riz Khan", hits[0].zh)
        self.assertNotIn("<b>", hits[0].zh)

    def test_parse_opus_aligned_hits_extracts_zh_alignment(self) -> None:
        html = """
        <html><body>
        <div class="result">Query string: '&quot;hosted&quot; :ZH []'<br><b>1</b> hits found
        <table cellspacing="0"><caption></caption>
        <tr><td>3057054</td><td>He <b>hosted</b> a summit.</td></tr>
        <tr><th>zh</th><td bgcolor="#FFFF99">\u4ed6\u4e3b\u6301\u4e86\u4e00\u573a\u5cf0\u4f1a\u3002</td></tr>
        </table></div>
        </body></html>
        """

        hits = benchmark.parse_opus_aligned_hits(html, corpus="News-Commentary11", query="hosted")

        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].mode, "en_bridge")
        self.assertEqual(hits[0].en, "He hosted a summit.")
        self.assertEqual(hits[0].zh, "\u4ed6\u4e3b\u6301\u4e86\u4e00\u573a\u5cf0\u4f1a\u3002")

    def test_opus_english_bridge_queries_are_derived_from_definitions(self) -> None:
        case = benchmark.BenchmarkCase(
            case_id="host",
            term="\u4e3b\u6301",
            traditional="\u4e3b\u6301",
            simplified="",
            pos="Verb",
            pinyin="",
            definitions=("to maintain; to uphold; to sustain",),
        )
        source = _opus_source(http_client=FakeHttpClient())

        self.assertEqual(
            benchmark.opus_english_bridge_queries(case, source),
            ["maintain", "uphold", "sustain"],
        )

    def test_configured_sources_accepts_explicit_opus_label(self) -> None:
        with patch.object(
            benchmark.sys,
            "argv",
            [
                "benchmark",
                "--sources",
                "zhwiki,opus",
                "--opus-corpus",
                "MultiUN",
                "--opus-cache-dir",
                "runtime/test-opus-cache",
            ],
        ):
            args = benchmark.parse_args()

        http_client = FakeHttpClient()
        sources = benchmark.configured_sources(args, http_client)

        self.assertEqual([source.label for source in sources], ["zhwiki", "opus"])
        self.assertIsInstance(sources[1], benchmark.OpusCwbSource)
        self.assertEqual(sources[1].corpora, ("MultiUN",))
        self.assertEqual(sources[1].latency_class, "batch_background")
        self.assertIs(sources[1].http_client, http_client)

    def test_configured_sources_exposes_local_opus_and_wmt_aliases(self) -> None:
        with patch.object(
            benchmark.sys,
            "argv",
            [
                "benchmark",
                "--sources",
                "opus-local,wmt",
                "--opus-local-index",
                "runtime/opus.sqlite3",
                "--wmt-index",
                "runtime/wmt.sqlite3",
            ],
        ):
            args = benchmark.parse_args()

        sources = benchmark.configured_sources(args, FakeHttpClient())

        self.assertEqual([source.label for source in sources], ["opus-local", "wmt"])
        self.assertEqual([source.source_type for source in sources], ["local_opus_index", "local_wmt_index"])
        self.assertEqual([source.latency_class for source in sources], ["batch_background", "batch_background"])

    def test_preset_does_not_override_explicit_equals_style_flags(self) -> None:
        with patch.object(
            benchmark.sys,
            "argv",
            [
                "benchmark",
                "--preset",
                "pressure-90",
                "--sources=zhwiki",
                "--source-scheduling=sequential",
                "--max-duration-seconds=120",
            ],
        ):
            args = benchmark.parse_args()

        self.assertEqual(args.sources, "zhwiki")
        self.assertEqual(args.source_scheduling, "sequential")
        self.assertEqual(args.max_duration_seconds, 120.0)
        self.assertTrue(args.run_rater)
        self.assertTrue(args.run_fallback)

    def test_acceptance_profile_sets_regression_thresholds_without_overriding_explicit_flags(self) -> None:
        with patch.object(
            benchmark.sys,
            "argv",
            [
                "benchmark",
                "--acceptance-profile",
                "regression",
                "--max-query-timeout-reports=3",
            ],
        ):
            args = benchmark.parse_args()

        self.assertEqual(args.max_query_timeout_reports, 3)
        self.assertEqual(args.max_case_timeouts, 0)
        self.assertEqual(args.max_drop_decision_rate, 0.0)
        self.assertEqual(args.min_split_family_created_rate, 1.0)

    def test_collect_opus_cwb_candidates_uses_cache_and_projects_example_fields(self) -> None:
        html = """
        <html><body>
        <div class="result">Query string: '&quot;\u4f18\u5316&quot;'<br><b>1</b> hits found
        <table cellspacing="0"><caption></caption>
        <tr><td>99</td><td>\u6211\u4eec\u9700\u8981\u7ee7\u7eed<b>\u4f18\u5316</b>\u5de5\u4f5c\u6d41\u7a0b\uff0c\u63d0\u9ad8\u670d\u52a1\u8d28\u91cf\u3002</td></tr>
        </table></div>
        </body></html>
        """
        case = benchmark.BenchmarkCase(
            case_id="optimize",
            term="\u512a\u5316",
            traditional="\u512a\u5316",
            simplified="\u4f18\u5316",
            pos="Verb",
            pinyin="",
            definitions=("to improve; to optimize",),
        )
        with TemporaryDirectory() as temp_dir:
            source = _opus_source(
                http_client=FakeHttpClient(),
                cache_dir=Path(temp_dir),
                english_bridge=False,
            )
            for query in benchmark.opus_query_terms_for_case(case, include_cues=False):
                cache_path = benchmark.opus_cache_file(
                    source.cache_dir,
                    source.base_url,
                    "MultiUN",
                    query,
                    source.showmax,
                    lang="zh",
                    alg="",
                )
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(html, encoding="utf-8")

            report, candidates = benchmark.collect_opus_cwb_candidates(
                case,
                source,
                benchmark.PosFilterConfig("substring", "substring", False, False, 0.0),
                set(),
                case_deadline=0.0,
            )

        self.assertEqual(report["cache_hits"], len(benchmark.opus_query_terms_for_case(case, include_cues=False)))
        self.assertEqual(report["cache_misses"], 0)
        self.assertEqual(report["accepted_candidates"], 1)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].source, "opus:MultiUN")
        self.assertEqual(candidates[0].corpus_group, "opus")
        payload = benchmark.candidate_payload(candidates[0])
        self.assertEqual(payload["example_source"], "corpus")
        self.assertEqual(payload["example_flag"], "MultiUN")

    def test_fetch_opus_html_uses_shared_transport_deadline_and_atomic_cache(self) -> None:
        http_client = FakeHttpClient(
            response=ExternalHttpResponse(
                status_code=200,
                body="<html>response</html>".encode(),
                encoding="utf-8",
                headers=(),
            )
        )
        with TemporaryDirectory() as temp_dir:
            source = _opus_source(
                http_client=http_client,
                cache_dir=Path(temp_dir),
                english_bridge=False,
            )

            first = benchmark.fetch_opus_html(
                source,
                "MultiUN",
                "query",
                lang="zh",
                deadline_monotonic=123.0,
            )
            second = benchmark.fetch_opus_html(
                source,
                "MultiUN",
                "query",
                lang="zh",
                deadline_monotonic=456.0,
            )

        self.assertEqual(first, ("<html>response</html>", False))
        self.assertEqual(second, ("<html>response</html>", True))
        self.assertEqual(len(http_client.requests), 1)
        request = http_client.requests[0]
        self.assertEqual(request.provider_id, "opus-cwb-benchmark")
        self.assertEqual(request.operation, "corpus_query")
        self.assertEqual(request.deadline_monotonic, 123.0)
        self.assertEqual(request.headers, {"User-Agent": "test"})

    def test_fetch_opus_html_classifies_unknown_encoding(self) -> None:
        source = _opus_source(
            http_client=FakeHttpClient(
                response=ExternalHttpResponse(
                    status_code=200,
                    body=b"response",
                    encoding="not-a-real-codec",
                    headers=(),
                )
            )
        )

        with TemporaryDirectory() as temp_dir:
            source = benchmark.replace(source, cache_dir=Path(temp_dir))
            with self.assertRaises(ExternalCallError) as captured:
                benchmark.fetch_opus_html(
                    source,
                    "MultiUN",
                    "query",
                    lang="zh",
                    deadline_monotonic=None,
                )

        self.assertEqual(
            captured.exception.kind,
            ExternalCallFailureKind.INVALID_RESPONSE,
        )

    def test_run_opus_query_preserves_typed_transport_failure(self) -> None:
        failure = ExternalCallError(
            provider_id="opus-cwb-benchmark",
            operation="corpus_query",
            kind=ExternalCallFailureKind.REJECTED,
            message="rejected",
            retryable=True,
            status_code=503,
        )
        with TemporaryDirectory() as temp_dir:
            source = _opus_source(
                http_client=FakeHttpClient(error=failure),
                cache_dir=Path(temp_dir),
            )
            report, hits = benchmark.run_opus_query(
                source,
                corpus="MultiUN",
                query="query",
                mode="zh",
                case_deadline=0.0,
            )

        self.assertEqual(hits, [])
        self.assertEqual(report["status"], "error")
        self.assertEqual(report["failure_kind"], "rejected")
        self.assertTrue(report["retryable"])
        self.assertEqual(report["provider_operation"], "corpus_query")
        self.assertEqual(report["http_status"], 503)

    def test_run_opus_query_does_not_swallow_programming_errors(self) -> None:
        with TemporaryDirectory() as temp_dir:
            source = _opus_source(
                http_client=FakeHttpClient(error=RuntimeError("programming error")),
                cache_dir=Path(temp_dir),
            )
            with self.assertRaisesRegex(RuntimeError, "programming error"):
                benchmark.run_opus_query(
                    source,
                    corpus="MultiUN",
                    query="query",
                    mode="zh",
                    case_deadline=0.0,
                )

    def test_opus_source_rejects_invalid_transport_settings(self) -> None:
        base = _opus_source(http_client=FakeHttpClient())
        invalid_values = (
            {"timeout": 0},
            {"timeout": float("inf")},
            {"delay": -1},
            {"delay": float("nan")},
            {"base_url": " "},
            {"showmax": 0},
            {"user_agent": " "},
            {"max_candidates": 0},
            {"max_english_queries": 0},
        )
        for values in invalid_values:
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    benchmark.replace(base, **values)

    def test_corpus_provider_probe_marks_sync_and_background_candidates(self) -> None:
        case = benchmark.BenchmarkCase(
            case_id="lookup",
            term="\u6539\u5584",
            traditional="\u6539\u5584",
            simplified="",
            pos="Verb",
            pinyin="",
            definitions=("to improve",),
        )
        sources = (
            benchmark.CorpusSource(
                "zhwiki",
                Path("runtime/missing-zhwiki.sqlite3"),
                benchmark.ChineseOnlyIndexedCorpusSearcher,
                latency_class="sync",
                source_type="sqlite_index",
            ),
            _opus_source(http_client=FakeHttpClient(), english_bridge=False),
        )
        candidates = [
            _candidate("\u6211\u5011\u9700\u8981\u6539\u5584\u6d41\u7a0b\u3002", source="zhwiki", corpus_group="zhwiki"),
            _candidate("\u4ed6\u5011\u6539\u5584\u4e86\u670d\u52d9\u54c1\u8cea\u3002", source="opus:MultiUN", corpus_group="opus"),
        ]

        probe = benchmark.corpus_provider_probe_payload(
            case,
            sources,
            candidates,
            [
                {
                    "source": "zhwiki",
                    "source_type": "sqlite_index",
                    "latency_class": "sync",
                    "accepted_candidates": 1,
                },
                {
                    "source": "opus",
                    "source_type": "opus_cwb",
                    "latency_class": "batch_background",
                    "background": True,
                    "accepted_candidates": 1,
                },
            ],
            source_latency_classes={"zhwiki": "sync", "opus": "batch_background"},
            candidate_limit=5,
        )

        self.assertEqual(probe["contract_version"], benchmark.CORPUS_PROVIDER_CONTRACT_VERSION)
        self.assertEqual(probe["scope"], "generic_add_edit_corpus_lookup")
        policies = {policy["source"]: policy for policy in probe["source_policies"]}
        self.assertTrue(policies["zhwiki"]["allowed_in_sync_path"])
        self.assertFalse(policies["zhwiki"]["requires_review_before_auto_apply"])
        self.assertFalse(policies["opus"]["allowed_in_sync_path"])
        self.assertTrue(policies["opus"]["background_only"])
        sync_candidate, background_candidate = probe["candidates"]
        self.assertEqual(sync_candidate["add_edit_policy"], "sync_candidate")
        self.assertFalse(sync_candidate["requires_review_before_auto_apply"])
        self.assertEqual(background_candidate["example_source"], "corpus")
        self.assertEqual(background_candidate["example_flag"], "MultiUN")
        self.assertEqual(background_candidate["add_edit_policy"], "background_review_candidate")
        self.assertTrue(background_candidate["requires_review_before_auto_apply"])
        self.assertEqual(probe["summary"]["sync_candidate_count"], 1)
        self.assertEqual(probe["summary"]["background_only_candidate_count"], 1)
        self.assertEqual(probe["summary"]["review_required_candidate_count"], 1)

    def test_summary_includes_corpus_provider_probe_counts(self) -> None:
        summary = benchmark.summary_payload(
            [
                {
                    "timings": [],
                    "sources": [],
                    "decisions": [],
                    "ratings": [],
                    "write_outcomes": [],
                    "accuracy": {},
                    "corpus_provider_probe": {
                        "summary": {
                            "candidate_count": 3,
                            "retained_candidate_count": 2,
                            "sync_candidate_count": 1,
                            "background_only_candidate_count": 1,
                            "review_required_candidate_count": 1,
                            "candidate_source_counts": {"corpus:MultiUN": 1, "corpus:zhwiki": 1},
                        }
                    },
                }
            ],
            elapsed=0.5,
        )

        self.assertEqual(summary["corpus_provider_candidate_count"], 3)
        self.assertEqual(summary["corpus_provider_retained_candidate_count"], 2)
        self.assertEqual(summary["corpus_provider_sync_candidate_count"], 1)
        self.assertEqual(summary["corpus_provider_background_only_candidate_count"], 1)
        self.assertEqual(summary["corpus_provider_review_required_candidate_count"], 1)
        self.assertEqual(summary["corpus_provider_candidate_source_counts"], {"corpus:MultiUN": 1, "corpus:zhwiki": 1})

    def test_background_source_collection_runs_after_foreground_and_dedupes(self) -> None:
        class ForegroundSearcher:
            last_search_timed_out = False

            def __init__(self, _path, settings):
                self.settings = settings

            def search(self, _term, *, limit, corpus_keys=None):
                del limit, corpus_keys
                return [_match("\u6211\u5011\u9700\u8981\u6539\u5584\u6d41\u7a0b\u3002", "zhwiki")]

        class BackgroundSearcher:
            last_search_timed_out = False

            def __init__(self, _path, settings):
                self.settings = settings

            def search(self, _term, *, limit, corpus_keys=None):
                del limit, corpus_keys
                return [
                    _match("\u6211\u5011\u9700\u8981\u6539\u5584\u6d41\u7a0b\u3002", "wmt"),
                    _match("\u4ed6\u5011\u6539\u5584\u4e86\u670d\u52d9\u54c1\u8cea\u3002", "wmt"),
                ]

        case = benchmark.BenchmarkCase(
            case_id="improve",
            term="\u6539\u5584",
            traditional="\u6539\u5584",
            simplified="",
            pos="Verb",
            pinyin="",
            definitions=("to improve",),
        )
        with TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            foreground_index = temp_path / "zhwiki.sqlite3"
            background_index = temp_path / "wmt.sqlite3"
            foreground_index.touch()
            background_index.touch()
            sources = (
                benchmark.CorpusSource(
                    "zhwiki",
                    foreground_index,
                    ForegroundSearcher,
                    latency_class="sync",
                    source_type="sqlite_index",
                ),
                benchmark.CorpusSource(
                    "wmt",
                    background_index,
                    BackgroundSearcher,
                    latency_class="batch_background",
                    source_type="local_wmt_index",
                ),
            )
            candidates, reports = benchmark.collect_candidates(
                case,
                sources,
                SimpleNamespace(
                    source_scheduling="background",
                    background_workers=1,
                    background_wait_seconds=0.0,
                    progress=False,
                    max_results_per_source=10,
                    candidate_limit=10,
                    source_balanced=False,
                    max_corpus_keys_per_source=0,
                ),
                benchmark.PosFilterConfig("substring", "substring", False, False, 0.0),
                [],
                case_deadline=0.0,
            )

        self.assertEqual([candidate.zh for candidate in candidates], [
            "\u6211\u5011\u9700\u8981\u6539\u5584\u6d41\u7a0b\u3002",
            "\u4ed6\u5011\u6539\u5584\u4e86\u670d\u52d9\u54c1\u8cea\u3002",
        ])
        background_report = next(report for report in reports if report["source"] == "wmt")
        self.assertTrue(background_report["background"])
        self.assertTrue(background_report["started_before_foreground"])
        self.assertTrue(background_report["completed_after_foreground"])
        self.assertEqual(background_report["background_local_accepted_candidates"], 2)
        self.assertEqual(background_report["post_background_duplicate_candidates"], 1)
        self.assertEqual(background_report["accepted_candidates"], 1)

    def test_write_outcomes_suspend_unrated_senses_after_rater_runs(self) -> None:
        case = benchmark.BenchmarkCase(
            case_id="case-a",
            term="\u6539\u5584",
            traditional="\u6539\u5584",
            simplified="",
            pos="Verb",
            pinyin="",
            definitions=("first", "second"),
            labels=(benchmark.ExampleLabel(zh="\u4ed6\u6539\u5584\u4e86\u6d41\u7a0b\u3002", sense_index=2, decision="reject"),),
        )
        senses = benchmark.split_definition_senses(["first", "second"])
        choices = (
            SimpleNamespace(
                sense_index=1,
                chosen=_candidate("\u6211\u5011\u8981\u6539\u5584\u6d41\u7a0b\u3002"),
                reason="matched scored corpus example",
            ),
            SimpleNamespace(
                sense_index=2,
                chosen=_candidate("\u4ed6\u6539\u5584\u4e86\u6d41\u7a0b\u3002"),
                reason="matched scored corpus example",
            ),
        )
        decisions = (
            SimpleNamespace(sense=senses[0], decision="keep", reasons=("matched scored corpus example",)),
            SimpleNamespace(sense=senses[1], decision="keep", reasons=("matched scored corpus example",)),
        )
        ratings = [
            {
                "candidate_index": 2,
                "candidate": {"zh": "\u4ed6\u6539\u5584\u4e86\u6d41\u7a0b\u3002", "source": "zhwiki"},
                "rating": {
                    "decision": "accept",
                    "confidence": 0.9,
                    "sense_score": 0.9,
                    "pos_score": 0.9,
                    "usefulness_score": 0.9,
                    "matched_sense_indices": [2],
                    "best_sense_index": 2,
                },
            }
        ]

        outcomes = benchmark.write_outcomes_payload(case, senses, choices, decisions, ratings)
        accuracy = benchmark.write_outcome_accuracy_payload(case, outcomes)

        self.assertEqual([outcome["outcome"] for outcome in outcomes], ["suspended_unresolved", "active_corpus"])
        self.assertTrue(outcomes[0]["queue_required"])
        self.assertEqual(outcomes[1]["rating_candidate_index"], 2)
        self.assertEqual(accuracy["false_active_labeled_rejects"], 1)
        self.assertEqual(accuracy["active_labeled_outcomes"], 1)

    def test_write_outcomes_suspend_matched_only_contextual_ratings(self) -> None:
        case = benchmark.BenchmarkCase(
            case_id="case-a",
            term="\u6539\u5584",
            traditional="\u6539\u5584",
            simplified="",
            pos="Verb",
            pinyin="",
            definitions=("first", "second"),
        )
        senses = benchmark.split_definition_senses(["first", "second"])
        choices = (
            SimpleNamespace(
                sense_index=1,
                chosen=_candidate("\u6211\u5011\u8981\u6539\u5584\u6d41\u7a0b\u3002"),
                reason="matched scored corpus example",
            ),
        )
        decisions = (
            SimpleNamespace(sense=senses[0], decision="keep", reasons=("matched scored corpus example",)),
        )
        ratings = [
            contextual_rating_report(
                "\u6211\u5011\u8981\u6539\u5584\u6d41\u7a0b\u3002",
                matched=[1, 2],
                best=2,
                sense_score=0.95,
                confidence=0.95,
            )
        ]

        outcomes = benchmark.write_outcomes_payload(case, senses, choices, decisions, ratings)

        self.assertEqual(outcomes[0]["outcome"], "suspended_unresolved")
        self.assertIn("contextual rating matched this sense but chose a different best sense", outcomes[0]["reasons"])

    def test_write_outcomes_suspend_low_score_contextual_ratings(self) -> None:
        case = benchmark.BenchmarkCase(
            case_id="case-a",
            term="\u6539\u5584",
            traditional="\u6539\u5584",
            simplified="",
            pos="Verb",
            pinyin="",
            definitions=("first",),
        )
        senses = benchmark.split_definition_senses(["first"])
        choices = (
            SimpleNamespace(
                sense_index=1,
                chosen=_candidate("\u6211\u5011\u8981\u6539\u5584\u6d41\u7a0b\u3002"),
                reason="matched scored corpus example",
            ),
        )
        decisions = (
            SimpleNamespace(sense=senses[0], decision="keep", reasons=("matched scored corpus example",)),
        )
        ratings = [
            contextual_rating_report(
                "\u6211\u5011\u8981\u6539\u5584\u6d41\u7a0b\u3002",
                matched=[1],
                best=1,
                sense_score=0.84,
                confidence=0.95,
            )
        ]

        outcomes = benchmark.write_outcomes_payload(case, senses, choices, decisions, ratings)

        self.assertEqual(outcomes[0]["outcome"], "suspended_unresolved")
        self.assertIn("contextual rating below threshold: sense_score<0.85", outcomes[0]["reasons"])

    def test_accepted_rating_reports_selects_best_scored_candidate(self) -> None:
        reports = [
            contextual_rating_report(
                "\u4f4e\u5206\u4f8b\u53e5",
                matched=[1],
                best=1,
                sense_score=0.86,
                usefulness_score=0.7,
                rank_score=100.0,
            ),
            contextual_rating_report(
                "\u9ad8\u5206\u4f8b\u53e5",
                matched=[1],
                best=1,
                sense_score=0.95,
                usefulness_score=0.9,
                rank_score=10.0,
            ),
        ]

        accepted = benchmark.accepted_rating_reports_by_sense(reports)

        self.assertEqual(accepted[1]["candidate"]["zh"], "\u9ad8\u5206\u4f8b\u53e5")

    def test_rating_candidate_pool_prioritizes_choice_candidates_and_dedupes(self) -> None:
        chosen = _candidate("\u9078\u4e2d\u4f8b\u53e5", source="zhwiki")
        displayed = _candidate("\u986f\u793a\u4f8b\u53e5", source="general")
        global_high = _candidate("\u5168\u5c40\u4f8b\u53e5", source="general")
        global_high.rank_score = 99.0
        duplicate = _candidate("\u986f\u793a\u4f8b\u53e5", source="general")
        choices = (
            SimpleNamespace(sense_index=1, chosen=chosen, candidates=(displayed, duplicate)),
        )

        pool = benchmark.rating_candidate_pool(choices, [global_high, duplicate], limit=5)

        self.assertEqual([candidate.zh for candidate in pool], ["\u9078\u4e2d\u4f8b\u53e5", "\u986f\u793a\u4f8b\u53e5", "\u5168\u5c40\u4f8b\u53e5"])

    def test_rate_candidates_uses_cache_for_successful_ratings(self) -> None:
        case = benchmark.BenchmarkCase(
            case_id="case-a",
            term="\u6539\u5584",
            traditional="\u6539\u5584",
            simplified="",
            pos="Verb",
            pinyin="",
            definitions=("first",),
        )
        senses = benchmark.split_definition_senses(["first"])
        candidate = _candidate("\u6211\u5011\u8981\u6539\u5584\u6d41\u7a0b\u3002")
        choices = (SimpleNamespace(sense_index=1, chosen=candidate, candidates=()),)
        args = SimpleNamespace(
            max_rated_candidates=1,
            rater_provider="ollama",
            rater_model="model-a",
            rater_temperature=0.0,
            rater_top_p=0.2,
            rater_top_k=1,
            rater_seed=7,
            rater_num_predict=512,
            rater_thinking=False,
        )
        cache: dict[str, dict] = {}
        timings: list[dict] = []
        with TemporaryDirectory() as directory:
            cache_path = Path(directory) / "ratings.json"
            first_rater = FakeContextualRater(
                benchmark.ContextualSenseRating(
                    decision="accept",
                    confidence=0.95,
                    sense_score=0.95,
                    pos_score=0.95,
                    usefulness_score=0.95,
                    contextual_meaning_en="improve",
                    matched_sense_indices=(1,),
                    best_sense_index=1,
                    reason="clear",
                )
            )
            first = benchmark.rate_candidates(
                case,
                senses,
                choices,
                [candidate],
                first_rater,
                args,
                timings,
                case_deadline=0.0,
                rater_cache=cache,
                rater_cache_path=cache_path,
            )
            second_rater = ExplodingContextualRater()
            second = benchmark.rate_candidates(
                case,
                senses,
                choices,
                [candidate],
                second_rater,
                args,
                timings,
                case_deadline=0.0,
                rater_cache=cache,
                rater_cache_path=cache_path,
            )
            self.assertTrue(cache_path.exists())

        self.assertFalse(first[0]["cached"])
        self.assertTrue(second[0]["cached"])
        self.assertEqual(first_rater.calls, 1)
        self.assertEqual(second_rater.calls, 0)

    def test_write_outcomes_use_selected_llm_fallback_for_unresolved_sense(self) -> None:
        case = benchmark.BenchmarkCase(
            case_id="idiom",
            term="\u4eba\u7269\u8ed2\u6602",
            traditional="\u4eba\u7269\u8ed2\u6602",
            simplified="\u4eba\u7269\u8f69\u6602",
            pos="Idiom",
            pinyin="",
            definitions=("of impressive appearance",),
        )
        senses = benchmark.split_definition_senses(["of impressive appearance"])
        choices = (
            SimpleNamespace(sense_index=1, chosen=None, reason="no scored examples available"),
        )
        decisions = (
            SimpleNamespace(sense=senses[0], decision="review", reasons=("no scored examples available",)),
        )
        fallback_reports = [
            {
                "sense_index": 1,
                "selected_candidate": {
                    "zh": "\u4ed6\u4eba\u7269\u8ed2\u6602\uff0c\u8209\u6b62\u4e0d\u4fd7\u3002",
                    "reason": "natural idiom usage",
                },
            }
        ]

        outcomes = benchmark.write_outcomes_payload(case, senses, choices, decisions, [], fallback_reports)

        self.assertEqual(outcomes[0]["outcome"], "active_llm_fallback")
        self.assertTrue(outcomes[0]["active"])
        self.assertEqual(outcomes[0]["candidate"]["source"], "llm")
        self.assertEqual(outcomes[0]["candidate"]["example_flag"], "LLM-generated")
        self.assertTrue(outcomes[0]["queue_required"])
        self.assertEqual(outcomes[0]["write_preview"]["example_source"], "llm")
        self.assertIn("sense-split-llm-fallback", outcomes[0]["write_preview"]["tags"])
        self.assertIn("judged generated fallback example", outcomes[0]["reasons"])

    def test_write_outcomes_queue_background_candidates_instead_of_activating(self) -> None:
        case = benchmark.BenchmarkCase(
            case_id="improve",
            term="\u6539\u5584",
            traditional="\u6539\u5584",
            simplified="",
            pos="Verb",
            pinyin="gai3 shan4",
            definitions=("to improve",),
        )
        senses = benchmark.split_definition_senses(["to improve"])
        choices = (
            SimpleNamespace(
                sense_index=1,
                chosen=_candidate(
                    "\u4ed6\u5011\u6539\u5584\u4e86\u670d\u52d9\u54c1\u8cea\u3002",
                    source="wmt",
                    corpus_group="wmt",
                ),
                reason="matched scored corpus example",
            ),
        )
        decisions = (
            SimpleNamespace(sense=senses[0], decision="keep", reasons=("matched scored corpus example",)),
        )

        outcomes = benchmark.write_outcomes_payload(
            case,
            senses,
            choices,
            decisions,
            [],
            source_latency_classes={"wmt": "batch_background"},
        )

        self.assertEqual(outcomes[0]["outcome"], "queued_corpus_replacement_candidate")
        self.assertFalse(outcomes[0]["active"])
        self.assertTrue(outcomes[0]["suspended"])
        self.assertTrue(outcomes[0]["queue_required"])
        self.assertEqual(outcomes[0]["candidate_latency_class"], "batch_background")
        self.assertEqual(outcomes[0]["write_preview"]["example_source"], "corpus")
        self.assertEqual(outcomes[0]["write_preview"]["example_flag"], "WMT")
        self.assertIn("sense-split-needs-corpus-replacement", outcomes[0]["write_preview"]["tags"])

    def test_acceptance_gates_report_threshold_failures_without_enforcement(self) -> None:
        gates = benchmark.acceptance_gates_payload(
            SimpleNamespace(
                enforce_acceptance_gates=False,
                max_false_active=0,
                max_suspended_unresolved_rate=0.25,
                max_query_timeout_reports=-1,
                min_active_labeled_accuracy=0.8,
                max_drop_candidates_without_approval=0,
                max_drop_decision_rate=0.0,
                max_case_timeouts=-1,
                max_fallback_error_count=-1,
                min_split_family_created_rate=1.0,
                min_fallback_selected_rate=0.75,
            ),
            {
                "false_active_labeled_rejects": 1,
                "suspended_unresolved_rate": 0.5,
                "query_timeout_reports": 4,
                "active_labeled_accuracy": 0.75,
                "drop_candidates_without_approval": 0,
                "drop_decision_rate": 0.0,
                "case_timeouts": 0,
                "fallback_error_count": 0,
                "split_family_created_rate": 1.0,
                "fallback_attempt_count": 2,
                "fallback_selected_count": 1,
            },
        )

        self.assertFalse(gates["passed"])
        self.assertFalse(gates["enforced"])
        self.assertEqual(
            [check["name"] for check in gates["checks"] if check["enabled"] and not check["passed"]],
            [
                "false_active_labeled_rejects",
                "suspended_unresolved_rate",
                "active_labeled_accuracy",
                "fallback_selected_rate",
            ],
        )
        self.assertEqual(gates["failure_count"], 4)
        self.assertEqual([check["name"] for check in gates["failed_checks"]], [
            "false_active_labeled_rejects",
            "suspended_unresolved_rate",
            "active_labeled_accuracy",
            "fallback_selected_rate",
        ])

    def test_dry_run_rater_uses_gold_labels(self) -> None:
        case = benchmark.BenchmarkCase(
            case_id="rated",
            term="\u6539\u5584",
            traditional="\u6539\u5584",
            simplified="",
            pos="Verb",
            pinyin="",
            definitions=("to improve",),
            labels=(
                benchmark.ExampleLabel(
                    zh="\u6211\u5011\u9700\u8981\u6539\u5584\u6d41\u7a0b\u3002",
                    sense_index=1,
                    decision="accept",
                ),
            ),
        )
        rater = benchmark.DryRunContextualSenseRater([case])

        rating = rater.rate(
            term=case.term,
            simplified=case.simplified,
            pos=case.pos,
            pinyin=case.pinyin,
            sentence="\u6211\u5011\u9700\u8981\u6539\u5584\u6d41\u7a0b\u3002",
            source="zhwiki",
            senses=(benchmark.ContextualSense(index=1, definition="to improve"),),
        )

        self.assertEqual(rating.decision, "accept")
        self.assertEqual(rating.matched_sense_indices, (1,))

    def test_run_case_uses_dry_run_fallback_for_zero_corpus_sense(self) -> None:
        case = benchmark.BenchmarkCase(
            case_id="idiom",
            term="\u4eba\u7269\u8ed2\u6602",
            traditional="\u4eba\u7269\u8ed2\u6602",
            simplified="\u4eba\u7269\u8f69\u6602",
            pos="Idiom",
            pinyin="ren2 wu4 xuan1 ang2",
            definitions=("of impressive appearance",),
            expected_sense_count=1,
        )

        report = benchmark.run_case(
            case,
            (),
            SimpleNamespace(
                source_scheduling="sequential",
                case_timeout_seconds=0.0,
                show_candidates=5,
                definition_affinity_weight=1.0,
                require_affinity_for_multi_sense=False,
                provider_probe_candidates=5,
                max_rated_candidates=0,
                fallback_candidate_count=2,
            ),
            rater=None,
            fallback_provider=benchmark.DryRunSenseFallbackProvider(),
            pos_filter=benchmark.PosFilterConfig("substring", "substring", False, False, 0.0),
            repeat_index=1,
        )

        self.assertEqual(report["candidate_count"], 0)
        self.assertEqual(report["fallback_summary"]["fallback_attempt_count"], 1)
        self.assertEqual(report["fallback_summary"]["fallback_selected_count"], 1)
        self.assertEqual(report["write_outcomes"][0]["outcome"], "active_llm_fallback")
        self.assertEqual(report["write_outcomes"][0]["candidate"]["example_source"], "llm")
        self.assertEqual(report["write_outcomes"][0]["candidate"]["example_flag"], "LLM-generated")

    def test_generate_fallback_examples_uses_provider_for_unresolved_outcomes(self) -> None:
        case = benchmark.BenchmarkCase(
            case_id="idiom",
            term="\u4eba\u7269\u8ed2\u6602",
            traditional="\u4eba\u7269\u8ed2\u6602",
            simplified="\u4eba\u7269\u8f69\u6602",
            pos="Idiom",
            pinyin="ren2 wu4 xuan1 ang2",
            definitions=("of impressive appearance",),
        )
        senses = benchmark.split_definition_senses(["of impressive appearance"])
        provider = FakeFallbackProvider()
        timings: list[dict] = []

        reports = benchmark.generate_fallback_examples(
            case,
            senses,
            [
                {
                    "sense_index": 1,
                    "outcome": "suspended_unresolved",
                    "active": False,
                    "queue_required": True,
                    "candidate": None,
                }
            ],
            provider,
            SimpleNamespace(fallback_candidate_count=2),
            timings,
            case_deadline=0.0,
        )

        self.assertEqual(len(reports), 1)
        self.assertEqual(provider.generated_tasks[0].term, "\u4eba\u7269\u8ed2\u6602")
        self.assertEqual(provider.generated_counts, [2])
        self.assertEqual(provider.judged_tasks[0].sense_index, 1)
        self.assertEqual(reports[0]["generation"]["status"], "ok")
        self.assertEqual(reports[0]["judgement"]["row_decision"], "llm_review_candidate")
        self.assertEqual(reports[0]["selected_candidate"]["source"], "llm")
        self.assertEqual(timings[0]["stage"], "llm_fallback")


def contextual_rating_report(
    zh: str,
    *,
    matched: list[int],
    best: int | None,
    decision: str = "accept",
    confidence: float = 0.95,
    sense_score: float = 0.95,
    pos_score: float = 0.95,
    usefulness_score: float = 0.95,
    rank_score: float = 1.0,
) -> dict:
    return {
        "candidate_index": 1,
        "candidate": {
            "zh": zh,
            "source": "zhwiki",
            "corpus_group": "zhwiki",
            "score": rank_score,
            "rank_score": rank_score,
        },
        "rating": {
            "decision": decision,
            "confidence": confidence,
            "sense_score": sense_score,
            "pos_score": pos_score,
            "usefulness_score": usefulness_score,
            "matched_sense_indices": matched,
            "best_sense_index": best,
        },
    }


def _candidate(zh: str, *, source: str = "zhwiki", corpus_group: str = "zhwiki") -> SimpleNamespace:
    return SimpleNamespace(
        zh=zh,
        en="",
        source=source,
        corpus_group=corpus_group,
        lookup_term="word",
        score=1.0,
        rank_score=1.0,
        affinity_score=0.0,
        affinity_reason="",
        has_definition_affinity=False,
        reason="",
        ref="",
    )


def _match(zh: str, source: str) -> SimpleNamespace:
    return SimpleNamespace(
        zh=zh,
        en="",
        source=source,
        score=1.0,
        reasons=("test match",),
        example=SimpleNamespace(ref="ref"),
    )


class FakeHttpClient:
    def __init__(
        self,
        *,
        response: ExternalHttpResponse | None = None,
        error: Exception | None = None,
    ) -> None:
        self.response = response or ExternalHttpResponse(200, b"", "utf-8", ())
        self.error = error
        self.requests = []

    def execute(self, request):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return self.response


def _opus_source(
    *,
    http_client,
    cache_dir: Path | None = None,
    english_bridge: bool = True,
) -> benchmark.OpusCwbSource:
    return benchmark.OpusCwbSource(
        label="opus",
        latency_class="batch_background",
        corpora=("MultiUN",),
        cache_dir=cache_dir or Path("runtime/test-opus-cache"),
        base_url=benchmark.OPUS_CQP_URL,
        showmax=25,
        delay=0.0,
        timeout=30.0,
        user_agent="test",
        include_cue_queries=False,
        english_bridge=english_bridge,
        english_queries=(),
        max_english_queries=6,
        max_candidates=8,
        http_client=http_client,
    )


class FakeFallbackProvider:
    def __init__(self) -> None:
        self.generated_tasks = []
        self.generated_counts = []
        self.judged_tasks = []

    def generate_examples(self, task, *, candidate_count=4, deadline_monotonic=None) -> ExampleGenerationResult:
        self.generated_tasks.append(task)
        self.generated_counts.append(candidate_count)
        return ExampleGenerationResult(
            status="ok",
            candidates=(
                LlmGeneratedExampleCandidate(
                    zh="\u4ed6\u4eba\u7269\u8ed2\u6602\uff0c\u8209\u6b62\u4e0d\u4fd7\u3002",
                    rationale="natural idiom usage",
                    register="idiom",
                ),
            ),
        )

    def judge_examples(self, task, generation, *, deadline_monotonic=None) -> ExampleJudgementResult:
        self.judged_tasks.append(task)
        return ExampleJudgementResult(
            status="ok",
            row_decision="llm_review_candidate",
            row_reason="useful generated idiom example",
            candidates=(
                LlmJudgedExampleCandidate(
                    zh=generation.candidates[0].zh,
                    decision="review_candidate",
                    sense_match_score=0.9,
                    pos_match_score=0.9,
                    naturalness_score=0.9,
                    study_value_score=0.8,
                    ambiguity_score=0.1,
                    reason="natural idiom usage",
                ),
            ),
        )


class FakeContextualRater:
    def __init__(self, rating: benchmark.ContextualSenseRating) -> None:
        self.rating = rating
        self.calls = 0

    def rate(self, **_kwargs) -> benchmark.ContextualSenseRating:
        self.calls += 1
        return self.rating


class ExplodingContextualRater:
    def __init__(self) -> None:
        self.calls = 0

    def rate(self, **_kwargs) -> benchmark.ContextualSenseRating:
        self.calls += 1
        raise AssertionError("cached rating should avoid provider call")


if __name__ == "__main__":
    unittest.main()
