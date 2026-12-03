"""Readability shares the indexed lookup budget and leaves Advanced alone."""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleCandidate, CorpusExampleLookupResult,
)
from anki_builder_app.content.examples.readability import ChineseReadabilityRanker
from anki_builder_app.deck_content.positioning import FrequencyLookupResult
from anki_builder_app.deck_content.workflows.add_card_examples import IndexedCorpusAddCardExampleProvider


class IndexedExampleDeadlineTests(unittest.TestCase):
    def test_deadline_is_not_reset_after_corpus_lookup(self) -> None:
        for difficulty, elapsed, expected_calls in (
            ("beginner", 2.75, 1), ("beginner", 3.0, 0), ("advanced", 0.0, 0),
        ):
            with self.subTest(difficulty=difficulty, elapsed=elapsed):
                clock = [100.0]
                frequencies, corpus, registry, language = (Mock() for _ in range(4))
                frequencies.frequencies.return_value = FrequencyLookupResult({})
                registry.source_ids_for_add_card_auto.return_value = frozenset({"general"})
                language.example_lookup_terms.return_value = ["粥"]
                candidate = CorpusExampleCandidate(
                    text="我每天都喝粥。", translation="", source="UNPC", source_id="general",
                    lookup_term="粥", example_source="corpus", example_flag="UNPC",
                    source_type="sqlite_index", latency_class="sync",
                )

                def lookup(query, clock=clock, elapsed=elapsed, candidate=candidate):
                    self.assertEqual(query.deadline_monotonic, 103.0)
                    clock[0] += elapsed
                    return CorpusExampleLookupResult((candidate,), ())

                corpus.lookup.side_effect = lookup
                provider = IndexedCorpusAddCardExampleProvider(
                    corpus, registry, timeout_seconds=3.0, difficulty=difficulty,
                    readability_ranker=ChineseReadabilityRanker(frequencies),
                )
                with patch("time.monotonic", side_effect=lambda clock=clock: clock[0]):
                    result = provider.find(
                        term="粥", primary="粥", secondary="", pos_label="Noun",
                        definitions=("porridge",), language_pack=language,
                    )
                self.assertEqual(result.text, candidate.text)
                self.assertEqual(frequencies.frequencies.call_count, expected_calls)
                if expected_calls:
                    self.assertEqual(frequencies.frequencies.call_args.kwargs["deadline_monotonic"], 103.0)


if __name__ == "__main__":
    unittest.main()
