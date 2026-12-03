"""Tests for sense-split preview reporting helpers."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from scripts.evaluation.preview_sense_split import (
    aggregate_counts,
    build_audit_buckets,
    disabled_bundle_payload,
    format_audit_report,
    format_text_report,
    source_balanced_search,
    collect_tatoeba_candidates,
)


class PreviewSenseSplitTests(unittest.TestCase):
    def test_tatoeba_candidates_use_explicit_source_and_profile_scope(self) -> None:
        source = SimpleNamespace(
            fetch_best_example=lambda term, pos, *, cache_scope, language_code: {
                "text": f"{term} sentence",
                "translation": f"{pos}:{cache_scope}:{language_code}",
            }
        )

        candidates = collect_tatoeba_candidates(["term"], "Verb", set(), source)

        self.assertEqual(candidates[0].zh, "term sentence")
        self.assertIn("profile:sense-split-preview", candidates[0].en)
        self.assertTrue(candidates[0].en.endswith(":cmn"))

    def test_disabled_character_senses_do_not_count_as_review(self) -> None:
        payload = disabled_bundle_payload(
            {
                "current_note_key": "剝␟剥␟character␟bō",
                "pos": "Character",
                "pos_key": "character",
                "pinyin": "bō",
            },
            "Character POS excluded from sense splitting",
            (
                SimpleNamespace(sense_index=1, definition="to peel"),
                SimpleNamespace(sense_index=2, definition="to strip"),
            ),
        )
        entries = [{"term": "剝", "bundles": [payload]}]

        aggregate = aggregate_counts(entries)
        buckets = build_audit_buckets(entries)
        text = format_text_report(entries, summary_only=True, audit_report=False)

        self.assertEqual(payload["sense_decision_counts"]["review"], 0)
        self.assertEqual(payload["sense_decision_counts"]["disabled"], 2)
        self.assertEqual(aggregate["review"], 0)
        self.assertEqual(aggregate["disabled"], 2)
        self.assertEqual(aggregate["disabled_bundles"], 1)
        self.assertEqual(buckets["review_senses"], [])
        self.assertIn("review=0", text)
        self.assertIn("disabled_senses=2", text)
        self.assertIn("disabled_bundles=1", text)

    def test_audit_buckets_surface_drop_review_and_weak_examples(self) -> None:
        report = [
            {
                "term": "term",
                "bundles": [
                    {
                        "pos": "Noun",
                        "split_disabled_reason": "",
                        "proposed": [
                            {
                                "sense_index": 1,
                                "definition": "a surname",
                                "decision": "drop",
                                "decision_reasons": ["surname-only sense"],
                                "chosen_example": None,
                            },
                            {
                                "sense_index": 2,
                                "definition": "strong; powerful",
                                "decision": "review",
                                "decision_reasons": ["weak sense evidence: single-keyword English overlap"],
                                "chosen_example": {
                                    "zh": "term sentence",
                                    "en": "A translated sentence.",
                                    "has_definition_affinity": False,
                                    "reused": True,
                                },
                            },
                            {
                                "sense_index": 3,
                                "definition": "rare meaning",
                                "decision": "review",
                                "decision_reasons": ["single-sense entry without matched corpus example"],
                                "chosen_example": None,
                            },
                            {
                                "sense_index": 4,
                                "definition": "unmatched meaning",
                                "decision": "review",
                                "decision_reasons": ["no scored examples available"],
                                "chosen_example": None,
                            },
                        ],
                    }
                ],
            }
        ]

        buckets = build_audit_buckets(report)

        self.assertEqual(len(buckets["dropped_senses"]), 1)
        self.assertEqual(len(buckets["review_senses"]), 3)
        self.assertEqual(len(buckets["review_no_example"]), 2)
        self.assertEqual(len(buckets["review_single_sense_no_example"]), 1)
        self.assertEqual(len(buckets["review_no_scored_examples"]), 1)
        self.assertEqual(len(buckets["review_weak_semantic_match"]), 1)
        self.assertEqual(len(buckets["review_no_definition_affinity"]), 1)
        self.assertEqual(len(buckets["review_reused_examples"]), 1)
        self.assertEqual(len(buckets["weak_multi_sense_candidates"]), 1)
        self.assertEqual(len(buckets["reused_examples"]), 1)

    def test_format_audit_report_includes_bucket_counts(self) -> None:
        lines = format_audit_report([
            {
                "term": "term",
                "bundles": [
                    {
                        "pos": "Noun",
                        "split_disabled_reason": "sense splitting disabled for Character POS",
                        "proposed": [],
                    }
                ],
            }
        ])

        text = "\n".join(lines)

        self.assertIn("=== Aggregate Audit ===", text)
        self.assertIn("split_disabled_bundles: 1", text)

    def test_source_balanced_search_fetches_each_corpus_key(self) -> None:
        class FakeSearcher:
            def __init__(self) -> None:
                self.calls: list[tuple[str, tuple[str, ...] | None]] = []

            def corpus_keys(self) -> list[str]:
                return ["unpc", "bwb"]

            def search(
                self,
                term: str,
                *,
                limit: int = 10,
                corpus_keys: list[str] | None = None,
            ) -> list[SimpleNamespace]:
                self.calls.append((term, tuple(corpus_keys) if corpus_keys else None))
                source = corpus_keys[0] if corpus_keys else "all"
                return [SimpleNamespace(zh=f"{source} zh", en=f"{source} en")]

        searcher = FakeSearcher()

        matches = source_balanced_search(searcher, "term", candidate_limit=5)

        self.assertEqual(searcher.calls, [("term", ("unpc",)), ("term", ("bwb",))])
        self.assertEqual([item.zh for item in matches], ["unpc zh", "bwb zh"])


if __name__ == "__main__":
    unittest.main()
