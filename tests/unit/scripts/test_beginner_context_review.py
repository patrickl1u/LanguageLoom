import unittest

from scripts.beginner_context_review import Batch, Candidate, parse_review, rank_reviewed


class BeginnerContextReviewTests(unittest.TestCase):
    def setUp(self):
        self.batch = Batch("公园", "park", "Noun", (), (
            Candidate("a", "我去公园。", "I go to the park."),
            Candidate("b", "我在公园散步。", "I take a walk in the park."),
            Candidate("c", "公园：", "Park:"),
            Candidate("d", "公园里都是孩子。", ""),
        ))

    def test_context_does_not_rescue_wrong_sense_and_missing_english_is_unknown(self):
        labels = parse_review(self.batch, {"ratings": {"a": "yyyyyyg", "b": "yyyyyyu", "c": "yyynyyu", "d": "yyyyyyu"}})
        self.assertEqual(rank_reviewed(("a", "b", "c", "d", "unreviewed"), labels), ("b", "a", "d", "unreviewed", "c"))
        self.assertEqual(labels["d"]["alignment"], "unknown")
        self.assertEqual(self.batch.candidates[1].text, "我在公园散步。")

    def test_exact_coverage_and_verdict_schema(self):
        valid = {"ratings": {x.id: "yyyyyyu" for x in self.batch.candidates}}
        for response in ({}, {"ratings": {}}, {**valid, "explanation": "extra"}, {"ratings": {**valid["ratings"], "extra": "yyyyyyu"}}, {"ratings": {**valid["ratings"], "b": "yes"}}):
            with self.subTest(response=response), self.assertRaises(ValueError):
                parse_review(self.batch, response)

    def test_meaning_and_original_content_bind_identity(self):
        other = Batch(self.batch.term, "a different sense", "Noun", (), self.batch.candidates)
        self.assertNotEqual(other.identity(), self.batch.identity())
        self.assertEqual(len(self.batch.messages()), 2)
        self.assertNotIn('"source"', self.batch.messages()[1]["content"])
        with self.assertRaises(ValueError):
            Batch("公园", "park", "Noun", (), self.batch.candidates * 2)

    def test_equal_tiers_preserve_prior_order(self):
        labels = parse_review(self.batch, {"ratings": {x.id: "yyyyyyg" for x in self.batch.candidates}})
        self.assertEqual(rank_reviewed(("b", "a", "c", "d"), labels), ("b", "a", "c", "d"))
