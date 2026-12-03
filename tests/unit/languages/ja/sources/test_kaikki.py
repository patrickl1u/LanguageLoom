"""Tests for the configured Kaikki Japanese source adapter."""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from anki_builder_app.content.dictionaries.kaikki import KaikkiSettings
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpResponse
from anki_builder_app.languages.ja.sources import kaikki
from anki_builder_app.languages.ja.sources.labels import SOURCE_KAIKKI


class JapaneseKaikkiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.http_client = Mock()
        self.source = kaikki.JapaneseKaikkiSource(
            KaikkiSettings(verify_ssl=False, timeout_seconds=6.0),
            self.http_client,
        )

    def test_source_requires_explicit_settings(self) -> None:
        with self.assertRaises(TypeError):
            kaikki.JapaneseKaikkiSource(KaikkiSettings(True, 1))  # type: ignore[call-arg]

    def test_normalized_entries_fetches_filters_tags_and_caches(self) -> None:
        response = _response(
            status_code=200,
            text='{"word":"猫","lang_code":"ja"}\n{"word":"cat","lang_code":"en"}\n',
        )
        self.http_client.execute.return_value = response

        first = self.source.normalized_entries(" 猫 ")
        second = self.source.normalized_entries("猫")

        self.assertEqual(first, second)
        self.assertEqual(first[0]["_source"], SOURCE_KAIKKI)
        self.http_client.execute.assert_called_once()
        request = self.http_client.execute.call_args.args[0]
        self.assertEqual(request.url, kaikki.jsonl_url("猫"))
        self.assertEqual(request.timeout_seconds, 6.0)
        self.assertFalse(request.verify_ssl)

    def test_normalized_entries_caches_confirmed_empty_result(self) -> None:
        http_client = Mock()
        http_client.execute.return_value = _response(status_code=404)
        source = kaikki.JapaneseKaikkiSource(KaikkiSettings(True, 20.0), http_client)
        self.assertEqual(source.normalized_entries("猫"), [])
        self.assertEqual(source.normalized_entries("猫"), [])
        http_client.execute.assert_called_once()
        self.assertEqual(self.source.normalized_entries(" "), [])

    def test_typed_failure_and_invalid_json_are_not_cached(self) -> None:
        error = ExternalCallError(
            provider_id="kaikki_japanese",
            operation="dictionary_lookup",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="down",
            retryable=True,
        )
        self.http_client.execute.side_effect = error
        with patch.object(kaikki.logger, "warning"):
            self.assertEqual(self.source.normalized_entries("猫"), [])
            self.assertEqual(self.source.normalized_entries("猫"), [])
        self.assertEqual(self.http_client.execute.call_count, 2)

        self.http_client.reset_mock()
        self.http_client.execute.side_effect = None
        self.http_client.execute.return_value = _response(text="[]\n")
        with patch.object(kaikki.logger, "warning"):
            self.assertEqual(self.source.normalized_entries("犬"), [])
            self.assertEqual(self.source.normalized_entries("犬"), [])
        self.assertEqual(self.http_client.execute.call_count, 2)

    def test_fetch_entries_follows_soft_redirect_and_marks_original_term(self) -> None:
        redirect = [{"pos": "soft-redirect", "redirects": ["猫"]}]
        target = [{"word": "猫", "lang_code": "ja"}]
        with patch.object(self.source, "normalized_entries", side_effect=[redirect, target]):
            entries = self.source.fetch_entries("舊字")

        self.assertEqual(entries[0]["_matched_term"], "舊字")
        self.assertEqual(entries[0]["_display_word"], "舊字")

        kana_target = [{"word": "ねこ", "lang_code": "ja"}]
        with patch.object(self.source, "normalized_entries", side_effect=[redirect, kana_target]):
            entries = self.source.fetch_entries("ねこ")
        self.assertNotIn("_display_word", entries[0])

    def test_soft_redirect_and_urls_cover_non_redirect_and_short_terms(self) -> None:
        self.assertEqual(kaikki.soft_redirect_target([]), "")
        self.assertEqual(kaikki.soft_redirect_target([{"pos": "noun"}]), "")
        self.assertEqual(kaikki.soft_redirect_target([{"pos": "soft-redirect", "redirect": "猫"}]), "猫")
        self.assertIn("%E7%8C%AB.jsonl", kaikki.jsonl_url("猫"))
        self.assertIn("%E7%8C%AB.html", kaikki.html_url("猫"))
        self.assertEqual(self.source.html_url("猫"), kaikki.html_url("猫"))

    def test_redirect_annotations_and_nested_edits_do_not_leak_to_other_callers(self) -> None:
        self.http_client.execute.side_effect = [
            _response(text='{"lang_code":"ja","pos":"soft-redirect","redirect":"猫"}'),
            _response(text='{"lang_code":"ja","word":"猫","senses":[{"glosses":["cat"]}]}'),
        ]
        redirected = self.source.fetch_entries("舊字")
        redirected[0]["senses"][0]["glosses"].append("caller edit")
        canonical = self.source.fetch_entries("猫")
        self.assertNotIn("_matched_term", canonical[0])
        self.assertNotIn("_display_word", canonical[0])
        self.assertEqual(canonical[0]["senses"][0]["glosses"], ["cat"])
        self.assertEqual(self.http_client.execute.call_count, 2)


def _response(*, status_code: int = 200, text: str = "") -> ExternalHttpResponse:
    return ExternalHttpResponse(
        status_code=status_code,
        body=text.encode("utf-8"),
        encoding="utf-8",
        headers=(),
    )


if __name__ == "__main__":
    unittest.main()
