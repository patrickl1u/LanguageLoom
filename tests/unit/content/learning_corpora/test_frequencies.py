"""Metadata-only ranking reuses request evidence without another provider call."""

from dataclasses import replace
import time
import unittest

from anki_builder_app.content.learning_corpora.frequencies import CachedManualFrequencies, ManualFrequencyMemo
from anki_builder_app.content.learning_corpora.models import LearningSentence
from anki_builder_app.deck_content.positioning import FrequencyLookupResult
from tests.helpers.manual_examples import Corpus, lookup


class FrequencyPeer:
    def __init__(self, *, unavailable=""):
        self.requests = []
        self.unavailable = unavailable

    def frequencies(self, terms, *, deadline_monotonic):
        self.requests.append(tuple(terms))
        return FrequencyLookupResult({term: 1000 for term in terms if term != "missing"}, self.unavailable)


class ManualFrequencyTests(unittest.TestCase):
    def test_metadata_reranking_reuses_the_same_scores_without_another_request(self):
        peer = FrequencyPeer()
        memo = ManualFrequencyMemo(peer)
        ranker = replace(lookup(Corpus()).ranker, frequencies=memo)
        cached_ranker = replace(ranker, frequencies=CachedManualFrequencies(memo))
        rows = [LearningSentence("hsk19", text, "I study Chinese.", str(i), text)
                for i, text in enumerate(("我每天都学习中文。", "他也学习中文。"))]
        # This contract concerns evidence reuse, not tokenizer startup latency.
        # Cold Jieba initialization can exceed two seconds under parallel load.
        deadline = float("inf")
        initial = ranker.rank(rows, target_forms=("学习",), deadline_monotonic=deadline)
        repeated = cached_ranker.rank(rows, target_forms=("学习",), deadline_monotonic=deadline)
        self.assertEqual(repeated, initial)
        self.assertEqual(len(peer.requests), 1)

    def test_only_missing_terms_are_fetched_and_successful_zero_counts_are_reused(self):
        peer = FrequencyPeer()
        memo = ManualFrequencyMemo(peer)
        deadline = time.monotonic() + 2
        self.assertEqual(memo.frequencies(("known", "missing"), deadline_monotonic=deadline).counts,
                         {"known": 1000, "missing": 0})
        self.assertEqual(memo.frequencies(("known", "new"), deadline_monotonic=deadline).counts,
                         {"known": 1000, "new": 1000})
        self.assertEqual(memo.frequencies(("missing",), deadline_monotonic=deadline).counts, {"missing": 0})
        self.assertEqual(peer.requests, [("known", "missing"), ("new",)])
        ManualFrequencyMemo(peer).frequencies(("known",), deadline_monotonic=deadline)
        self.assertEqual(len(peer.requests), 3)

    def test_cached_only_misses_and_failed_lookups_never_trigger_retries(self):
        peer = FrequencyPeer(unavailable="synthetic failure")
        memo = ManualFrequencyMemo(peer)
        cached = CachedManualFrequencies(memo)
        deadline = time.monotonic() + 2
        self.assertTrue(cached.frequencies(("unknown",), deadline_monotonic=deadline).unavailable_reason)
        self.assertEqual(peer.requests, [])
        for _ in range(2):
            self.assertTrue(memo.frequencies(("known",), deadline_monotonic=deadline).unavailable_reason)
            self.assertTrue(cached.frequencies(("known",), deadline_monotonic=deadline).unavailable_reason)
        self.assertEqual(peer.requests, [("known",)])


if __name__ == "__main__":
    unittest.main()
