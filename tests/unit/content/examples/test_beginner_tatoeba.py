"""Beginner candidate provider preserves source evidence and typed failures."""
import unittest
from unittest.mock import Mock

from anki_builder_app.content.examples.beginner_tatoeba import BeginnerTatoebaCandidateProvider
from anki_builder_app.content.examples.hanlp_tatoeba import TatoebaCandidateBatch
from anki_builder_app.content.examples.providers import ExampleResult
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind


class BeginnerTatoebaProviderTests(unittest.TestCase):
    def test_returns_all_original_candidates_and_logs_once(self):
        source, logger, context = Mock(), Mock(), object()
        source.fetch_beginner_candidates.return_value = TatoebaCandidateBatch([
            {"text": "我在公園散步。", "translation": "I walk in the park."},
            {"text": "我去公园。", "translation": "I go to the park."},
        ], True)
        provider = BeginnerTatoebaCandidateProvider(source, "profile:p1", logger, context)
        self.assertEqual(provider.find_candidates(term="公园", pos="Noun", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates, (
            ExampleResult("我在公園散步。", "", "tatoeba", "I walk in the park."),
            ExampleResult("我去公园。", "", "tatoeba", "I go to the park."),
        ))
        source.fetch_beginner_candidates.assert_called_once_with("公园", "Noun", cache_scope="profile:p1", preserve_script_distinctions=False, deadline_monotonic=1e9)
        logger.record.assert_called_once()
        self.assertEqual(logger.record.call_args.kwargs["details"]["candidates"], 2)

    def test_partial_and_unavailable_have_explicit_outcomes(self):
        source = Mock()
        provider = BeginnerTatoebaCandidateProvider(source, "p1")
        source.fetch_beginner_candidates.return_value = TatoebaCandidateBatch(
            [{"text": "我刷牙。", "translation": "I brush my teeth."}], False,
        )
        result = provider.find_candidates(
            term="刷牙", pos="Verb", preserve_script_distinctions=False, deadline_monotonic=102.0,
        )
        self.assertEqual((result.status, result.reason), ("partial", "deadline"))
        self.assertEqual(len(result.candidates), 1)
        source.fetch_beginner_candidates.side_effect = ExternalCallError(
            provider_id="tatoeba", operation="lookup", kind=ExternalCallFailureKind.TIMEOUT,
            message="deadline", retryable=False,
        )
        result = provider.find_candidates(
            term="刷牙", pos="Verb", preserve_script_distinctions=False, deadline_monotonic=102.0,
        )
        self.assertEqual((result.status, result.reason, result.candidates), ("unavailable", "timeout", ()))

    def test_external_failure_returns_empty_but_programming_failure_propagates(self):
        source = Mock()
        provider = BeginnerTatoebaCandidateProvider(source, "p1")
        source.fetch_beginner_candidates.side_effect = ExternalCallError(
            provider_id="tatoeba", operation="lookup", kind=ExternalCallFailureKind.UNAVAILABLE,
            message="offline", retryable=True,
        )
        self.assertEqual(provider.find_candidates(term="公园", pos="Noun", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates, ())
        source.fetch_beginner_candidates.side_effect = RuntimeError("unexpected")
        with self.assertRaisesRegex(RuntimeError, "unexpected"):
            provider.find_candidates(term="公园", pos="Noun", preserve_script_distinctions=False, deadline_monotonic=1e9)


if __name__ == "__main__":
    unittest.main()
