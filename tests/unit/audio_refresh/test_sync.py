"""Background completion preserves canonical fences and atomic recovery truth."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.anki_runtime.models import AnkiOperationContext
from anki_builder_app.audio_refresh.sync import AudioRefreshPostWriteSyncCoordinator
from anki_builder_app.deck_content.mutation_postconditions import (
    build_note_cards_postcondition, parse_mutation_postcondition,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity, MutationRecoveryRequiredError, PostWriteSyncState,
    PreWriteSyncBlockedError, PreWriteSyncRetryableError, armed_mutation,
)
from anki_builder_app.user_sync.models import AnkiUserSyncWorkKind
from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from tests.helpers.audio_refresh import refresh_fixture
from tests.helpers.post_write_sync import _Repository


class AudioRefreshPostWriteSyncCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.fixture = refresh_fixture(Path(self.directory.name) / "users.sqlite3")
        self.job = self.fixture.start()
        snapshot = self.job.snapshot
        self.profile = self.fixture.users.profile_repository().profile_by_id(snapshot.profile_id)
        account = self.fixture.users.accounts.account_for_user(snapshot.app_user_id)
        self.operation = AnkiOperationContext(
            operation_id="background-note", operation_name="audio_refresh_commit",
            runtime_id=snapshot.runtime_id, profile_name=snapshot.anki_profile_name,
            account_id=snapshot.account_id, app_user_id=snapshot.app_user_id,
            actor_user_id=self.profile.owner_user_id, profile_id=snapshot.profile_id,
            profile_sync_state=account.required_sync_state(),
        )
        self.repository = self.external_repository()
        self.coordinator = self.new_coordinator()
        self.condition = build_note_cards_postcondition(
            self.profile, note_key_field="NoteKey",
            targets=((11, "synthetic-note", True, {"Audio": "[sound:synthetic.mp3]"}),),
        )
        self.queue = SqliteAnkiUserSyncQueueRepository(self.fixture.users.database)

    def external_repository(self, **changes):
        return _Repository(operation=replace(self.operation, **changes), profile=self.profile)

    def new_coordinator(self):
        return AudioRefreshPostWriteSyncCoordinator(
            self.fixture.users.unit_of_work, self.job.snapshot.app_user_id, "audio_refresh_commit",
        )

    def armed(self):
        return self.coordinator.arm(self.repository, armed_mutation(
            MutationIdentity(self.operation.operation_id), pre_sync=self.coordinator.preflight(self.repository),
        ))

    def outcome(self):
        with self.fixture.users.unit_of_work.open() as work:
            return work.mutation_outcomes.outcome_by_id(self.operation.operation_id)

    def test_handoff_is_durable_immediately_eligible_and_does_not_sync_in_foreground(self):
        intent = self.armed()
        result = self.coordinator.complete_background(self.repository, intent, postcondition=self.condition)
        self.assertEqual(result.sync.state, PostWriteSyncState.PENDING)
        self.assertEqual(self.repository.sync_calls, 1)  # The ordinary preflight.
        self.assertEqual(self.repository.media_calls, [])
        self.assertEqual(self.repository.note_info_calls, [])
        saved = self.outcome()
        self.assertEqual((saved.commit_state, saved.sync_state, saved.sync_job_id), ("committed", "pending", result.sync.sync_job_id))
        self.assertEqual(parse_mutation_postcondition(saved.postcondition_json), self.condition)
        self.assertIs(self.coordinator.complete_background(self.repository, intent, postcondition=self.condition), result)
        self.assertEqual(len(self.queue.list_jobs()), 1)
        # A fresh coordinator cannot let this user's next write bypass proof.
        with self.assertRaises(PreWriteSyncRetryableError) as raised:
            self.new_coordinator().preflight(self.external_repository(operation_id="next-note"))
        self.assertEqual(raised.exception.error_code, "mutation_postcondition_pending")
        claimed = SqliteAnkiUserSyncQueueRepository(self.fixture.users.database).claim_next()
        self.assertIsNotNone(claimed)
        self.assertEqual((claimed.id, claimed.work_kind), (result.sync.sync_job_id, AnkiUserSyncWorkKind.MUTATION_RECOVERY))

    def test_sync_disabled_and_missing_normal_authority_fail_before_handoff(self):
        self.repository.sync_after_write = False
        with self.assertRaises(PreWriteSyncBlockedError):
            self.coordinator.preflight(self.repository)
        self.assertEqual(self.repository.sync_calls, 0)
        self.assertIsNone(self.outcome())
        self.repository.sync_after_write = True
        preflight = self.coordinator.preflight(self.repository)
        unarmed = armed_mutation(MutationIdentity(self.operation.operation_id), pre_sync=preflight)
        with self.assertRaisesRegex(ValueError, "not armed"):
            self.coordinator.complete_background(self.repository, unarmed, postcondition=self.condition)
        self.assertEqual(self.queue.list_jobs(), [])

    def test_finalization_failure_rolls_back_queue_and_keeps_armed_recovery_fence(self):
        intent = self.armed()
        with self.fixture.users.database.connect() as connection:
            connection.execute("CREATE TRIGGER reject_audio_finalization BEFORE UPDATE ON anki_mutation_outcomes "
                               "WHEN NEW.commit_state='committed' BEGIN SELECT RAISE(ABORT,'synthetic database failure'); END")
            connection.commit()
        for _ in range(2):
            with self.assertRaises(MutationRecoveryRequiredError) as raised:
                self.coordinator.complete_background(self.repository, intent, postcondition=self.condition)
            self.assertEqual(raised.exception.mutation.sync.error_code, "sync_tracking_unavailable")
        self.assertEqual(self.queue.list_jobs(), [])
        self.assertEqual(self.outcome().commit_state, "armed")
        self.assertEqual(self.repository.sync_calls, 1)
        with self.assertRaises(PreWriteSyncBlockedError) as raised:
            self.new_coordinator().preflight(self.external_repository(operation_id="blocked-next-note"))
        self.assertEqual(raised.exception.error_code, "mutation_recovery_required")

    def test_completion_rechecks_account_binding_and_requires_captured_postcondition(self):
        intent = self.armed()
        with self.assertRaisesRegex(ValueError, "captured profile"):
            self.coordinator.complete_background(
                self.repository, intent, postcondition=replace(self.condition, profile_id="different-profile"),
            )
        account = self.fixture.users.accounts.account_for_user(self.job.snapshot.app_user_id)
        self.fixture.users.accounts.upsert_account(replace(account, anki_profile_name="changed-collection"))
        with self.assertRaises(MutationRecoveryRequiredError):
            self.coordinator.complete_background(self.repository, intent, postcondition=self.condition)
        self.assertEqual(self.outcome().commit_state, "armed")
        self.assertEqual(self.queue.list_jobs(), [])
        self.assertEqual(self.repository.sync_calls, 1)


if __name__ == "__main__":
    unittest.main()
