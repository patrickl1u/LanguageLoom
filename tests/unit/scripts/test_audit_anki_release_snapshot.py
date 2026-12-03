"""Tests for content-free offline Anki release snapshot audits."""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stdout
from pathlib import Path

from anki_builder_app.deck_content.sense_split import (
    NOTE_KEY_SEPARATOR,
    build_base_note_key,
)
from anki_builder_app.administration.profile_recovery_snapshot import (
    SqliteProfileReleaseSnapshotAuditor,
)
from scripts.audit_anki_release_snapshot import (
    audit_anki_release_snapshot,
    main,
)
from tests.helpers.profile_recovery_snapshot import (
    _normalized_collection,
)


class AuditAnkiReleaseSnapshotTests(unittest.TestCase):
    def test_reports_real_card_states_without_exposing_note_keys(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            collection = Path(directory) / "collection.anki2"
            _normalized_collection(collection)
            with _write_connection(collection) as connection:
                connection.execute("DELETE FROM cards WHERE nid = 2")
                connection.execute("DELETE FROM notes WHERE id = 2")

            result = audit_anki_release_snapshot(
                collection=collection,
                target_deck="Chinese",
                target_model="Owned Model",
                note_key_field="Expression",
            )

        self.assertTrue(result["release_ready"])
        self.assertEqual(result["blocker_codes"], [])
        self.assertEqual(result["target"]["target_model_note_count"], 2)
        self.assertEqual(result["target"]["target_model_card_count"], 4)
        self.assertEqual(result["card_states"]["active_note_count"], 1)
        self.assertEqual(result["card_states"]["suspended_note_count"], 0)
        self.assertEqual(result["card_states"]["mixed_note_count"], 1)
        self.assertEqual(result["note_keys"]["unique_count"], 2)
        self.assertEqual(result["note_keys"]["max_targeted_lookup_term_count"], 2)
        self.assertEqual(result["note_keys"]["max_targeted_lookup_note_count"], 1)
        serialized = json.dumps(result, sort_keys=True)
        self.assertNotIn('"one"', serialized)
        self.assertNotIn('"three"', serialized)

    def test_blocks_routing_missing_cards_and_equivalent_note_key_aliases(
        self,
    ) -> None:
        canonical = build_base_note_key(
            trad="term",
            simp="term",
            pos_key="proper-noun",
            pinyin="term1",
        )
        legacy = NOTE_KEY_SEPARATOR.join(
            ("term", "", "proper_noun", "term1")
        )
        with tempfile.TemporaryDirectory() as directory:
            collection = Path(directory) / "collection.anki2"
            _normalized_collection(collection)
            with _write_connection(collection) as connection:
                connection.execute(
                    "UPDATE notes SET flds = ? WHERE id = 1",
                    (f"{canonical}\x1f[sound:one.mp3]",),
                )
                connection.execute(
                    "UPDATE notes SET flds = ? WHERE id = 3",
                    (f"{legacy}\x1f",),
                )
                connection.execute(
                    "INSERT INTO notes VALUES (4, 30, '', 'orphan\x1f')"
                )
                connection.execute(
                    "INSERT INTO notes VALUES (5, 31, '', 'other')"
                )
                connection.execute(
                    "INSERT INTO cards VALUES "
                    "(107, 5, 10, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, '')"
                )

            result = audit_anki_release_snapshot(
                collection=collection,
                target_deck="Chinese",
                target_model="Owned Model",
                note_key_field="Expression",
            )

        self.assertFalse(result["release_ready"])
        self.assertEqual(
            result["blocker_codes"],
            [
                "target_model_notes_without_cards",
                "target_model_notes_outside_target",
                "other_model_notes_in_target",
                "canonical_note_key_collisions",
            ],
        )
        self.assertEqual(result["target"]["notes_without_cards"], 1)
        self.assertEqual(result["target"]["other_model_target_note_count"], 1)
        self.assertEqual(result["note_keys"]["canonical_collision_count"], 1)

    def test_cli_returns_two_for_a_valid_but_blocked_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            collection = Path(directory) / "collection.anki2"
            _normalized_collection(collection)
            output = io.StringIO()
            with redirect_stdout(output):
                result = main(
                    [
                        "--collection",
                        str(collection),
                        "--target-deck",
                        "Chinese",
                        "--target-model",
                        "Owned Model",
                        "--note-key-field",
                        "Expression",
                    ]
                )

        self.assertEqual(result, 2)
        payload = json.loads(output.getvalue())
        self.assertFalse(payload["release_ready"])
        self.assertIn(
            "target_model_notes_outside_target",
            payload["blocker_codes"],
        )

    def test_operator_assertions_bind_the_exact_offline_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            collection = Path(directory) / "collection.anki2"
            _normalized_collection(collection)
            baseline = audit_anki_release_snapshot(
                collection=collection,
                target_deck="Chinese",
                target_model="Owned Model",
                note_key_field="Expression",
            )
            collection_evidence = baseline["collection"]
            assert isinstance(collection_evidence, dict)

            bound = audit_anki_release_snapshot(
                collection=collection,
                target_deck="Chinese",
                target_model="Owned Model",
                note_key_field="Expression",
                expected_collection_sha256=str(collection_evidence["sha256"]),
                expected_note_count=3,
                expected_card_count=6,
                minimum_target_card_count=4,
            )

            self.assertEqual(bound, baseline)
            with self.assertRaisesRegex(RuntimeError, "operator assertion"):
                audit_anki_release_snapshot(
                    collection=collection,
                    target_deck="Chinese",
                    target_model="Owned Model",
                    note_key_field="Expression",
                    expected_note_count=4,
                )
            with self.assertRaisesRegex(RuntimeError, "operator floor"):
                audit_anki_release_snapshot(
                    collection=collection,
                    target_deck="Chinese",
                    target_model="Owned Model",
                    note_key_field="Expression",
                    minimum_target_card_count=5,
                )

    def test_blocks_a_real_lookup_envelope_above_either_runtime_bound(self) -> None:
        family_base = build_base_note_key(
            trad="term",
            simp="term",
            pos_key="verb",
            pinyin="term1",
        )
        with tempfile.TemporaryDirectory() as directory:
            collection = Path(directory) / "collection.anki2"
            _normalized_collection(collection)
            with _write_connection(collection) as connection:
                connection.execute("DELETE FROM cards WHERE nid = 2")
                connection.execute("DELETE FROM notes WHERE id = 2")
                connection.execute(
                    "UPDATE notes SET flds = ? WHERE id = 1",
                    (f"{family_base}{NOTE_KEY_SEPARATOR}s1\x1f",),
                )
                connection.execute(
                    "UPDATE notes SET flds = ? WHERE id = 3",
                    (f"{family_base}{NOTE_KEY_SEPARATOR}s2\x1f",),
                )

            result = SqliteProfileReleaseSnapshotAuditor(
                targeted_existing_note_limit=1,
            ).audit(
                collection,
                target_deck_name="Chinese",
                target_model_name="Owned Model",
                note_key_field="Expression",
            ).payload()

        self.assertGreater(result["note_keys"]["max_targeted_lookup_term_count"], 1)
        self.assertEqual(result["note_keys"]["max_targeted_lookup_note_count"], 2)
        self.assertIn(
            "note_key_family_exceeds_targeted_term_limit",
            result["blocker_codes"],
        )
        self.assertIn(
            "note_key_family_exceeds_targeted_lookup_limit",
            result["blocker_codes"],
        )


@contextmanager
def _write_connection(path: Path) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(path)
    connection.create_collation(
        "unicase",
        lambda left, right: (left > right) - (left < right),
    )
    try:
        yield connection
    except BaseException:
        connection.rollback()
        raise
    else:
        connection.commit()
    finally:
        connection.close()


if __name__ == "__main__":
    unittest.main()
