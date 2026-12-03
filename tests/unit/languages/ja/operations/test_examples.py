"""Tests for Japanese dictionary example selection."""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from anki_builder_app.languages.ja.operations import examples
from anki_builder_app.languages.ja.sources.labels import SOURCE_KAIKKI


class JapaneseExampleTests(unittest.TestCase):
    def test_source_filter_validation_and_tatoeba_return_empty(self) -> None:
        source = Mock()
        self.assertEqual(
            examples.find_example_candidates(
                kaikki_source=source,
                pos="noun",
                source_filter="invalid",
            ),
            [],
        )
        self.assertEqual(
            examples.find_example_candidates(
                kaikki_source=source,
                pos="noun",
                source_filter="tatoeba",
            ),
            [],
        )

    def test_dictionary_candidates_prefer_local_then_remote_and_filter_empty(self) -> None:
        source = Mock()
        local = {
            "expression": "猫",
            "kana": "ねこ",
            "pos": "Noun",
            "definitions": ["cat"],
            "example": "猫です。",
            "translation": "It is a cat.",
        }
        with patch.object(examples.local_lexicon, "local_entry_for", return_value=local):
            candidates = examples.dictionary_example_candidates(
                "猫",
                kaikki_source=source,
                requested_term="猫",
                requested_reading="ねこ",
                requested_pos="Noun",
                requested_definitions=("cat",),
                limit=1,
            )
        source.fetch_entries.assert_not_called()
        self.assertEqual(candidates[0].display_source, "Japanese lexicon")

        entries = [
            {
                "expression": "猫",
                "kana": "ねこ",
                "pos": "Noun",
                "definitions": ["cat"],
                "example": "",
                "_source": SOURCE_KAIKKI,
            },
            {
                "expression": "猫",
                "kana": "ねこ",
                "pos": "Noun",
                "definitions": ["cat"],
                "example": "猫は遠くにいる。",
                "translation": "The cat is far away.",
                "_source": SOURCE_KAIKKI,
            },
        ]
        source.fetch_entries.return_value = entries
        with patch.object(examples.local_lexicon, "local_entry_for", return_value=None):
            candidates = examples.dictionary_example_candidates(
                "猫",
                kaikki_source=source,
                requested_term="猫",
                requested_reading="ねこ",
                requested_pos="Noun",
                requested_definitions=("cat",),
                limit=1,
            )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].display_source, "Kaikki Japanese")

    def test_candidates_rank_requested_reading_pos_and_definition(self) -> None:
        source = Mock()
        source.fetch_entries.return_value = [
            {
                "expression": "生",
                "kana": "せい",
                "pos": "Noun",
                "definitions": ["life ; birth"],
                "example": "新しい生を受ける。",
                "_source": SOURCE_KAIKKI,
            },
            {
                "expression": "生",
                "kana": "なま",
                "pos": "Verb",
                "definitions": ["raw ; uncooked"],
                "example": "生の魚を食べる。",
                "_source": SOURCE_KAIKKI,
            },
            {
                "expression": "生",
                "kana": "なま",
                "pos": "Noun / Suru Verb",
                "definitions": ["raw ; uncooked ; fresh"],
                "example": "生の魚を食べる。",
                "_source": SOURCE_KAIKKI,
            },
        ]

        with patch.object(
            examples.local_lexicon,
            "local_entry_for",
            return_value=None,
        ):
            candidates = examples.find_example_candidates(
                kaikki_source=source,
                term="生",
                primary="生",
                reading="なま",
                pos="Noun",
                definitions=("raw food that is uncooked",),
            )

        self.assertEqual(candidates[0].text, "生の魚を食べる。")
        self.assertEqual(len(candidates), 1)

    def test_definition_overlap_breaks_same_form_and_pos_tie(self) -> None:
        source = Mock()
        source.fetch_entries.return_value = [
            {
                "expression": "橋",
                "kana": "はし",
                "pos": "Noun",
                "definitions": ["chopsticks used for eating"],
                "example": "橋を渡る。",
                "_source": SOURCE_KAIKKI,
            },
            {
                "expression": "橋",
                "kana": "はし",
                "pos": "Noun",
                "definitions": ["a structure spanning a river"],
                "example": "古い橋を渡る。",
                "_source": SOURCE_KAIKKI,
            },
        ]

        with patch.object(
            examples.local_lexicon,
            "local_entry_for",
            return_value=None,
        ):
            candidates = examples.find_example_candidates(
                kaikki_source=source,
                term="橋",
                primary="橋",
                reading="はし",
                pos="Noun",
                definitions=("bridge structure over a river",),
            )

        self.assertEqual(candidates[0].text, "古い橋を渡る。")

    def test_redirected_entry_scores_requested_term_and_reading_in_sentence(
        self,
    ) -> None:
        source = Mock()
        source.fetch_entries.return_value = [
            {
                "expression": "生",
                "kana": "なま",
                "pos": "Noun",
                "definitions": ["raw food"],
                "example": "生（なま）の魚を食べる。",
                "_source": SOURCE_KAIKKI,
            }
        ]

        with patch.object(
            examples.local_lexicon,
            "local_entry_for",
            return_value=None,
        ):
            candidates = examples.find_example_candidates(
                kaikki_source=source,
                term="生",
                primary="生物",
                reading="なま",
                pos="Noun",
                definitions=("raw food",),
            )

        self.assertEqual(len(candidates), 1)
        self.assertGreater(candidates[0].score, 0)

    def test_rejected_local_entry_falls_through_to_kaikki(self) -> None:
        source = Mock()
        source.fetch_entries.return_value = [
            {
                "expression": "生",
                "kana": "なま",
                "pos": "Noun",
                "definitions": ["raw food"],
                "example": "生の魚を食べる。",
                "_source": SOURCE_KAIKKI,
            }
        ]
        local = {
            "expression": "生",
            "kana": "せい",
            "pos": "Noun",
            "definitions": ["life"],
            "example": "新しい生を受ける。",
        }

        with patch.object(
            examples.local_lexicon,
            "local_entry_for",
            return_value=local,
        ):
            candidates = examples.find_example_candidates(
                kaikki_source=source,
                term="生",
                primary="生",
                reading="なま",
                pos="Noun",
                definitions=("raw food",),
            )

        source.fetch_entries.assert_called_once_with("生")
        self.assertEqual([candidate.text for candidate in candidates], ["生の魚を食べる。"])

    def test_rejects_candidate_without_requested_sense_evidence(self) -> None:
        source = Mock()
        source.fetch_entries.return_value = [
            {
                "expression": "橋",
                "definitions": ["unrelated object"],
                "example": "橋を見た。",
                "_source": SOURCE_KAIKKI,
            }
        ]

        with patch.object(
            examples.local_lexicon,
            "local_entry_for",
            return_value=None,
        ):
            candidates = examples.find_example_candidates(
                kaikki_source=source,
                term="橋",
                primary="橋",
                reading="はし",
                pos="Noun",
                definitions=("bridge structure",),
            )

        self.assertEqual(candidates, [])

    def test_best_candidate_delegates_and_returns_none_for_empty_results(self) -> None:
        source = Mock()
        candidate = examples.ExampleCandidate("example")
        with patch.object(examples, "find_example_candidates", return_value=[candidate]) as find:
            self.assertIs(
                examples.find_best_example_candidate(
                    kaikki_source=source,
                    term="猫",
                    reading="ねこ",
                    pos="noun",
                    definitions=("cat",),
                ),
                candidate,
            )
        self.assertEqual(find.call_args.kwargs["limit"], 1)
        self.assertIs(find.call_args.kwargs["kaikki_source"], source)
        self.assertEqual(find.call_args.kwargs["reading"], "ねこ")
        self.assertEqual(find.call_args.kwargs["definitions"], ("cat",))
        with patch.object(examples, "find_example_candidates", return_value=[]):
            self.assertIsNone(
                examples.find_best_example_candidate(
                    kaikki_source=source,
                    term="猫",
                    reading="ねこ",
                    pos="noun",
                    definitions=("cat",),
                )
            )


if __name__ == "__main__":
    unittest.main()
