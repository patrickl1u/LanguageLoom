"""Tests for frequency-first Anki new-card ordering proposals."""

from __future__ import annotations

import os
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from anki_builder_app.external.calls import ExternalCallFailureKind
from scripts import propose_new_card_frequency_order as script


class ProposeNewCardFrequencyOrderTests(unittest.TestCase):
    def test_build_proposals_preserves_due_slots_and_orders_by_frequency(self) -> None:
        cards = [
            script.NewCardSnapshot(
                card_id=10,
                note_id=100,
                deck_name="Chinese",
                current_due=5,
                current_position=1,
                display_term="\u4f60\u597d",
                terms=("\u4f60\u597d",),
            ),
            script.NewCardSnapshot(
                card_id=20,
                note_id=200,
                deck_name="Chinese",
                current_due=6,
                current_position=2,
                display_term="\u5b66\u4e60",
                terms=("\u5b66\u4e60",),
            ),
            script.NewCardSnapshot(
                card_id=30,
                note_id=300,
                deck_name="Chinese",
                current_due=7,
                current_position=3,
                display_term="\u56fe\u4e66\u9986",
                terms=("\u56fe\u4e66\u9986",),
            ),
        ]

        proposals = script.build_proposals(
            cards,
            {
                "\u4f60\u597d": 50,
                "\u5b66\u4e60": 500,
                "\u56fe\u4e66\u9986": 100,
            },
        )
        proposed = script.sort_proposals(proposals, "proposed")

        self.assertEqual([item.card.card_id for item in proposed], [20, 30, 10])
        self.assertEqual([item.proposed_position for item in proposed], [1, 2, 3])
        self.assertEqual([item.proposed_due for item in proposed], [5, 6, 7])

    def test_build_proposals_synthesizes_due_slots_when_anki_reports_duplicates(self) -> None:
        cards = [
            script.NewCardSnapshot(
                card_id=10,
                note_id=100,
                deck_name="Chinese",
                current_due=0,
                current_position=1,
                display_term="\u4f60\u597d",
                terms=("\u4f60\u597d",),
            ),
            script.NewCardSnapshot(
                card_id=20,
                note_id=200,
                deck_name="Chinese",
                current_due=0,
                current_position=2,
                display_term="\u5b66\u4e60",
                terms=("\u5b66\u4e60",),
            ),
            script.NewCardSnapshot(
                card_id=30,
                note_id=300,
                deck_name="Chinese",
                current_due=0,
                current_position=3,
                display_term="\u56fe\u4e66\u9986",
                terms=("\u56fe\u4e66\u9986",),
            ),
        ]

        proposals = script.build_proposals(
            cards,
            {
                "\u4f60\u597d": 50,
                "\u5b66\u4e60": 500,
                "\u56fe\u4e66\u9986": 100,
            },
        )
        proposed = script.sort_proposals(proposals, "proposed")

        self.assertEqual([item.card.card_id for item in proposed], [20, 30, 10])
        self.assertEqual([item.proposed_due for item in proposed], [0, 1, 2])

    def test_apply_proposals_repositions_proposed_cards_by_default(self) -> None:
        cards = [
            script.NewCardSnapshot(
                card_id=10,
                note_id=100,
                deck_name="Chinese",
                current_due=0,
                current_position=1,
                display_term="\u4f60\u597d",
                terms=("\u4f60\u597d",),
            ),
            script.NewCardSnapshot(
                card_id=20,
                note_id=200,
                deck_name="Chinese",
                current_due=0,
                current_position=2,
                display_term="\u5b66\u4e60",
                terms=("\u5b66\u4e60",),
            ),
            script.NewCardSnapshot(
                card_id=30,
                note_id=300,
                deck_name="Chinese",
                current_due=0,
                current_position=3,
                display_term="\u56fe\u4e66\u9986",
                terms=("\u56fe\u4e66\u9986",),
            ),
        ]
        proposals = script.build_proposals(
            cards,
            {
                "\u4f60\u597d": 50,
                "\u5b66\u4e60": 500,
                "\u56fe\u4e66\u9986": 100,
            },
        )
        client = FakeAnkiConnectClient({"repositionCards": None})

        summary = script.apply_proposals(client, proposals, apply_top=2)

        self.assertEqual(summary.updated_count, 2)
        self.assertEqual(summary.skipped_count, 1)
        self.assertEqual(summary.method, "repositionCards")
        self.assertEqual(
            client.calls,
            [
                (
                    "repositionCards",
                    {
                        "cards": [20, 30],
                        "startingFrom": 0,
                        "step": 1,
                        "randomize": False,
                        "shift": True,
                    },
                )
            ],
        )

    def test_apply_proposals_set_due_batches_changed_cards_and_skips_unchanged(self) -> None:
        cards = [
            script.NewCardSnapshot(
                card_id=10,
                note_id=100,
                deck_name="Chinese",
                current_due=0,
                current_position=1,
                display_term="\u4f60\u597d",
                terms=("\u4f60\u597d",),
            ),
            script.NewCardSnapshot(
                card_id=20,
                note_id=200,
                deck_name="Chinese",
                current_due=0,
                current_position=2,
                display_term="\u5b66\u4e60",
                terms=("\u5b66\u4e60",),
            ),
            script.NewCardSnapshot(
                card_id=30,
                note_id=300,
                deck_name="Chinese",
                current_due=0,
                current_position=3,
                display_term="\u56fe\u4e66\u9986",
                terms=("\u56fe\u4e66\u9986",),
            ),
        ]
        proposals = script.build_proposals(
            cards,
            {
                "\u4f60\u597d": 50,
                "\u5b66\u4e60": 500,
                "\u56fe\u4e66\u9986": 100,
            },
        )
        client = FakeAnkiConnectClient(
            {
                "multi": [],
                "cardsInfo": [
                    {"cardId": 30, "due": 1},
                    {"cardId": 10, "due": 2},
                ],
            }
        )

        summary = script.apply_proposals(client, proposals, apply_method="set-due", batch_size=1)

        self.assertEqual(summary.updated_count, 2)
        self.assertEqual(summary.skipped_count, 1)
        self.assertEqual(summary.method, "setSpecificValueOfCard")
        self.assertEqual(
            client.calls,
            [
                (
                    "multi",
                    {
                        "actions": [
                            {
                                "action": "setSpecificValueOfCard",
                                "params": {
                                    "card": 30,
                                    "keys": ["due"],
                                    "newValues": [1],
                                    "warning_check": True,
                                },
                            }
                        ]
                    },
                ),
                (
                    "multi",
                    {
                        "actions": [
                            {
                                "action": "setSpecificValueOfCard",
                                "params": {
                                    "card": 10,
                                    "keys": ["due"],
                                    "newValues": [2],
                                    "warning_check": True,
                                },
                            }
                        ]
                    },
                ),
                ("cardsInfo", {"cards": [30, 10]}),
            ],
        )

    def test_apply_top_auto_reports_unsupported_reposition_without_rewriting_queue(self) -> None:
        cards = [
            script.NewCardSnapshot(
                card_id=10,
                note_id=100,
                deck_name="Chinese",
                current_due=0,
                current_position=1,
                display_term="\u4f60\u597d",
                terms=("\u4f60\u597d",),
            ),
            script.NewCardSnapshot(
                card_id=20,
                note_id=200,
                deck_name="Chinese",
                current_due=0,
                current_position=2,
                display_term="\u5b66\u4e60",
                terms=("\u5b66\u4e60",),
            ),
        ]
        proposals = script.build_proposals(cards, {"\u5b66\u4e60": 500, "\u4f60\u597d": 50})
        client = FakeAnkiConnectClient(
            {
                "repositionCards": script.AnkiConnectError(
                    action="repositionCards",
                    kind=ExternalCallFailureKind.REJECTED,
                    message="unsupported action",
                    retryable=False,
                )
            }
        )

        with self.assertRaisesRegex(script.AnkiConnectError, "Top-only apply cannot be guaranteed"):
            script.apply_proposals(client, proposals, apply_top=1)

    def test_set_due_apply_top_can_shift_rest_when_explicitly_allowed(self) -> None:
        cards = [
            script.NewCardSnapshot(
                card_id=10,
                note_id=100,
                deck_name="Chinese",
                current_due=0,
                current_position=1,
                display_term="\u4f60\u597d",
                terms=("\u4f60\u597d",),
            ),
            script.NewCardSnapshot(
                card_id=20,
                note_id=200,
                deck_name="Chinese",
                current_due=0,
                current_position=2,
                display_term="\u5b66\u4e60",
                terms=("\u5b66\u4e60",),
            ),
            script.NewCardSnapshot(
                card_id=30,
                note_id=300,
                deck_name="Chinese",
                current_due=0,
                current_position=3,
                display_term="\u56fe\u4e66\u9986",
                terms=("\u56fe\u4e66\u9986",),
            ),
        ]
        proposals = script.build_proposals(
            cards,
            {
                "\u4f60\u597d": 50,
                "\u5b66\u4e60": 500,
                "\u56fe\u4e66\u9986": 100,
            },
        )
        client = FakeAnkiConnectClient(
            {
                "multi": [],
                "cardsInfo": [
                    {"cardId": 10, "due": 1},
                    {"cardId": 30, "due": 2},
                ],
            }
        )

        summary = script.apply_proposals(
            client,
            proposals,
            apply_method="set-due",
            apply_top=1,
            set_due_shift_rest=True,
        )

        self.assertEqual(summary.updated_count, 2)
        self.assertEqual(summary.skipped_count, 1)
        self.assertEqual(
            client.calls,
            [
                (
                    "multi",
                    {
                        "actions": [
                            {
                                "action": "setSpecificValueOfCard",
                                "params": {
                                    "card": 10,
                                    "keys": ["due"],
                                    "newValues": [1],
                                    "warning_check": True,
                                },
                            },
                            {
                                "action": "setSpecificValueOfCard",
                                "params": {
                                    "card": 30,
                                    "keys": ["due"],
                                    "newValues": [2],
                                    "warning_check": True,
                                },
                            },
                        ]
                    },
                ),
                ("cardsInfo", {"cards": [10, 30]}),
            ],
        )

    def test_set_due_apply_raises_when_ankiconnect_rejects_protected_field_update(self) -> None:
        cards = [
            script.NewCardSnapshot(
                card_id=10,
                note_id=100,
                deck_name="Chinese",
                current_due=0,
                current_position=1,
                display_term="\u4f60\u597d",
                terms=("\u4f60\u597d",),
            ),
            script.NewCardSnapshot(
                card_id=20,
                note_id=200,
                deck_name="Chinese",
                current_due=0,
                current_position=2,
                display_term="\u5b66\u4e60",
                terms=("\u5b66\u4e60",),
            ),
        ]
        proposals = script.build_proposals(cards, {"\u5b66\u4e60": 500, "\u4f60\u597d": 50})
        client = FakeAnkiConnectClient({"multi": [{"result": False, "error": None}]})

        with self.assertRaisesRegex(script.AnkiConnectError, "returned false"):
            script.apply_proposals(
                client,
                proposals,
                apply_method="set-due",
                apply_top=1,
                set_due_shift_rest=True,
            )

    def test_set_due_apply_raises_when_due_readback_does_not_match(self) -> None:
        cards = [
            script.NewCardSnapshot(
                card_id=10,
                note_id=100,
                deck_name="Chinese",
                current_due=0,
                current_position=1,
                display_term="\u4f60\u597d",
                terms=("\u4f60\u597d",),
            ),
            script.NewCardSnapshot(
                card_id=20,
                note_id=200,
                deck_name="Chinese",
                current_due=0,
                current_position=2,
                display_term="\u5b66\u4e60",
                terms=("\u5b66\u4e60",),
            ),
        ]
        proposals = script.build_proposals(cards, {"\u5b66\u4e60": 500, "\u4f60\u597d": 50})
        client = FakeAnkiConnectClient({"multi": [], "cardsInfo": [{"cardId": 10, "due": 0}]})

        with self.assertRaisesRegex(script.AnkiConnectError, "due verification failed"):
            script.apply_proposals(
                client,
                proposals,
                apply_method="set-due",
                apply_top=1,
                set_due_shift_rest=True,
            )

    def test_term_candidates_clean_fields_and_dedupe_in_priority_order(self) -> None:
        fields = {
            "Simplified": "<b>\u5b66\u4e60</b>",
            "Traditional": "\u5b66\u4e60",
            "NoteKey": "\u5b66\u7fd2",
        }

        terms = script.term_candidates(fields, ("Simplified", "Traditional", "NoteKey"))

        self.assertEqual(terms, ("\u5b66\u4e60", "\u5b66\u7fd2"))

    def test_load_frequencies_reads_word_frequency_db(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "word_frequency.sqlite3"
            connection = sqlite3.connect(path)
            try:
                connection.execute(
                    """
                    CREATE TABLE word_frequency (
                        term TEXT PRIMARY KEY,
                        count INTEGER NOT NULL
                    ) WITHOUT ROWID
                    """
                )
                connection.executemany(
                    "INSERT INTO word_frequency(term, count) VALUES (?, ?)",
                    [("\u5b66\u4e60", 500), ("\u4f60\u597d", 50)],
                )
                connection.commit()
            finally:
                connection.close()

            frequencies = script.load_frequencies(
                path,
                ["\u5b66\u4e60", "\u4e0d\u5b58\u5728", "\u4f60\u597d"],
            )

        self.assertEqual(frequencies, {"\u5b66\u4e60": 500, "\u4f60\u597d": 50})

    def test_load_simple_env_file_loads_without_dotenv_dependency(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / ".env"
            path.write_text(
                "\n".join(
                    [
                        "ANKI_DECK_NAME=Chinese::Frequency",
                        "export ANKI_MODEL_NAME=\"Chinese JSON Vocab+++\"",
                        "ANKI_CONNECT_URL='http://127.0.0.1:8765'",
                    ]
                ),
                encoding="utf-8",
            )
            original = {
                key: os.environ.get(key)
                for key in ("ANKI_DECK_NAME", "ANKI_MODEL_NAME", "ANKI_CONNECT_URL")
            }
            try:
                for key in original:
                    os.environ.pop(key, None)

                script._load_simple_env_file(path, override=True)

                self.assertEqual(os.environ["ANKI_DECK_NAME"], "Chinese::Frequency")
                self.assertEqual(os.environ["ANKI_MODEL_NAME"], "Chinese JSON Vocab+++")
                self.assertEqual(os.environ["ANKI_CONNECT_URL"], "http://127.0.0.1:8765")
            finally:
                for key, value in original.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value

    def test_load_new_cards_filters_unstudied_new_cards_and_uses_note_fields_fallback(self) -> None:
        client = FakeAnkiConnectClient(
            {
                "findCards": [10, 20, 30],
                "cardsInfo": [
                    {
                        "cardId": 10,
                        "note": 100,
                        "deckName": "Chinese",
                        "queue": 0,
                        "type": 0,
                        "reps": 0,
                        "due": 2,
                        "fields": {"Simplified": {"value": "\u4f60\u597d"}},
                    },
                    {
                        "cardId": 20,
                        "note": 200,
                        "deckName": "Chinese",
                        "queue": 0,
                        "type": 0,
                        "reps": 0,
                        "due": 1,
                    },
                    {
                        "cardId": 30,
                        "note": 300,
                        "deckName": "Chinese",
                        "queue": 2,
                        "type": 2,
                        "reps": 1,
                        "due": 3,
                        "fields": {"Simplified": {"value": "\u5df2\u5b66"}},
                    },
                ],
                "notesInfo": [
                    {
                        "noteId": 200,
                        "fields": {"Simplified": {"value": "\u5b66\u4e60"}},
                    }
                ],
            }
        )

        cards = script.load_new_cards(
            client,
            query='deck:"Chinese" is:new',
            term_fields=("Simplified", "Traditional"),
        )

        self.assertEqual([card.card_id for card in cards], [20, 10])
        self.assertEqual([card.current_position for card in cards], [1, 2])
        self.assertEqual([card.terms for card in cards], [("\u5b66\u4e60",), ("\u4f60\u597d",)])
        self.assertEqual(client.calls[0], ("findCards", {"query": 'deck:"Chinese" is:new'}))
        self.assertEqual(client.calls[1], ("cardsInfo", {"cards": [10, 20, 30]}))
        self.assertEqual(client.calls[2], ("notesInfo", {"notes": [200]}))


class FakeAnkiConnectClient:
    def __init__(self, results: dict[str, object]) -> None:
        self.results = results
        self.calls: list[tuple[str, dict]] = []

    def invoke(self, action: str, params: dict | None = None):
        self.calls.append((action, params or {}))
        result = self.results[action]
        if isinstance(result, Exception):
            raise result
        return result


if __name__ == "__main__":
    unittest.main()
