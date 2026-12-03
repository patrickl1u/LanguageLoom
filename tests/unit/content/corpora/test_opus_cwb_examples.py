"""Tests for OPUS CWB corpus example provider."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest.mock import Mock, patch

from anki_builder_app.content.corpora.example_retrieval import CorpusExampleQuery
from anki_builder_app.content.corpora.opus_cwb_examples import (
    DefaultOpusCwbExampleProvider,
    OpusCwbConfig,
    opus_cache_file,
    parse_opus_hits,
)
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpResponse


class OpusCwbExampleProviderTests(unittest.TestCase):
    def test_disabled_provider_exposes_no_policies_or_results(self) -> None:
        provider = DefaultOpusCwbExampleProvider(OpusCwbConfig(enabled=False), Mock())

        self.assertEqual(provider.source_policies(), ())
        self.assertEqual(provider.lookup(CorpusExampleQuery(terms=("\u8a8d\u540c",), pos="Verb")).candidates, ())

    def test_lookup_uses_cached_html_and_projects_example_metadata(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cache_dir = Path(temp_dir)
            config = OpusCwbConfig(
                enabled=True,
                corpora=("MultiUN",),
                cache_dir=cache_dir,
                base_url="https://example.invalid/opuscqp.pl",
                showmax=5,
                timeout=1.0,
                delay=0.0,
            )
            cache_path = opus_cache_file(cache_dir, config.base_url, "MultiUN", "\u8a8d\u540c", config.showmax)
            cache_path.parent.mkdir(parents=True)
            cache_path.write_text(_opus_html("A1", "\u6211\u8a8d\u540c\u4f60\u7684\u770b\u6cd5\u3002"), encoding="utf-8")
            provider = DefaultOpusCwbExampleProvider(config, Mock())

            with patch(
                "anki_builder_app.content.corpora.opus_cwb_examples.sentence_has_valid_term",
                return_value=True,
            ):
                result = provider.lookup(
                    CorpusExampleQuery(terms=("\u8a8d\u540c",), pos="Verb", max_results=1)
                )

        self.assertEqual(len(result.candidates), 1)
        candidate = result.candidates[0]
        self.assertEqual(candidate.text, "\u6211\u8a8d\u540c\u4f60\u7684\u770b\u6cd5\u3002")
        self.assertEqual(candidate.source, "opus:MultiUN")
        self.assertEqual(candidate.example_source, "corpus")
        self.assertEqual(candidate.example_flag, "MultiUN")
        self.assertTrue(candidate.requires_review_before_auto_apply)
        self.assertEqual(len(result.source_reports), 1)
        self.assertEqual(result.source_reports[0].status, "hit")

    def test_remote_lookup_uses_injected_deadline_aware_transport_and_atomic_cache(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cache_dir = Path(temp_dir)
            config = OpusCwbConfig(
                enabled=True,
                corpora=("MultiUN",),
                cache_dir=cache_dir,
                base_url="https://example.invalid/opuscqp.pl",
                showmax=5,
                timeout=8.0,
                delay=0.0,
                user_agent="opus-tests/1.0",
            )
            response = ExternalHttpResponse(
                status_code=200,
                encoding="utf-8",
                body=_opus_html("A1", "\u6211\u8a8d\u540c\u4f60\u7684\u770b\u6cd5\u3002").encode("utf-8"),
                headers=(),
            )
            http_client = Mock()
            http_client.execute.return_value = response
            provider = DefaultOpusCwbExampleProvider(config, http_client)
            deadline = time.monotonic() + 5
            query = CorpusExampleQuery(
                terms=("\u8a8d\u540c",),
                pos="Verb",
                max_results=1,
                deadline_monotonic=deadline,
            )

            with patch(
                "anki_builder_app.content.corpora.opus_cwb_examples.sentence_has_valid_term",
                return_value=True,
            ):
                first = provider.lookup(query)
                second = provider.lookup(query)
            cache_path = opus_cache_file(
                cache_dir,
                config.base_url,
                "MultiUN",
                "\u8a8d\u540c",
                config.showmax,
            )

            self.assertEqual(len(first.candidates), 1)
            self.assertEqual(len(second.candidates), 1)
            self.assertEqual(
                cache_path.read_text(encoding="utf-8"),
                response.decode_text(),
            )
            self.assertEqual(list(cache_path.parent.glob("*.tmp")), [])
            http_client.execute.assert_called_once()
            request = http_client.execute.call_args.args[0]
            self.assertEqual(request.provider_id, "opus-cwb")
            self.assertEqual(request.operation, "corpus_query")
            self.assertEqual(request.timeout_seconds, 8.0)
            self.assertEqual(request.deadline_monotonic, deadline)
            self.assertEqual(request.headers, {"User-Agent": "opus-tests/1.0"})

    def test_typed_transport_failure_is_preserved_in_report_and_log(self) -> None:
        error = ExternalCallError(
            provider_id="opus-cwb",
            operation="corpus_query",
            kind=ExternalCallFailureKind.REJECTED,
            message="rejected",
            retryable=True,
            status_code=503,
        )
        http_client = Mock()
        http_client.execute.side_effect = error
        logger = Mock()
        context = object()
        with TemporaryDirectory() as temp_dir:
            provider = DefaultOpusCwbExampleProvider(
                OpusCwbConfig(
                    enabled=True,
                    corpora=("MultiUN",),
                    cache_dir=Path(temp_dir),
                    delay=0.0,
                ),
                http_client,
                logger=logger,
                log_context=context,
            )
            result = provider.lookup(
                CorpusExampleQuery(terms=("\u8a8d\u540c",), pos="Verb")
            )

        self.assertEqual(result.candidates, ())
        report = result.source_reports[0]
        self.assertEqual(report.status, "error")
        self.assertEqual(report.failure_kind, "rejected")
        self.assertTrue(report.retryable)
        self.assertEqual(report.provider_operation, "corpus_query")
        self.assertEqual(report.http_status, 503)
        details = logger.record.call_args.kwargs["details"]
        self.assertEqual(details["failure_kind"], "rejected")
        self.assertEqual(details["http_status"], 503)

    def test_deadline_timeout_is_reported_as_timeout(self) -> None:
        error = ExternalCallError(
            provider_id="opus-cwb",
            operation="corpus_query",
            kind=ExternalCallFailureKind.CANCELLED,
            message="deadline",
            retryable=False,
        )
        http_client = Mock()
        http_client.execute.side_effect = error
        with TemporaryDirectory() as temp_dir:
            provider = DefaultOpusCwbExampleProvider(
                OpusCwbConfig(
                    enabled=True,
                    corpora=("MultiUN",),
                    cache_dir=Path(temp_dir),
                    delay=0.0,
                ),
                http_client,
            )
            result = provider.lookup(
                CorpusExampleQuery(
                    terms=("\u8a8d\u540c",),
                    pos="Verb",
                    deadline_monotonic=time.monotonic() + 5,
                )
            )

        report = result.source_reports[0]
        self.assertEqual(report.status, "timeout")
        self.assertTrue(report.timed_out)
        self.assertEqual(report.failure_kind, "cancelled")

    def test_config_rejects_invalid_transport_values(self) -> None:
        for values in (
            {"base_url": " "},
            {"showmax": 0},
            {"timeout": 0},
            {"timeout": float("inf")},
            {"delay": -1},
            {"delay": float("nan")},
            {"user_agent": " "},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                OpusCwbConfig(**values)

    def test_parse_opus_hits_extracts_result_rows(self) -> None:
        hits = parse_opus_hits(
            _opus_html("R1", "\u4ed6\u5011\u6539\u5584\u4e86\u670d\u52d9\u54c1\u8cea\u3002"),
            corpus="News-Commentary11",
            query="\u6539\u5584",
        )

        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].corpus, "News-Commentary11")
        self.assertEqual(hits[0].query, "\u6539\u5584")
        self.assertEqual(hits[0].ref, "R1")
        self.assertEqual(hits[0].zh, "\u4ed6\u5011\u6539\u5584\u4e86\u670d\u52d9\u54c1\u8cea\u3002")
        self.assertEqual(hits[0].total_hits, 1)


def _opus_html(ref: str, sentence: str) -> str:
    return f"""
<html>
<body>
<div class="result">
<b>1</b> hits found
<table>
<tr><td>{ref}</td><td>{sentence}</td></tr>
</table>
</div>
</body>
</html>
"""


if __name__ == "__main__":
    unittest.main()
