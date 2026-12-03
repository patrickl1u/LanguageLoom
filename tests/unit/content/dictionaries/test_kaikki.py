from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from anki_builder_app.content.dictionaries import kaikki
from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureCode,
    ExternalCallFailureKind,
)
from anki_builder_app.external.http import ExternalHttpResponse


def _response(*, status_code: int = 200, text: str = "") -> ExternalHttpResponse:
    return ExternalHttpResponse(
        status_code=status_code,
        body=text.encode(),
        encoding="utf-8",
        headers=(),
    )


class KaikkiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = kaikki.KaikkiSettings(verify_ssl=False, timeout_seconds=7.5)
        self.http_client = Mock()
        self.source = kaikki.ChineseKaikkiSource(self.settings, self.http_client)

    def test_settings_and_source_require_explicit_configuration(self) -> None:
        with self.assertRaisesRegex(ValueError, "greater than zero"):
            kaikki.KaikkiSettings(verify_ssl=True, timeout_seconds=0)
        with self.assertRaises(TypeError):
            kaikki.ChineseKaikkiSource(self.settings)  # type: ignore[call-arg]

    def test_kaikki_urls_encode_chinese_path_segments(self) -> None:
        self.assertEqual(
            kaikki.kaikki_jsonl_url("\u8a8d\u540c"),
            "https://kaikki.org/dictionary/Chinese/meaning/%E8%AA%8D/%E8%AA%8D%E5%90%8C/%E8%AA%8D%E5%90%8C.jsonl",
        )
        self.assertEqual(
            kaikki.kaikki_html_url("\u8a8d\u540c"),
            "https://kaikki.org/dictionary/Chinese/meaning/%E8%AA%8D/%E8%AA%8D%E5%90%8C/%E8%AA%8D%E5%90%8C.html",
        )
        self.assertIn("/%E4%BD%A0/%E4%BD%A0/", kaikki.kaikki_jsonl_url("\u4f60"))
        self.assertEqual(
            self.source.html_url("\u8a8d\u540c"),
            kaikki.kaikki_html_url("\u8a8d\u540c"),
        )

    def test_fetch_entries_uses_injected_transport_with_settings_and_identity(
        self,
    ) -> None:
        self.http_client.execute.return_value = _response(
            text='{"word":"\u8a8d\u540c","lang_code":"zh"}\n'
        )

        entries = self.source.fetch_entries("\u8a8d\u540c")

        self.assertEqual(entries, [{"word": "\u8a8d\u540c", "lang_code": "zh"}])
        request = self.http_client.execute.call_args.args[0]
        self.assertEqual(request.provider_id, "kaikki_chinese")
        self.assertEqual(request.operation, "dictionary_lookup")
        self.assertEqual(request.url, kaikki.kaikki_jsonl_url("\u8a8d\u540c"))
        self.assertEqual(request.timeout_seconds, 7.5)
        self.assertFalse(request.verify_ssl)
        self.assertEqual(request.accepted_statuses, frozenset({200, 404}))

    def test_fetch_entries_parses_jsonl_and_reuses_instance_cache(self) -> None:
        self.http_client.execute.return_value = _response(
            text=(
                '{"word":"\u8a8d\u540c","lang_code":"zh"}\n\n'
                '{"word":"\u8a8d\u540c","pos":"verb"}\n'
            )
        )

        first = self.source.fetch_entries("\u8a8d\u540c")
        second = self.source.fetch_entries("\u8a8d\u540c")

        self.assertEqual(
            first,
            [
                {"word": "\u8a8d\u540c", "lang_code": "zh"},
                {"word": "\u8a8d\u540c", "pos": "verb"},
            ],
        )
        self.assertEqual(first, second)
        first[0]["word"] = "changed by caller"
        self.assertEqual(self.source.fetch_entries("\u8a8d\u540c"), second)
        self.http_client.execute.assert_called_once()

    def test_fetch_entries_caches_empty_results_for_not_found_and_blank_body(
        self,
    ) -> None:
        for response in (
            _response(status_code=404, text="missing"),
            _response(status_code=200, text="  "),
        ):
            with self.subTest(status=response.status_code):
                http_client = Mock()
                http_client.execute.return_value = response
                source = kaikki.ChineseKaikkiSource(self.settings, http_client)

                self.assertEqual(source.fetch_entries("\u7121"), [])
                self.assertEqual(source.fetch_entries("\u7121"), [])

                http_client.execute.assert_called_once()

    def test_fetch_entries_logs_tls_hint_once_without_requests_types(self) -> None:
        error = ExternalCallError(
            provider_id="kaikki_chinese",
            operation="dictionary_lookup",
            kind=ExternalCallFailureKind.TRANSPORT,
            failure_code=ExternalCallFailureCode.TLS_VERIFICATION_FAILED,
            message="TLS verification failed",
            retryable=False,
        )
        self.http_client.execute.side_effect = error
        with patch.object(kaikki.logger, "warning") as warning:
            self.assertEqual(self.source.fetch_entries("\u8a8d\u540c"), [])
            self.assertEqual(self.source.fetch_entries("\u8a8d\u540c"), [])

        self.assertEqual(self.http_client.execute.call_count, 2)
        self.assertEqual(warning.call_count, 3)
        self.assertIn(
            "KAIKKI_VERIFY_SSL=false",
            warning.call_args_list[1].args[0],
        )

    def test_non_tls_transport_failure_does_not_recommend_disabling_tls(self) -> None:
        self.http_client.execute.side_effect = ExternalCallError(
            provider_id="kaikki_chinese",
            operation="dictionary_lookup",
            kind=ExternalCallFailureKind.TRANSPORT,
            message="response body could not be read",
            retryable=False,
        )

        with patch.object(kaikki.logger, "warning") as warning:
            self.assertEqual(self.source.fetch_entries("\u8a8d\u540c"), [])

        warning.assert_called_once()
        self.assertNotIn("KAIKKI_VERIFY_SSL", warning.call_args.args[0])

    def test_invalid_jsonl_is_not_cached_and_unexpected_errors_propagate(self) -> None:
        self.http_client.execute.return_value = _response(text="{bad")
        with patch.object(kaikki.logger, "warning"):
            self.assertEqual(self.source.fetch_entries("\u8a8d\u540c"), [])
            self.assertEqual(self.source.fetch_entries("\u8a8d\u540c"), [])
        self.assertEqual(self.http_client.execute.call_count, 2)

        self.http_client.execute.side_effect = RuntimeError("bug")
        with self.assertRaisesRegex(RuntimeError, "bug"):
            self.source.fetch_entries("other")


if __name__ == "__main__":
    unittest.main()
