"""Tests for Wiktionary usage-note fetching and parsing."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from anki_builder_app.content.dictionaries import wiktionary
from anki_builder_app.content.dictionaries.wiktionary import (
    WiktionarySettings,
    WiktionaryUsageNoteSource,
)
from anki_builder_app.external.http import ExternalHttpResponse


SHOUDU_WIKITEXT = """==Chinese==
{{zh-forms}}

===Noun===
{{head|zh|noun}}

# [[capital]]; [[capital city]] {{gl|of a country}} {{zh-mw|個}}

====Usage notes====
When translating the English term ''capital city'', {{zh-l|首都}} is used when referring to the capital of a country, {{zh-l|首府}} when referring to the capital of a state or autonomous region, and {{zh-l|省會}} when referring to the capital of a province. Alternative terms for the capital of a country include {{zh-l|國都}}, {{zh-l|京城}}, {{zh-l|京都}}, {{zh-l|京邑}} and {{zh-l|都城}} all of which are more commonly used in literary language. The term {{zh-l|京城}} is most commonly used in historical dramas set in Imperial China.

====Synonyms====
{{syn-saurus|zh|首都}}

==Japanese==
===Noun===
# [[capital]]
"""

ZHIYUAN_WIKITEXT = """==Chinese==
{{zh-forms}}

===Verb===
{{head|zh|verb}}

# to [[support]]; to [[aid]]

====Usage notes====
For the difference between {{l-self|zh|\u652f\u63f4}} and {{l-self|zh|\u652f\u6301}}, see the entry {{l-self|zh|\u652f\u6301}}.

====Synonyms====
{{zh-syn|\u652f\u6301}}
"""


def _response(wikitext: str = SHOUDU_WIKITEXT) -> ExternalHttpResponse:
    return ExternalHttpResponse(
        status_code=200,
        body=json.dumps({"parse": {"wikitext": {"*": wikitext}}}).encode(),
        encoding="utf-8",
        headers=(),
    )


class _FakeHttpClient:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def execute(self, request):
        self.calls.append(
            {"params": request.params, "timeout": request.timeout_seconds}
        )
        if request.params.get("page") == "\u652f\u63f4":
            return _response(ZHIYUAN_WIKITEXT)
        return _response()


class WiktionaryUsageNotesTests(unittest.TestCase):
    """Verify Chinese Wiktionary usage notes survive template cleanup."""

    def test_parse_shoudu_usage_notes_preserves_chinese_terms(self) -> None:
        notes = wiktionary.parse_usage_notes_from_wikitext(SHOUDU_WIKITEXT)

        self.assertIn("首都 is used", notes)
        self.assertIn("首府 when referring to the capital of a state", notes)
        self.assertIn("省會 when referring to the capital of a province", notes)
        self.assertIn("國都", notes)
        self.assertIn("京城", notes)
        self.assertNotIn("{{zh-l", notes)

    def test_fetch_shoudu_usage_notes_uses_wiktionary_and_cache(self) -> None:
        http_client = _FakeHttpClient()
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_path = Path(temp_dir) / "wiktionary_notes_cache.json"
            source = WiktionaryUsageNoteSource(
                WiktionarySettings(cache_path, 15, "tests/1.0"),
                http_client,
            )
            notes = source.fetch_usage_notes("首都")
            cached = source.fetch_usage_notes("首都")

        self.assertEqual(notes, cached)
        self.assertEqual(len(http_client.calls), 1)
        self.assertEqual(http_client.calls[0]["params"]["page"], "首都")
        self.assertIn("首都 is used", notes)
        self.assertIn("省會", notes)

    def test_parse_zhiyuan_usage_notes_preserves_l_self_terms(self) -> None:
        notes = wiktionary.parse_usage_notes_from_wikitext(ZHIYUAN_WIKITEXT)

        self.assertEqual(
            notes,
            "For the difference between \u652f\u63f4 and \u652f\u6301, see the entry \u652f\u6301.",
        )
        self.assertNotIn("{{l-self", notes)

    def test_fetch_zhiyuan_usage_notes_uses_wiktionary_and_cache(self) -> None:
        http_client = _FakeHttpClient()
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_path = Path(temp_dir) / "wiktionary_notes_cache.json"
            source = WiktionaryUsageNoteSource(
                WiktionarySettings(cache_path, 15, "tests/1.0"),
                http_client,
            )
            notes = source.fetch_usage_notes("\u652f\u63f4")
            cached = source.fetch_usage_notes("\u652f\u63f4")

        self.assertEqual(notes, cached)
        self.assertEqual(len(http_client.calls), 1)
        self.assertEqual(http_client.calls[0]["params"]["page"], "\u652f\u63f4")
        self.assertEqual(
            notes,
            "For the difference between \u652f\u63f4 and \u652f\u6301, see the entry \u652f\u6301.",
        )


if __name__ == "__main__":
    unittest.main()
