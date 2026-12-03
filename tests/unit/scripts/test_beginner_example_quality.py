"""Offline selection preserves action data and poor fallback coverage."""

from dataclasses import replace
import unittest

from scripts.beginner_example_quality import (
    diverse_shortlist,
    corpus_preference_rank,
    validate_corpus_preferences,
    apply_review,
    balanced_pool,
    baseline,
    evaluate,
    evaluate_recorded,
    fast_rank,
    fast_warnings,
    load_cases,
    report,
    review_batch,
    upstream_retrieval_controls,
)
from scripts.beginner_example_review import DIMENSIONS, ReviewOutcome


class BeginnerQualityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = {case.id: case for case in load_cases()}
        cls.case = cls.cases["constructed-jingtu-figurative"]

    def test_real_baseline_workflow_retains_query_caps_and_advanced_order(self):
        advanced, limit = baseline(self.case, "advanced")
        self.assertEqual(limit, 12)
        self.assertEqual(
            [r.candidate.id for r in advanced],
            [
                "title",
                "fragment",
                "credits",
                "latin",
                "mismatch",
                "name",
                "unknown-translation",
                "slogan",
                "fiction-00",
                "fiction-01",
                "fiction-02",
                "fiction-03",
            ],
        )
        beginner, limit = baseline(self.case, "beginner")
        self.assertEqual(limit, 30)
        self.assertEqual(beginner[0].candidate.id, "title")
        self.assertEqual(len(beginner), 12)
        self.assertEqual(
            {r.candidate.source for r in beginner}, {"general", "literary"}
        )

    def test_balancing_recovers_later_sources_without_mutating_candidates(self):
        pool = balanced_pool(self.case)
        self.assertEqual(len(pool), 30)
        self.assertEqual(
            {r.source for r in pool}, {"general", "literary", "zhwiki", "mnbvc", "wmt"}
        )
        self.assertIn("peace", {r.id for r in pool})
        self.assertTrue(all(row in self.case.candidates for row in pool))
        ranked = fast_rank(self.case, pool)
        self.assertEqual({r.candidate.id for r in ranked}, {r.id for r in pool})
        for item in ranked:
            self.assertIs(
                item.candidate, next(row for row in pool if row.id == item.candidate.id)
            )

    def test_rules_detect_fragments_and_mixed_names_but_do_not_claim_semantic_review(
        self,
    ):
        rows = {r.id: r for r in self.case.candidates}
        self.assertIn(
            "fragment or missing sentence ending", fast_warnings(rows["fragment"])
        )
        self.assertIn(
            "possible attribution, title or metadata", fast_warnings(rows["credits"])
        )
        self.assertIn("heavy foreign text or names", fast_warnings(rows["latin"]))
        # Important limitation: a fluent wrong translation evades cheap rules.
        self.assertEqual(fast_warnings(rows["mismatch"]), ())
        self.assertEqual(fast_warnings(rows["traditional"]), ())

    def test_failed_or_negative_review_keeps_twelve_original_candidates_with_warnings(
        self,
    ):
        ranked = fast_rank(self.case, balanced_pool(self.case))
        for status in ("timeout", "overloaded", "user_busy", "invalid", "unavailable"):
            result = apply_review(ranked, ReviewOutcome(status))
            self.assertEqual(len(result), 12)
            self.assertEqual(
                {r.candidate for r in result}, {r.candidate for r in ranked[:12]}
            )
            self.assertTrue(all(r.warnings and not r.preferred for r in result))
        negative = {
            r.candidate.id: dict.fromkeys(DIMENSIONS, "no") for r in ranked[:12]
        }
        result = apply_review(ranked, ReviewOutcome("reviewed", negative))
        self.assertEqual(len(result), 12)
        self.assertTrue(all(r.warnings and not r.preferred for r in result))

    def test_source_sparse_pool_backfills_twelve_and_partial_observations_stay_partial(
        self,
    ):
        common = self.cases["constructed-common-study"]
        self.assertEqual(len(balanced_pool(common)), 14)
        self.assertEqual(len(fast_rank(common, balanced_pool(common))[:12]), 12)
        observed = self.cases["observed-凈土-religious"]
        self.assertEqual(len(balanced_pool(observed)), 8)
        self.assertIsNone(observed.frequency_counts)
        self.assertTrue(all(not r.translation for r in observed.candidates))
        self.assertIn("unavailable", observed.tatoeba_status)

    def test_case_annotations_cannot_influence_fast_ranking_and_sense_changes_review_identity(
        self,
    ):
        changed = replace(self.case, gold={})
        self.assertEqual(
            fast_rank(self.case, balanced_pool(self.case)),
            fast_rank(changed, balanced_pool(changed)),
        )
        religious = self.cases["constructed-jingtu-religious"]
        first = review_batch(self.case, fast_rank(self.case, balanced_pool(self.case)))
        second = review_batch(religious, fast_rank(religious, balanced_pool(religious)))
        self.assertNotEqual(first.key, second.key)
        self.assertEqual(len(first.candidates), 12)

    def test_quality_report_exposes_rules_limit_and_does_not_qualify_model(self):
        result = report()
        self.assertIn("unmeasured", result["real_model_performance"])
        self.assertIn("not qualified", result["integration_recommendation"])
        observed_forms = {
            c.term for c in self.cases.values() if c.id.startswith("observed")
        }
        self.assertEqual(observed_forms, {"凈土", "淨土", "净土"})
        variants = evaluate(self.case)["variants"]
        self.assertEqual(variants["balanced_fast_rules"]["top3_gold_good"], 0)
        self.assertEqual(variants["annotation_oracle_NOT_MODEL"]["top3_gold_good"], 3)
        self.assertEqual(variants["annotation_oracle_NOT_MODEL"]["returned"], 12)

    def test_corpus_preference_distinguishes_datasets_in_same_group_and_keeps_fallbacks(
        self,
    ):
        common = self.cases["constructed-common-study"]
        rows = tuple(
            replace(row, ref=f"unpc:{i}") for i, row in enumerate(common.candidates)
        )
        preferred = replace(rows[-1], id="preferred-dialogue", ref="ted2020:1")
        case = replace(common, candidates=(*rows[:-1], preferred))
        result = corpus_preference_rank(case, {"ted2020": 1.0, "unpc": 0.0})
        self.assertEqual(result[0].candidate, preferred)
        self.assertEqual(len(result), 12)
        self.assertTrue(all(item.candidate in case.candidates for item in result))
        self.assertTrue(any(item.candidate.ref.startswith("unpc:") for item in result))
        # A corpus preference must not put a visibly incomplete sentence above clean ones.
        fragment = replace(preferred, text="关于学习，")
        case = replace(case, candidates=(*rows[:-1], fragment))
        result = corpus_preference_rank(case, {"ted2020": 1.0})
        self.assertNotEqual(result[0].candidate, fragment)

    def test_corpus_preference_retrieval_reaches_a_favored_source_after_the_old_cap(
        self,
    ):
        common = self.cases["constructed-common-study"]
        rows = tuple(
            replace(
                common.candidates[0],
                id=f"row-{i}",
                ref=f"unpc:{i}",
                text=f"我学习第{i}课。",
            )
            for i in range(35)
        )
        preferred = replace(
            common.candidates[0], id="dialogue", ref="bwb:1", source="literary"
        )
        case = replace(common, candidates=(*rows, preferred))
        result = corpus_preference_rank(case, {"bwb": 1.0})
        self.assertEqual(result[0].candidate, preferred)
        self.assertEqual(len(result), 12)
        for invalid in ({"bwb": float("nan")}, {"bwb": 2}, {"BWB": 1}, {"bwb": True}):
            with self.assertRaises(ValueError):
                validate_corpus_preferences(invalid)

    def test_upstream_controls_expose_short_dialogue_loss_and_alignment_blindness(self):
        rows = {row["id"]: row for row in upstream_retrieval_controls()}
        self.assertTrue(rows["short-dialogue"]["beginner_structural_fit"])
        self.assertFalse(rows["short-dialogue"]["retrieval_eligible"])
        self.assertTrue(rows["dialogue-with-attribution"]["retrieval_eligible"])
        self.assertEqual(
            rows["aligned-fiction"]["retrieval_score"],
            rows["misaligned-fiction"]["retrieval_score"],
        )
        self.assertEqual(
            rows["aligned-fiction"]["retrieval_score"],
            rows["same-text-formal-source"]["retrieval_score"],
        )
        self.assertTrue(
            all("constructed" in row["provenance"] for row in rows.values())
        )

    def test_shortlist_ceiling_exposes_good_examples_that_semantic_review_never_sees(
        self,
    ):
        case = self.cases["constructed-shortlist-stress-fruit"]
        variants = evaluate(case)["variants"]
        ranked = variants["balanced_fast_rules"]
        self.assertEqual(ranked["fixture_good_available"], 6)
        self.assertEqual(ranked["shortlist_gold_good"], 0)
        self.assertEqual(ranked["shortlist_good_recall"], 0)
        self.assertEqual(variants["annotation_oracle_NOT_MODEL"]["top3_gold_good"], 0)
        diverse = variants["diverse_shortlist_oracle_NOT_MODEL"]
        self.assertEqual(diverse["shortlist_gold_good"], 2)
        self.assertEqual(diverse["top3_gold_good"], 2)
        self.assertEqual(diverse["returned"], 12)

    def test_source_diversity_can_displace_good_examples_from_one_strong_source(self):
        common = self.cases["constructed-common-study"]
        good = fast_rank(common, balanced_pool(common))[:12]
        weak = [
            replace(
                item,
                candidate=replace(item.candidate, id=f"weak-{i}", source="wmt"),
                preferred=False,
                warnings=("constructed weak source",),
            )
            for i, item in enumerate(good[:2])
        ]
        diverse = diverse_shortlist(good + weak)
        self.assertEqual(sum(item.preferred for item in diverse), 10)
        self.assertEqual(sum(item.preferred for item in (good + weak)[:12]), 12)
        self.assertEqual(len(diverse), 12)

    def test_diverse_shortlist_is_bounded_and_independent_of_labels_and_source_order(
        self,
    ):
        case = self.cases["constructed-shortlist-stress-fruit"]
        for candidates in (case.candidates, tuple(reversed(case.candidates))):
            changed = replace(case, candidates=candidates, gold={})
            shortlist = diverse_shortlist(fast_rank(changed, balanced_pool(changed)))
            self.assertEqual(len(shortlist), 12)
            self.assertEqual(len({item.candidate.id for item in shortlist}), 12)
            self.assertGreaterEqual(
                sum(item.candidate.source == "wmt" for item in shortlist), 2
            )
            self.assertTrue(all(item.candidate in candidates for item in shortlist))
        with self.assertRaises(ValueError):
            diverse_shortlist([], 13)


class RecordedReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_recording_replay_and_missing_recording_fallback(self):
        case = next(
            case for case in load_cases() if case.id == "constructed-common-study"
        )
        batch = review_batch(case, fast_rank(case, balanced_pool(case)))
        responses = {
            batch.key: {
                c.id: dict.fromkeys(DIMENSIONS, "yes") for c in batch.candidates
            }
        }
        result = await evaluate_recorded((case,), responses)
        self.assertEqual(result[0]["review_status"], "reviewed")
        changed = replace(case, release="other-release")
        result = await evaluate_recorded((changed,), responses)
        self.assertEqual(result[0]["review_status"], "unavailable")
        self.assertEqual(result[0]["metrics"]["returned"], 12)
        self.assertEqual(result[0]["metrics"]["preferred_by_variant"], 0)
