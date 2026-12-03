"""The offline benchmark must expose missing evidence, not manufacture success."""

from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from anki_builder_app.content.corpora.example_retrieval import CorpusExampleCandidate
from anki_builder_app.content.corpora.index import iter_query_candidates
from anki_builder_app.content.examples.beginner import INITIAL_BEGINNER_POLICY
from scripts.beginner_example_selector import (
    DIMENSIONS,
    SOURCES,
    calibrate,
    capture,
    check_splits,
    digest,
    evaluate,
    metrics,
    replay,
    review_sheet,
    row_id,
    selection_source_hashes,
)
from scripts.corpus_release import create_manifest
from tests.helpers.beginner_corpus import corpus_index


def case(term="喝水", split="development"):
    rows = [
        {
            "id": i + 1,
            "source_id": "general",
            "corpus_key": "unpc",
            "corpus_name": "UNPC",
            "line_no": i + 1,
            "zh": f"第{i}章：大家一起{term}。",
            "en": "A chapter.",
        }
        for i in range(14)
    ]
    rows.append(
        {
            "id": 15,
            "source_id": "general",
            "corpus_key": "bwb",
            "corpus_name": "BWB",
            "line_no": 1,
            "zh": f"我想{term}。",
            "en": "An everyday sentence.",
        }
    )
    return {
        "id": f"{term}-verb",
        "forms": [term],
        "sense": "fixture sense",
        "siblings": [],
        "pos": "Verb",
        "split": split,
        "rows": rows,
        "candidate_limit": 500,
        "frequency_counts": {"我": 1000, "想": 1000},
        "release_id": "a" * 64,
        "tatoeba_status": "miss",
        "tatoeba": [],
        "pos_tags": {
            r["zh"]: [[r["zh"].partition(term)[0], "NN"], [term, "VV"], ["。", "PU"]]
            for r in rows
        },
    }


def labels(document):
    return {
        "capture_sha256": digest(document),
        "review_status": "independently_reviewed",
        "prior_sample_ids": {
            c["id"]: [row_id(row) for row in c["rows"]] for c in document["cases"]
        },
        "cases": {
            c["id"]: {
                row_id(r): {
                    d: "yes" if r["corpus_key"] == "bwb" else "no" for d in DIMENSIONS
                }
                for r in c["rows"]
            }
            for c in document["cases"]
        },
    }


class BeginnerSelectorBenchmarkTests(unittest.TestCase):
    def test_real_sql_replay_exposes_short_sentence_loss_and_keeps_twelve(self):
        control = case()
        original = deepcopy(control)
        result = replay(control, INITIAL_BEGINNER_POLICY)
        good = row_id(control["rows"][-1])
        self.assertNotIn(good, result["old_beginner"]["retrieved_ids"])
        self.assertEqual(result["beginner"]["selected_ids"][0], good)
        self.assertTrue(result["pos_verified"])
        self.assertEqual(len(result["beginner"]["selected_ids"]), 12)
        self.assertEqual(control, original)

    def test_synthetic_success_and_unknown_evidence_do_not_qualify(self):
        document = {"provenance": "constructed", "cases": [case("学习", "heldout")]}
        judgment = labels(document)
        result = evaluate(document, judgment, INITIAL_BEGINNER_POLICY)
        self.assertTrue(result["heldout_improved"])
        self.assertFalse(result["quality_gate_passed"])
        self.assertFalse(result["source_compatible"])
        document["provenance"] = "immutable_release_capture"
        document["cases"][0]["pos_tags"] = {}
        judgment["capture_sha256"] = digest(document)
        result = evaluate(document, judgment, INITIAL_BEGINNER_POLICY)
        self.assertFalse(result["quality_gate_passed"])
        self.assertFalse(result["cases"][0]["pos_verified"])

    def test_incomplete_heldout_labels_leave_improvement_and_nonregression_unknown(self):
        document = {"provenance": "constructed", "cases": [case("学习", "heldout")]}
        judgment = labels(document)
        judgment["cases"]["学习-verb"].clear()

        result = evaluate(document, judgment, INITIAL_BEGINNER_POLICY)

        self.assertFalse(result["heldout_fully_judged"])
        self.assertIsNone(result["heldout_improved"])
        self.assertIsNone(result["coverage_and_meaning_nonregression"])
        self.assertFalse(result["quality_gate_passed"])

    def test_definite_meaning_regression_is_reported_despite_unknown_labels(self):
        document = {"provenance": "constructed", "cases": [case("学习", "heldout")]}
        judgment = labels(document)
        selection = replay(document["cases"][0], INITIAL_BEGINNER_POLICY)
        old_top3 = selection["old_beginner"]["selected_ids"][:3]
        new_top3 = selection["beginner"]["selected_ids"][:3]
        for key in set(old_top3 + new_top3):
            judgment["cases"]["学习-verb"][key] = dict.fromkeys(DIMENSIONS, "yes")
        added = next(key for key in new_top3 if key not in old_top3)
        judgment["cases"]["学习-verb"][added]["sense"] = "no"
        judgment["cases"]["学习-verb"][added]["alignment"] = "unknown"

        result = evaluate(document, judgment, INITIAL_BEGINNER_POLICY)

        self.assertFalse(result["heldout_fully_judged"])
        self.assertIsNone(result["heldout_improved"])
        self.assertFalse(result["coverage_and_meaning_nonregression"])
        self.assertEqual(
            result["cases"][0]["variants"]["beginner"][
                "meaning_alignment_unknown_at3"
            ],
            0,
        )
        self.assertFalse(result["quality_gate_passed"])

    def test_unknown_old_meaning_can_explain_observed_new_error(self):
        document = {"provenance": "constructed", "cases": [case("学习", "heldout")]}
        judgment = labels(document)
        selection = replay(document["cases"][0], INITIAL_BEGINNER_POLICY)
        old_top3 = selection["old_beginner"]["selected_ids"][:3]
        new_top3 = selection["beginner"]["selected_ids"][:3]
        for key in set(old_top3 + new_top3):
            judgment["cases"]["学习-verb"][key] = dict.fromkeys(DIMENSIONS, "yes")
        added = next(key for key in new_top3 if key not in old_top3)
        removed = next(key for key in old_top3 if key not in new_top3)
        judgment["cases"]["学习-verb"][added]["sense"] = "no"
        judgment["cases"]["学习-verb"][removed]["alignment"] = "unknown"

        result = evaluate(document, judgment, INITIAL_BEGINNER_POLICY)

        self.assertIsNone(result["coverage_and_meaning_nonregression"])
        self.assertEqual(
            result["cases"][0]["variants"]["old_beginner"][
                "meaning_alignment_unknown_at3"
            ],
            1,
        )

    def test_replay_retains_captured_source_with_no_matching_rows(self):
        control = case()
        control["inventory"] = {"general": ["unpc", "bwb"], "literary": ["mac"]}
        replayed = replay(control, INITIAL_BEGINNER_POLICY)
        for mode in ("old_beginner", "beginner"):
            reports = {
                report["source_id"]: report
                for report in replayed[mode]["source_reports"]
            }
            self.assertIn("literary", reports)
            self.assertEqual(reports["literary"]["accepted_candidates"], 0)
            self.assertEqual(reports["literary"]["error"], "")
            self.assertFalse(reports["literary"]["missing"])

    def test_replay_reports_translation_supply_without_treating_missing_as_mistranslated(self):
        control = case()
        for row in control["rows"][:-1]:
            row["en"] = ""
        replayed = replay(control, INITIAL_BEGINNER_POLICY)
        selection = replayed["beginner"]
        self.assertEqual(selection["retrieved_with_translation_count"], 1)
        self.assertEqual(selection["selected_with_translation_count"], 1)
        self.assertGreater(len(selection["retrieved_ids"]), 1)
        reported = metrics(selection, {})
        self.assertEqual(reported["retrieved_with_translation_count"], 1)
        self.assertIsNone(reported["usable_at3"])

    def test_missing_or_partial_labels_are_not_negative_or_fully_judged(self):
        selection = {
            "selected_ids": ["a", "b"],
            "retrieved_ids": ["a", "b"],
            "elapsed_seconds": 0,
        }
        result = metrics(selection, {"a": {"complete": "no"}})
        self.assertIsNone(result["usable_at3"])
        self.assertIsNone(result["chinese_usable_at3"])
        self.assertIsNone(result["known_good_top12_recall"])

    def test_missing_english_keeps_bilingual_gate_unknown_but_reports_chinese_quality(self):
        selection = {
            "selected_ids": ["a", "b", "c"],
            "retrieved_ids": ["a", "b", "c"],
            "elapsed_seconds": 0,
        }
        chinese_dimensions = tuple(d for d in DIMENSIONS if d != "alignment")
        labels = {
            key: {**{d: "yes" for d in chinese_dimensions}, "alignment": "unknown"}
            for key in ("a", "b", "c")
        }
        labels["b"]["beginner"] = "no"
        result = metrics(selection, labels)
        self.assertIsNone(result["usable_at3"])
        self.assertEqual(result["chinese_usable_at3"], 2 / 3)
        self.assertEqual(result["alignment_unknown_at3"], 3)

    def test_development_calibration_ignores_heldout_judgments(self):
        document = {
            "provenance": "constructed",
            "cases": [case(), case("学习", "heldout")],
        }
        judgment = labels(document)
        first = calibrate(document, judgment)
        judgment["cases"]["学习-verb"] = {}
        second = calibrate(document, judgment)
        self.assertEqual(asdict(first), asdict(second))
        self.assertLessEqual(first.corpus_weight, 0.1)
        self.assertEqual(
            first.corpus_weight, 0.0
        )  # Equal outcomes prefer less source bias.
        self.assertEqual(
            dict(first.corpus_priors), {"bwb": 0.5, "unpc": 0.5}
        )  # Too few independent terms.
        development_row = row_id(document["cases"][0]["rows"][0])
        judgment["cases"]["喝水-verb"][development_row]["complete"] = "yes"
        revised = calibrate(document, judgment)
        self.assertNotEqual(first.version, revised.version)

    def test_split_leakage_and_unbound_judgments_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "leaks"):
            check_splits([case(), dict(case(split="heldout"), id="second")])
        document = {"cases": [case()]}
        with self.assertRaisesRegex(ValueError, "exact capture"):
            calibrate(document, {"cases": {}})

    def test_sufficient_development_judgments_produce_smoothed_source_preferences(self):
        cases = [case(term) for term in ("学习", "喝水", "吃饭")]
        for control in cases:
            exemplar = control["rows"][-1]
            for number in range(2, 6):
                row = dict(
                    exemplar,
                    id=14 + number,
                    line_no=number,
                    zh=f"我想{control['forms'][0]}{number}次。",
                )
                control["rows"].append(row)
                control["pos_tags"][row["zh"]] = [
                    ["我想", "NN"],
                    [control["forms"][0], "VV"],
                    ["。", "PU"],
                ]
        document = {"provenance": "constructed", "cases": cases}
        policy = calibrate(document, labels(document))
        priors = dict(policy.corpus_priors)
        self.assertAlmostEqual(priors["bwb"], 5 / 7)
        self.assertAlmostEqual(priors["unpc"], 2 / 7)
        self.assertLessEqual(policy.corpus_weight, 0.1)
        judgment = labels(document)
        # Favorable top-result judgments cannot create a source prior when that
        # corpus was not represented in the independent source sample.
        for control in cases:
            judgment["prior_sample_ids"][control["id"]] = [
                row_id(row) for row in control["rows"] if row["corpus_key"] == "unpc"
            ]
        sampled_policy = calibrate(document, judgment)
        self.assertNotIn("bwb", dict(sampled_policy.corpus_priors))
        self.assertAlmostEqual(dict(sampled_policy.corpus_priors)["unpc"], 0.5)

    def test_sparse_source_does_not_gain_a_bonus_over_equally_poor_reviewed_sources(self):
        cases = [case(term) for term in ("学习", "喝水", "吃饭")]
        for control in cases:
            exemplar = control["rows"][-1]
            for number in range(2, 6):
                extra = dict(
                    exemplar,
                    id=100 + number,
                    line_no=number,
                    zh=f"我想{control['forms'][0]}{number}次。",
                )
                control["rows"].append(extra)
                control["pos_tags"][extra["zh"]] = [
                    ["我想", "NN"], [control["forms"][0], "VV"], ["。", "PU"],
                ]
            control["rows"].append(dict(
                exemplar,
                id=200,
                source_id="literary",
                corpus_key="mac",
                line_no=1,
                zh=f"我想{control['forms'][0]}一本书。",
            ))
            control["pos_tags"][control["rows"][-1]["zh"]] = [
                ["我想", "NN"], [control["forms"][0], "VV"], ["。", "PU"],
            ]
        document = {"provenance": "constructed", "cases": cases}
        judgment = labels(document)
        for ratings in judgment["cases"].values():
            for dimensions in ratings.values():
                for dimension in DIMENSIONS:
                    dimensions[dimension] = "no"

        policy = calibrate(document, judgment)

        self.assertEqual(dict(policy.corpus_priors), {"bwb": 0.5, "mac": 0.5, "unpc": 0.5})

    def test_review_defaults_to_blinded_development_rows_without_changing_capture(self):
        document = {"cases": [case(), case("学习", "heldout")]}
        original = deepcopy(document)
        sheet = review_sheet(document)
        self.assertEqual(set(sheet["cases"]), {"喝水-verb"})
        self.assertEqual(sheet["capture_sha256"], digest(document))
        self.assertEqual(sheet["review_status"], "unreviewed")
        for label in sheet["cases"]["喝水-verb"].values():
            self.assertEqual(set(label), {"text", "translation", *DIMENSIONS})
        self.assertEqual(document, original)

    def test_heldout_review_requires_frozen_policy_and_clean_full_split(self):
        document = {"cases": [case(), case("学习", "heldout")]}
        with self.assertRaisesRegex(ValueError, "explicit frozen policy"):
            review_sheet(document, split="heldout")
        policy = replace(
            INITIAL_BEGINNER_POLICY, version="frozen-test-policy", corpus_weight=0
        )
        sheet = review_sheet(document, split="heldout", policy=policy)
        self.assertEqual(set(sheet["cases"]), {"学习-verb"})
        self.assertEqual(sheet["policy"], asdict(policy))
        expected = replay(document["cases"][1], policy)["beginner"]["selected_ids"]
        self.assertTrue(set(expected).issubset(sheet["cases"]["学习-verb"]))
        document["cases"][1]["rows"].append(document["cases"][0]["rows"][0])
        with self.assertRaisesRegex(ValueError, "leaks"):
            review_sheet(document, split="heldout", policy=policy)

    def test_review_includes_recorded_tatoeba_with_omitted_default_fields(self):
        control = case()
        control["tatoeba"] = [
            {
                "text": "我想喝水。",
                "translation": "I would like water.",
                "source_id": "tatoeba",
                "source": "Tatoeba",
                "lookup_term": "喝水",
                "example_source": "Tatoeba",
                "example_flag": "",
                "source_type": "api",
                "latency_class": "sync",
            }
        ]
        # A different text avoids deduplication against the indexed fixture.
        control["tatoeba"][0]["text"] = "你想喝水吗？"
        sheet = review_sheet({"cases": [control]})
        self.assertTrue(
            any(
                label["translation"] == "I would like water."
                for label in sheet["cases"]["喝水-verb"].values()
            )
        )

    def test_beginner_replay_keeps_translated_duplicate_and_visible_fallback(self):
        control = case()
        for row in control["rows"]:
            row["en"] = ""
        duplicate = {
            "text": control["rows"][-1]["zh"],
            "translation": "I want to drink water.",
            "source_id": "tatoeba", "source": "Tatoeba",
            "lookup_term": "喝水", "example_source": "Tatoeba",
            "example_flag": "", "source_type": "api", "latency_class": "sync",
        }
        control["tatoeba"] = [duplicate]
        selected = replay(control, INITIAL_BEGINNER_POLICY)["beginner"]
        duplicate_id = digest(asdict(CorpusExampleCandidate(**duplicate)))
        self.assertIn(duplicate_id, selected["retrieved_ids"])
        self.assertGreater(selected["selected_with_translation_count"], 0)

        control["tatoeba"][0]["text"] = "第九十九章：" + "很久以前大家一起喝水。" * 20
        long_id = digest(asdict(CorpusExampleCandidate(**control["tatoeba"][0])))
        fallback = replay(control, INITIAL_BEGINNER_POLICY)["beginner"]
        self.assertIn(long_id, fallback["retrieved_ids"])
        self.assertEqual(fallback["selected_ids"][-1], long_id)

    def test_beginner_replay_deduplicates_script_variants_as_whole_records(self):
        control = case()
        control["rows"] = control["rows"][-1:]
        control["rows"][-1]["zh"] = "我每天愛喝水。"
        control["rows"][-1]["en"] = ""
        duplicate = {
            "text": "我每天爱喝水。", "translation": "I love drinking water every day.",
            "source_id": "tatoeba", "source": "Tatoeba", "lookup_term": "喝水",
            "example_source": "Tatoeba", "example_flag": "", "source_type": "api", "latency_class": "sync",
        }
        control["tatoeba"] = [duplicate]
        output = replay(control, INITIAL_BEGINNER_POLICY)
        original_id = row_id(control["rows"][-1])
        replacement_id = digest(asdict(CorpusExampleCandidate(**duplicate)))
        self.assertNotIn(original_id, output["beginner"]["retrieved_ids"])
        self.assertIn(replacement_id, output["beginner"]["retrieved_ids"])
        self.assertIn(original_id, output["advanced"]["retrieved_ids"])

    def test_capture_reads_verified_release_and_leaves_tags_unverified(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            built = corpus_index(
                root / "input", {"bwb": [("我想喝水。", "I want water.")]}
            )
            release = root / "release"
            release.mkdir()
            for source in SOURCES:
                shutil.copyfile(built, release / f"{source}_index.sqlite3")
            with sqlite3.connect(release / "word_frequency.sqlite3") as connection:
                connection.execute(
                    "CREATE TABLE word_frequency (term TEXT PRIMARY KEY, count INTEGER)"
                )
                connection.executemany(
                    "INSERT INTO word_frequency VALUES (?, ?)",
                    [("我", 100), ("想", 100), ("你", 500)],
                )
            create_manifest(release, release / "corpus-release.json")
            query = {
                k: v
                for k, v in case().items()
                if k in {"id", "forms", "sense", "siblings", "pos", "split"}
            }
            captured = capture(release, [query])
            self.assertEqual(captured["provenance"], "immutable_release_capture")
            self.assertEqual(captured["source_timeout_seconds"], 10.0)
            self.assertEqual(captured["keyed_timeout_seconds"], 10.0)
            self.assertEqual(captured["source_sha256"], selection_source_hashes())
            self.assertEqual(len(captured["cases"][0]["rows"]), 5)
            self.assertEqual(
                [report["status"] for report in captured["cases"][0]["capture_query_reports"]["general"]],
                ["complete", "complete"],
            )
            self.assertEqual(captured["cases"][0]["capture_phase_status"]["general"], {
                "baseline_unpartitioned": "complete", "beginner_keyed": "complete",
            })
            self.assertEqual(
                captured["cases"][0]["frequency_counts"], {"我": 100, "想": 100}
            )
            self.assertEqual(captured["cases"][0]["pos_tags"], {})
            self.assertEqual(captured["cases"][0]["tatoeba_status"], "not_captured")
            stale = deepcopy(captured)
            stale["source_sha256"]["anki_builder_app/content/corpora/index.py"] = "0" * 64
            with self.assertRaisesRegex(ValueError, "captured selector source"):
                review_sheet(stale)
            with self.assertRaisesRegex(ValueError, "captured selector source"):
                calibrate(stale, labels(stale))
            self.assertFalse(evaluate(stale, labels(stale), INITIAL_BEGINNER_POLICY)["source_compatible"])
            snapshot = capture(release, [query], local_snapshot=True)
            self.assertEqual(snapshot["provenance"], "local_index_snapshot")
            self.assertEqual(snapshot["release_id"], "")
            self.assertEqual(
                snapshot["cases"][0]["frequency_tokenizers"],
                ["old_beginner", "chinese_beginner_v1"],
            )
            longer = capture(
                release, [query], local_snapshot=True,
                source_timeout_seconds=30, keyed_timeout_seconds=60,
            )
            self.assertEqual(longer["source_timeout_seconds"], 30)
            self.assertEqual(longer["keyed_timeout_seconds"], 60)
            with self.assertRaisesRegex(ValueError, "source timeout"):
                capture(release, [query], source_timeout_seconds=0)
            with self.assertRaisesRegex(ValueError, "keyed timeout"):
                capture(release, [query], keyed_timeout_seconds=0)
            recorded_tatoeba = {
                "text": "你想喝水吗？",
                "translation": "Would you like some water?",
                "source_id": "tatoeba",
                "source": "Tatoeba",
                "lookup_term": "喝水",
                "example_source": "Tatoeba",
                "example_flag": "",
                "source_type": "api",
                "latency_class": "sync",
            }
            self.assertTrue(replay(captured["cases"][0], INITIAL_BEGINNER_POLICY)["frequency_verified"])
            injected_later = deepcopy(captured["cases"][0])
            injected_later["tatoeba"] = [recorded_tatoeba]
            self.assertFalse(replay(injected_later, INITIAL_BEGINNER_POLICY)["frequency_verified"])
            with_tatoeba = capture(
                release,
                [query | {"tatoeba_status": "hit", "tatoeba": [recorded_tatoeba]}],
            )["cases"][0]
            self.assertEqual(with_tatoeba["tatoeba"], [recorded_tatoeba])
            self.assertEqual(with_tatoeba["frequency_counts"]["你"], 500)
            self.assertTrue(replay(with_tatoeba, INITIAL_BEGINNER_POLICY)["frequency_verified"])
            (release / "general_index.sqlite3-journal").touch()
            with self.assertRaisesRegex(ValueError, "active journal"):
                capture(release, [query], local_snapshot=True)

    def test_capture_retains_rows_from_interrupted_query_and_reports_partial_source(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            built = corpus_index(root / "input", {
                "bwb": [
                    ("我想喝水。", "I want water."),
                    ("你想喝水吗？", "Would you like water?"),
                ]
            })
            release = root / "release"
            release.mkdir()
            for source in SOURCES:
                shutil.copyfile(built, release / f"{source}_index.sqlite3")
            with sqlite3.connect(release / "word_frequency.sqlite3") as connection:
                connection.execute(
                    "CREATE TABLE word_frequency (term TEXT PRIMARY KEY, count INTEGER)"
                )
            query = {
                key: value for key, value in case().items()
                if key in {"id", "forms", "sense", "siblings", "pos", "split"}
            }
            calls = [0]

            def interrupted_once(*args, **kwargs):
                rows = iter_query_candidates(*args, **kwargs)
                if calls[0] == 0:
                    calls[0] += 1
                    yield next(iter(rows))
                    raise sqlite3.OperationalError("interrupted")
                yield from rows

            with patch(
                "scripts.beginner_example_selector.iter_query_candidates",
                side_effect=interrupted_once,
            ):
                captured = capture(release, [query], local_snapshot=True)["cases"][0]

            self.assertEqual(captured["capture_source_status"]["general"], "timeout_partial")
            self.assertEqual(captured["capture_phase_status"]["general"], {
                "baseline_unpartitioned": "timeout_partial", "beginner_keyed": "complete",
            })
            self.assertEqual(captured["capture_query_reports"]["general"][0]["status"], "timeout_partial")
            self.assertEqual(captured["capture_query_reports"]["general"][0]["phase"], "baseline_unpartitioned")
            self.assertEqual(captured["capture_query_reports"]["general"][0]["rows_yielded"], 1)
            self.assertIsNone(captured["capture_query_reports"]["general"][0]["corpus_key"])
            self.assertEqual(captured["capture_query_reports"]["general"][1]["phase"], "beginner_keyed")
            self.assertEqual(captured["capture_query_reports"]["general"][1]["rows_yielded"], 2)
            self.assertEqual(len(captured["capture_query_reports"]["general"]), 2)
            self.assertTrue(all(
                captured["capture_source_status"][source] == "complete"
                for source in SOURCES if source != "general"
            ))
            self.assertEqual(
                [row["zh"] for row in captured["rows"] if row["source_id"] == "general"],
                ["我想喝水。", "你想喝水吗？"],
            )


if __name__ == "__main__":
    unittest.main()
