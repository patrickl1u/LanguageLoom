"""Tests for Japanese dictionary lookup fallback policy."""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from anki_builder_app.languages.ja.operations import lookup
from anki_builder_app.languages.ja.sources.labels import SOURCE_LEXICON


class JapaneseLookupTests(unittest.TestCase):
    def test_resolve_prefers_first_jmdict_candidate(self) -> None:
        kaikki_source = Mock()
        jmdict_source = Mock()
        jmdict_source.lookup_entries.side_effect = [[], [{"expression": "base"}]]
        with patch.object(
            lookup.morphology,
            "dictionary_lookup_candidates",
            return_value=["inflected", "base"],
        ):
            result = lookup.resolve_term(" input ", kaikki_source, jmdict_source)

        self.assertEqual(result.matched_term, "base")
        self.assertEqual(
            result.suggestion_reason,
            "morphology-normalized",
        )
        self.assertEqual(jmdict_source.lookup_entries.call_count, 2)
        self.assertEqual(
            jmdict_source.lookup_entries.call_args_list[0].kwargs["query"],
            "input",
        )
        kaikki_source.fetch_entries.assert_not_called()

    def test_resolve_falls_back_through_local_kana_kaikki_and_empty(self) -> None:
        source = Mock()
        jmdict_source = Mock()
        with (
            patch.object(lookup.morphology, "dictionary_lookup_candidates", return_value=[]),
            patch.object(lookup.local_lexicon, "local_entry_for", return_value={"expression": "local"}),
        ):
            local = lookup.resolve_term("term", source, jmdict_source)
        self.assertEqual(local.entries[0]["_source"], SOURCE_LEXICON)
        self.assertEqual(local.matched_term, "local")
        self.assertIsNone(local.suggestion_reason)

        with (
            patch.object(lookup.morphology, "dictionary_lookup_candidates", return_value=[]),
            patch.object(lookup.local_lexicon, "local_entry_for", return_value=None),
            patch.object(lookup.local_lexicon, "KANA_INDEX", {"かな": "漢字"}),
            patch.object(lookup.local_lexicon, "LEXICON", {"漢字": {"expression": "漢字"}}),
        ):
            kana = lookup.resolve_term("かな", source, jmdict_source)
        self.assertEqual(kana.matched_term, "漢字")
        self.assertIsNone(kana.suggestion_reason)

        with (
            patch.object(lookup.morphology, "dictionary_lookup_candidates", return_value=[]),
            patch.object(lookup.local_lexicon, "local_entry_for", return_value=None),
            patch.object(lookup.local_lexicon, "KANA_INDEX", {}),
            patch.object(source, "fetch_entries", return_value=[{"word": "remote"}]),
        ):
            remote = lookup.resolve_term("term", source, jmdict_source)
        self.assertEqual(remote.entries, [{"word": "remote"}])
        self.assertIsNone(remote.suggestion_reason)

        with (
            patch.object(lookup.morphology, "dictionary_lookup_candidates", return_value=[]),
            patch.object(lookup.local_lexicon, "local_entry_for", return_value=None),
            patch.object(lookup.local_lexicon, "KANA_INDEX", {}),
            patch.object(source, "fetch_entries", return_value=[]),
        ):
            empty = lookup.resolve_term("term", source, jmdict_source)
        self.assertEqual(empty.entries, [])
        self.assertIsNone(empty.suggestion_reason)


if __name__ == "__main__":
    unittest.main()
