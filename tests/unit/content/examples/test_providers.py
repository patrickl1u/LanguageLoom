from __future__ import annotations

import unittest
from unittest.mock import Mock

from anki_builder_app.content.examples.providers import (
    ExampleResult,
    TatoebaExampleProvider,
)
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind


class RecordingLogger:
    def __init__(self) -> None:
        self.events: list[tuple[str, object, dict]] = []

    def record(self, event_type: str, *, context, details: dict) -> None:
        self.events.append((event_type, context, details))


class ExampleProviderTests(unittest.TestCase):
    def test_tatoeba_provider_requires_cache_scope(self) -> None:
        with self.assertRaisesRegex(ValueError, "cache_scope"):
            TatoebaExampleProvider(
                source_adapter=Mock(),
                cache_scope=" ",
                language_code="cmn",
            )
        with self.assertRaisesRegex(ValueError, "language_code"):
            TatoebaExampleProvider(
                source_adapter=Mock(),
                cache_scope="profile:1",
                language_code=" ",
            )

    def test_tatoeba_provider_tries_secondary_then_primary_and_logs_hit(self) -> None:
        logger = RecordingLogger()
        context = object()
        calls: list[tuple[str, str, str, str]] = []

        def fetch(term: str, pos: str, *, cache_scope: str, language_code: str):
            calls.append((term, pos, cache_scope, language_code))
            if term == "primary":
                return {"text": " sentence ", "translation": " translation "}
            return None

        source = Mock()
        source.fetch_best_example.side_effect = fetch
        result = TatoebaExampleProvider(
            source_adapter=source,
            cache_scope="profile:1",
            language_code="jpn",
            logger=logger,
            log_context=context,
        ).find(
                term="term",
                primary="primary",
                secondary="secondary",
                pos="Adj",
            )

        self.assertEqual(
            calls,
            [
                ("secondary", "Adj", "profile:1", "jpn"),
                ("primary", "Adj", "profile:1", "jpn"),
            ],
        )
        self.assertEqual(result, ExampleResult(text="sentence", flag="", source="tatoeba", translation="translation"))
        self.assertEqual(logger.events[0][0], "tatoeba.lookup")
        self.assertIs(logger.events[0][1], context)
        self.assertTrue(logger.events[0][2]["hit"])

    def test_tatoeba_provider_logs_miss_and_error(self) -> None:
        logger = RecordingLogger()
        source = Mock()
        source.fetch_best_example.return_value = None
        result = TatoebaExampleProvider(
            source_adapter=source,
            cache_scope="profile:1",
            language_code="cmn",
            logger=logger,
            log_context=object(),
        ).find(
                term="term",
                primary="primary",
                secondary="",
                pos="Adj",
            )

        self.assertIsNone(result)
        self.assertEqual(logger.events[-1][2]["status"], "miss")

        source.fetch_best_example.side_effect = RuntimeError("down")
        with self.assertRaisesRegex(RuntimeError, "down"):
            TatoebaExampleProvider(
                source_adapter=source,
                cache_scope="profile:1",
                language_code="cmn",
                logger=logger,
                log_context=object(),
            ).find(
                    term="term",
                    primary="primary",
                    secondary="",
                    pos="Adj",
                )

        self.assertEqual(logger.events[-1][2]["status"], "error")

    def test_tatoeba_provider_translates_typed_external_failure_to_logged_miss(self) -> None:
        logger = RecordingLogger()
        source = Mock()
        source.fetch_best_example.side_effect = ExternalCallError(
            provider_id="tatoeba",
            operation="sentence_lookup",
            kind=ExternalCallFailureKind.TIMEOUT,
            message="slow",
            retryable=True,
        )
        result = TatoebaExampleProvider(
            source_adapter=source,
            cache_scope="profile:1",
            language_code="cmn",
            logger=logger,
            log_context=object(),
        ).find(
            term="term",
            primary="primary",
            secondary="",
            pos="Adj",
        )

        self.assertIsNone(result)
        details = logger.events[-1][2]
        self.assertEqual(details["status"], "error")
        self.assertEqual(details["failure_kind"], "timeout")
        self.assertTrue(details["retryable"])

if __name__ == "__main__":
    unittest.main()
