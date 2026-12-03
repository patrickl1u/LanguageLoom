from __future__ import annotations

import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from anki_builder_app.deck_content.auto_split_mutation_journal import (
    AutoSplitMutationConflictError,
    AutoSplitMutationEntrypoint,
    AutoSplitMutationPhase,
    SqliteAutoSplitMutationJournal,
    auto_split_operation_tag,
    terminal_auto_split_mutation_receipt,
)
from anki_builder_app.users.database import RuntimeDatabase


class AutoSplitMutationJournalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        database = RuntimeDatabase.initialize(Path(self.temporary.name, "runtime.db"))
        with database.connect() as connection:
            connection.executemany(
                "INSERT INTO app_users(id, display_name) VALUES (?, ?)",
                (
                    (1, "Tester One"),
                    (2, "Tester Two"),
                    (3, "Tester Three"),
                ),
            )
            connection.commit()
        self.journal = SqliteAutoSplitMutationJournal(database)

    def test_records_exact_compensatable_phase_sequence(self) -> None:
        operation_id = "auto-split-operation-123"
        prepared = self.journal.prepare(
            operation_id=operation_id,
            app_user_id=1,
            profile_id="profile-1",
            entrypoint=AutoSplitMutationEntrypoint.REBUILD,
            payload={"preserved_note_id": 42, "created_note_ids": []},
        )
        self.assertEqual(prepared.phase, AutoSplitMutationPhase.PREPARED)

        created = self.journal.advance(
            operation_id,
            expected_phase=AutoSplitMutationPhase.PREPARED,
            next_phase=AutoSplitMutationPhase.NOTES_CREATED,
            payload={"preserved_note_id": 42, "created_note_ids": [101]},
        )
        suspended = self.journal.advance(
            operation_id,
            expected_phase=AutoSplitMutationPhase.NOTES_CREATED,
            next_phase=AutoSplitMutationPhase.SUSPENSION_VERIFIED,
            payload={"preserved_note_id": 42, "created_note_ids": [101]},
        )
        self.journal.advance(
            operation_id,
            expected_phase=AutoSplitMutationPhase.SUSPENSION_VERIFIED,
            next_phase=AutoSplitMutationPhase.PRESERVED_NOTE_UPDATED,
            payload={"preserved_note_id": 42, "created_note_ids": [101]},
        )
        committed = self.journal.advance(
            operation_id,
            expected_phase=AutoSplitMutationPhase.PRESERVED_NOTE_UPDATED,
            next_phase=AutoSplitMutationPhase.COMMITTED,
            payload=terminal_auto_split_mutation_receipt(
                outcome="committed",
                created_note_count=1,
                created_card_count=1,
                suspended_card_count=1,
                preserved_note_id=42,
            ),
        )

        self.assertEqual(created.phase, AutoSplitMutationPhase.NOTES_CREATED)
        self.assertEqual(suspended.phase, AutoSplitMutationPhase.SUSPENSION_VERIFIED)
        self.assertEqual(committed.phase, AutoSplitMutationPhase.COMMITTED)
        self.assertEqual(
            set(committed.payload),
            {
                "outcome",
                "created_note_count",
                "created_card_count",
                "suspended_card_count",
                "preserved_note_id",
            },
        )
        self.assertEqual(self.journal.incomplete_for_user(1), ())

    def test_committed_payload_rejects_recovery_content(self) -> None:
        operation_id = "auto-split-operation-private"
        self.journal.prepare(
            operation_id=operation_id,
            app_user_id=1,
            profile_id="profile-1",
            entrypoint=AutoSplitMutationEntrypoint.REBUILD,
            payload={"preserved_fields": {"Example": "private sentence"}},
        )

        with self.assertRaisesRegex(ValueError, "content-free receipt"):
            self.journal.advance(
                operation_id,
                expected_phase=AutoSplitMutationPhase.PREPARED,
                next_phase=AutoSplitMutationPhase.COMMITTED,
                payload={
                    "outcome": "committed",
                    "created_note_count": 0,
                    "created_card_count": 0,
                    "suspended_card_count": 0,
                    "preserved_fields": {"Example": "private sentence"},
                },
            )

    def test_phase_transition_never_performs_a_fallible_post_commit_read(self) -> None:
        operation_id = "auto-split-operation-atomic-return"
        with patch.object(
            self.journal,
            "record_by_id",
            side_effect=AssertionError("post-commit read must not run"),
        ):
            prepared = self.journal.prepare(
                operation_id=operation_id,
                app_user_id=1,
                profile_id="profile-1",
                entrypoint=AutoSplitMutationEntrypoint.SELECTIVE_ADD,
                payload={"created_note_ids": []},
            )
            committed = self.journal.advance(
                operation_id,
                expected_phase=AutoSplitMutationPhase.PREPARED,
                next_phase=AutoSplitMutationPhase.COMMITTED,
                payload=terminal_auto_split_mutation_receipt(
                    outcome="committed",
                    created_note_count=0,
                    created_card_count=0,
                    suspended_card_count=0,
                ),
            )

        self.assertIs(prepared.phase, AutoSplitMutationPhase.PREPARED)
        self.assertIs(committed.phase, AutoSplitMutationPhase.COMMITTED)
        self.assertIs(
            self.journal.record_by_id(operation_id).phase,
            AutoSplitMutationPhase.COMMITTED,
        )

    def test_phase_compare_and_set_rejects_stale_confirmation(self) -> None:
        operation_id = "auto-split-operation-456"
        self.journal.prepare(
            operation_id=operation_id,
            app_user_id=1,
            profile_id="profile-1",
            entrypoint=AutoSplitMutationEntrypoint.SELECTIVE_ADD,
            payload={},
        )
        self.journal.advance(
            operation_id,
            expected_phase=AutoSplitMutationPhase.PREPARED,
            next_phase=AutoSplitMutationPhase.NOTES_CREATED,
            payload={"created_note_ids": [101]},
        )

        with self.assertRaisesRegex(AutoSplitMutationConflictError, "concurrently"):
            self.journal.advance(
                operation_id,
                expected_phase=AutoSplitMutationPhase.PREPARED,
                next_phase=AutoSplitMutationPhase.NOTES_CREATED,
                payload={},
            )

    def test_one_nonterminal_family_is_claimed_atomically_per_user(self) -> None:
        self.journal.prepare(
            operation_id="auto-split-operation-first",
            app_user_id=1,
            profile_id="profile-1",
            entrypoint=AutoSplitMutationEntrypoint.SELECTIVE_ADD,
            payload={},
        )

        with self.assertRaisesRegex(
            AutoSplitMutationConflictError,
            "another family mutation",
        ):
            self.journal.prepare(
                operation_id="auto-split-operation-second",
                app_user_id=1,
                profile_id="profile-1",
                entrypoint=AutoSplitMutationEntrypoint.REBUILD,
                payload={},
            )

    def test_recovery_required_is_durable_and_requires_fixed_code(self) -> None:
        operation_id = "auto-split-operation-789"
        self.journal.prepare(
            operation_id=operation_id,
            app_user_id=1,
            profile_id="profile-1",
            entrypoint=AutoSplitMutationEntrypoint.SELECTIVE_ADD,
            payload={"operation_tag": auto_split_operation_tag(operation_id)},
        )

        record = self.journal.advance(
            operation_id,
            expected_phase=AutoSplitMutationPhase.PREPARED,
            next_phase=AutoSplitMutationPhase.RECOVERY_REQUIRED,
            payload={"created_note_ids": [101]},
            error_code="family_cleanup_failed",
        )

        self.assertEqual(record.phase, AutoSplitMutationPhase.RECOVERY_REQUIRED)
        self.assertEqual(record.error_code, "family_cleanup_failed")
        self.assertEqual(self.journal.incomplete_for_user(1), (record,))

    def test_server_recovery_resolves_every_nonterminal_shape_without_touching_committed(
        self,
    ) -> None:
        committed_id = "auto-split-already-committed"
        prepared_id = "auto-split-server-prepared"
        partial_id = "auto-split-server-partial"
        recovery_id = "auto-split-server-recovery"
        self.journal.prepare(
            operation_id=committed_id,
            app_user_id=1,
            profile_id="profile-1",
            entrypoint=AutoSplitMutationEntrypoint.SELECTIVE_ADD,
            payload={"private": "already obsolete"},
        )
        original_committed = self.journal.advance(
            committed_id,
            expected_phase=AutoSplitMutationPhase.PREPARED,
            next_phase=AutoSplitMutationPhase.COMMITTED,
            payload=terminal_auto_split_mutation_receipt(
                outcome="committed",
                created_note_count=1,
                created_card_count=1,
                suspended_card_count=0,
            ),
        )
        self.journal.prepare(
            operation_id=prepared_id,
            app_user_id=1,
            profile_id="profile-1",
            entrypoint=AutoSplitMutationEntrypoint.SELECTIVE_ADD,
            payload={"preserved_fields": {"Example": "private sentence"}},
        )
        self.journal.prepare(
            operation_id=partial_id,
            app_user_id=2,
            profile_id="profile-2",
            entrypoint=AutoSplitMutationEntrypoint.REBUILD,
            payload={"preserved_fields": {"Word": "private word"}},
        )
        self.journal.advance(
            partial_id,
            expected_phase=AutoSplitMutationPhase.PREPARED,
            next_phase=AutoSplitMutationPhase.NOTES_CREATED,
            payload={"created_note_ids": [101], "private": "partial snapshot"},
        )
        self.journal.prepare(
            operation_id=recovery_id,
            app_user_id=3,
            profile_id="profile-3",
            entrypoint=AutoSplitMutationEntrypoint.REBUILD,
            payload={"private": "recovery snapshot"},
        )
        self.journal.advance(
            recovery_id,
            expected_phase=AutoSplitMutationPhase.PREPARED,
            next_phase=AutoSplitMutationPhase.RECOVERY_REQUIRED,
            payload={"private": "failed cleanup snapshot"},
            error_code="family_cleanup_failed",
        )

        prepared = self.journal.resolve_nonterminal_by_server_recovery(1)
        partial = self.journal.resolve_nonterminal_by_server_recovery(2)
        recovery = self.journal.resolve_nonterminal_by_server_recovery(3)

        self.assertEqual(
            tuple(record.operation_id for record in prepared),
            (prepared_id,),
        )
        self.assertEqual(prepared[0].phase, AutoSplitMutationPhase.COMMITTED)
        self.assertEqual(
            prepared[0].payload,
            {
                "outcome": "discarded_by_server_recovery",
                "recovered_from_phase": "prepared",
            },
        )
        self.assertEqual(
            partial[0].payload["recovered_from_phase"],
            "notes_created",
        )
        self.assertEqual(
            recovery[0].payload["recovered_from_phase"],
            "recovery_required",
        )
        self.assertEqual(recovery[0].error_code, "family_cleanup_failed")
        self.assertEqual(
            self.journal.record_by_id(committed_id),
            original_committed,
        )
        self.assertEqual(self.journal.incomplete_for_user(1), ())
        self.assertEqual(self.journal.incomplete_for_user(2), ())
        self.assertEqual(self.journal.incomplete_for_user(3), ())

    def test_operation_identity_and_payload_are_bounded(self) -> None:
        with self.assertRaises(ValueError):
            auto_split_operation_tag("short")
        with self.assertRaisesRegex(ValueError, "size bound"):
            self.journal.prepare(
                operation_id="auto-split-operation-large",
                app_user_id=1,
                profile_id="profile-1",
                entrypoint=AutoSplitMutationEntrypoint.SELECTIVE_ADD,
                payload={"value": "x" * (256 * 1024)},
            )


if __name__ == "__main__":
    unittest.main()
