from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from anki_builder_app.content.dictionaries import wiktionary
from anki_builder_app.content.dictionaries.wiktionary import (
    WiktionarySettings,
    WiktionaryUsageNoteSource,
)
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpResponse


def _response(
    *,
    status_code: int = 200,
    payload: object | None = None,
) -> ExternalHttpResponse:
    return ExternalHttpResponse(
        status_code=status_code,
        body=json.dumps({} if payload is None else payload).encode(),
        encoding="utf-8",
        headers=(),
    )


def _source(path: Path, http_client: Mock) -> WiktionaryUsageNoteSource:
    return WiktionaryUsageNoteSource(
        WiktionarySettings(
            cache_path=path,
            timeout_seconds=9,
            user_agent="anki-builder-tests/1.0",
        ),
        http_client,
    )


class WiktionaryTests(unittest.TestCase):
    def test_source_requires_explicit_valid_settings(self) -> None:
        with self.assertRaises(TypeError):
            WiktionaryUsageNoteSource(  # type: ignore[call-arg]
                WiktionarySettings(Path("cache.json"), 1, "agent")
            )
        with self.assertRaisesRegex(ValueError, "timeout"):
            WiktionarySettings(Path("cache.json"), 0, "agent")
        with self.assertRaisesRegex(ValueError, "user_agent"):
            WiktionarySettings(Path("cache.json"), 1, " ")

    def test_fetch_usage_notes_returns_cached_value_without_http(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "wiktionary.json"
            path.write_text(json.dumps({"\u8a8d\u540c": "cached"}), encoding="utf-8")
            http_client = Mock()
            source = _source(path, http_client)

            self.assertEqual(source.fetch_usage_notes("\u8a8d\u540c"), "cached")
            http_client.execute.assert_not_called()

    def test_fetch_usage_notes_recovers_from_invalid_cache_json(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "wiktionary.json"
            for invalid in ("{bad", "[]"):
                with self.subTest(invalid=invalid):
                    path.write_text(invalid, encoding="utf-8")
                    http_client = Mock()
                    http_client.execute.return_value = _response(status_code=404)
                    source = _source(path, http_client)

                    self.assertEqual(source.fetch_usage_notes("\u8a8d\u540c"), "")
                    self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"\u8a8d\u540c": ""})

    def test_fetch_usage_notes_tries_simplified_candidate_and_caches_notes(self) -> None:
        payload = {
            "parse": {
                "wikitext": {
                    "*": "==Chinese==\n===Usage notes===\n* {{zh-x|\u8ba4\u540c|approve}}\n==English==\n"
                }
            }
        }
        with TemporaryDirectory() as temp_dir:
            cache_path = Path(temp_dir) / "wiktionary.json"
            http_client = Mock()
            http_client.execute.side_effect = [
                _response(status_code=404),
                _response(payload=payload),
            ]
            source = _source(cache_path, http_client)
            with (
                patch.object(wiktionary, "to_simplified", return_value="\u8ba4\u540c"),
                patch.object(wiktionary, "_parse_usage_notes_with_wikitextparser", return_value=""),
            ):
                notes = source.fetch_usage_notes("\u8a8d\u540c")
                cached_notes = json.loads(cache_path.read_text(encoding="utf-8"))["\u8a8d\u540c"]

        self.assertEqual(notes, '\u8ba4\u540c ("approve")')
        self.assertEqual(
            [call.args[0].params["page"] for call in http_client.execute.call_args_list],
            ["\u8a8d\u540c", "\u8ba4\u540c"],
        )
        self.assertTrue(
            all(call.args[0].timeout_seconds == 9 for call in http_client.execute.call_args_list)
        )
        self.assertTrue(
            all(
                call.args[0].headers == {"User-Agent": "anki-builder-tests/1.0"}
                for call in http_client.execute.call_args_list
            )
        )
        self.assertEqual(cached_notes, notes)

    def test_fetch_usage_notes_does_not_cache_empty_result_after_typed_failure(self) -> None:
        error = ExternalCallError(
            provider_id="wiktionary",
            operation="usage_note_lookup",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="down",
            retryable=True,
        )
        responses = [_response(payload={"parse": {"wikitext": {"*": ""}}}), error]
        with TemporaryDirectory() as temp_dir:
            cache_path = Path(temp_dir) / "wiktionary.json"
            http_client = Mock()
            http_client.execute.side_effect = responses * 2
            source = _source(cache_path, http_client)
            with (
                patch.object(wiktionary, "to_simplified", return_value="\u8ba4\u540c"),
                patch.object(wiktionary.logger, "warning") as warning,
            ):
                self.assertEqual(source.fetch_usage_notes("\u8a8d\u540c"), "")
                self.assertEqual(source.fetch_usage_notes("\u8a8d\u540c"), "")
            self.assertFalse(cache_path.exists())

        self.assertEqual(http_client.execute.call_count, 4)
        self.assertEqual(warning.call_count, 2)

    def test_fetch_usage_notes_caches_confirmed_empty_result(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cache_path = Path(temp_dir) / "wiktionary.json"
            http_client = Mock()
            http_client.execute.return_value = _response(status_code=404)
            source = _source(cache_path, http_client)
            self.assertEqual(source.fetch_usage_notes("\u8a8d\u540c"), "")
            self.assertEqual(source.fetch_usage_notes("\u8a8d\u540c"), "")
            self.assertEqual(json.loads(cache_path.read_text(encoding="utf-8")), {"\u8a8d\u540c": ""})
        self.assertEqual(http_client.execute.call_count, 2)

    def test_fetch_usage_notes_handles_simplification_runtime_errors(self) -> None:
        with TemporaryDirectory() as temp_dir:
            http_client = Mock()
            http_client.execute.return_value = _response(status_code=404)
            source = _source(Path(temp_dir) / "wiktionary.json", http_client)
            with patch.object(wiktionary, "to_simplified", side_effect=RuntimeError("opencc")):
                self.assertEqual(source.fetch_usage_notes("\u8a8d\u540c"), "")

        http_client.execute.assert_called_once()

    def test_invalid_json_response_is_typed_and_not_cached(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cache_path = Path(temp_dir) / "wiktionary.json"
            http_client = Mock()
            http_client.execute.return_value = _response(payload=[])
            source = _source(cache_path, http_client)
            with patch.object(wiktionary.logger, "warning") as warning:
                self.assertEqual(source.fetch_usage_notes("\u8a8d\u540c"), "")
            self.assertFalse(cache_path.exists())
            self.assertEqual(warning.call_args.kwargs["extra"]["failure_kind"], "invalid_response")

    def test_usage_note_parser_cleans_wiktionary_markup(self) -> None:
        wikitext = (
            "==Chinese==\n"
            "===Pronunciation===\nignored\n"
            "===Usage notes===\n"
            "* [[\u8a8d\u540c|same]] {{zh-l|\u8a5e}} {{l|zh|\u7528\u6cd5}} "
            "{{l-self|zh|\u672c\u8a5e}} {{gl|gloss}} '''bold''' <ref>x</ref>\n"
            "#: {{zh-x|\u8a8d\u540c|approve}}\n"
            "====Synonyms====\nignored\n"
            "==English==\nignored\n"
        )
        with patch.object(wiktionary, "_parse_usage_notes_with_wikitextparser", return_value=""):
            notes = wiktionary.parse_usage_notes_from_wikitext(wikitext)

        self.assertIn("same \u8a5e \u7528\u6cd5 \u672c\u8a5e gloss bold x", notes)
        self.assertIn('\u8a8d\u540c ("approve")', notes)

    def test_wikitextparser_path_extracts_chinese_usage_section(self) -> None:
        wikitext = (
            "==English==\nignored\n"
            "==Chinese==\n"
            "===Usage notes===\n"
            "* {{zh-x|\u8a8d\u540c|approve}}\n"
            "===Synonyms===\nignored\n"
        )

        self.assertEqual(
            wiktionary._parse_usage_notes_with_wikitextparser(wikitext),
            '\u8a8d\u540c ("approve")',
        )

    def test_usage_note_parser_returns_empty_when_chinese_or_usage_heading_missing(self) -> None:
        with patch.object(wiktionary, "_parse_usage_notes_with_wikitextparser", return_value=""):
            self.assertEqual(wiktionary.parse_usage_notes_from_wikitext("==English==\n"), "")
            self.assertEqual(wiktionary.parse_usage_notes_from_wikitext("==Chinese==\n===Noun===\ntext"), "")


if __name__ == "__main__":
    unittest.main()
