"""Refresh leases, restart boundaries, and durable inventory behavior."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest

from anki_builder_app.audio_refresh.models import (
    AudioRefreshCounts, AudioRefreshItemResult, AudioRefreshLeaseLostError,
    AudioRefreshStoppedError,
)
from anki_builder_app.audio_refresh.recognition import AudioRecording, EDGE_RECIPE
from anki_builder_app.audio_refresh.repository import SqliteAudioRefreshRepository
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity, PostWriteSyncOutcome, PostWriteSyncState,
    PreWriteSyncOutcome, PreWriteSyncState, armed_mutation, pending_mutation,
)
from tests.helpers.audio_refresh import refresh_fixture


class AudioRefreshRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.fixture = refresh_fixture(Path(self.directory.name) / "users.sqlite3")
        self.repo = self.fixture.repository
        self.job = self.fixture.start()

    def claim_inventory(self, ids=(11, 12)):
        claim = self.repo.claim_next()
        self.assertIsNotNone(claim)
        self.repo.set_inventory(claim, ids)
        return claim

    def mutation(self, mutation_id, *, state=PostWriteSyncState.PENDING, armed=False):
        factory = armed_mutation if armed else pending_mutation
        outcome = factory(MutationIdentity(mutation_id), pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED))
        outcome = replace(outcome, sync=PostWriteSyncOutcome(state, sync_job_id="sync-one"))
        with self.fixture.users.unit_of_work.open() as work:
            work.mutation_outcomes.record(outcome, app_user_id=self.job.snapshot.app_user_id, operation_name="audio_refresh", sync_job_id="sync-one")
        return outcome

    def test_duplicate_start_attaches_and_inventory_is_deduplicated_and_immutable(self):
        self.assertEqual(self.fixture.start().id, self.job.id)
        claim = self.claim_inventory((12, 11, 12))
        self.assertEqual(self.repo.get_job(self.job.id).total_notes, 2)
        self.repo.set_inventory(claim, (11, 12))
        with self.assertRaises(ValueError):
            self.repo.set_inventory(claim, (11, 12, 13))
        first = self.repo.next_item(claim)
        self.assertEqual(first.note_id, 11)
        self.repo.record_item(claim, first, AudioRefreshItemResult(AudioRefreshCounts(current=2)))
        self.repo.release(claim)
        restarted = SqliteAudioRefreshRepository(self.fixture.users.database, clock=self.fixture.clock)
        following = restarted.claim_next()
        self.assertEqual(restarted.next_item(following).note_id, 12)
        public = str(asdict(restarted.get_job(self.job.id)))
        self.assertNotIn(following.lease_token, public)
        self.assertNotIn(following.lease_token, repr(following))

    def test_two_process_adapters_cannot_claim_the_global_lane_together(self):
        barrier = threading.Barrier(2)
        def claim_once():
            repository = SqliteAudioRefreshRepository(self.fixture.users.database, clock=self.fixture.clock)
            barrier.wait(timeout=5)
            return repository.claim_next()
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: claim_once(), range(2)))
        self.assertEqual(sum(claim is not None for claim in results), 1)

    def test_expired_generation_requeues_but_stale_claim_cannot_write_or_renew(self):
        claim = self.claim_inventory()
        item = self.repo.next_item(claim)
        self.fixture.clock.now += timedelta(seconds=901)
        resumed = self.repo.claim_next()
        self.assertIsNotNone(resumed)
        self.assertNotEqual(resumed.lease_token, claim.lease_token)
        self.assertEqual(self.repo.next_item(resumed).note_id, item.note_id)
        with self.assertRaises(AudioRefreshLeaseLostError):
            self.repo.renew_lease(claim)
        with self.assertRaises(AudioRefreshLeaseLostError):
            self.repo.record_item(claim, item, AudioRefreshItemResult())
        with self.assertRaises(AudioRefreshLeaseLostError):
            self.repo.cancel_claim(claim, reason_code="refresh_stopped")
        self.assertFalse(self.repo.get_job(self.job.id).cancel_requested)

    def test_expired_uncertain_write_is_never_replayed_or_cleared(self):
        claim = self.claim_inventory()
        item = self.repo.next_item(claim)
        item = self.repo.begin_mutation(claim, item, "uncertain")
        self.mutation("uncertain", armed=True)
        with self.assertRaises(ValueError):
            self.repo.clear_unstarted_mutation(claim, item)
        self.fixture.clock.now += timedelta(seconds=901)
        self.assertIsNone(self.repo.claim_next())
        job = self.repo.get_job(self.job.id)
        self.assertEqual((job.state, job.generation_state, job.counts.updated), ("blocked", "uncertain", 0))
        with self.assertRaises(ValueError):
            self.repo.retry_failed(job.id, app_user_id=job.snapshot.app_user_id)

    def test_proven_commit_recovers_counts_and_prepared_recordings_after_process_loss(self):
        claim = self.claim_inventory((11,))
        item = self.repo.next_item(claim)
        recording = AudioRecording("generated", EDGE_RECIPE, self.job.snapshot.voice_id, "a" * 64, "b" * 64, "c" * 64, "committed")
        planned = AudioRefreshItemResult(AudioRefreshCounts(updated=1, preserved=1), mutation_id="committed", sync_state="pending")
        self.repo.begin_mutation(claim, item, "committed", planned_result=planned, recordings={"word": recording})
        self.assertEqual(self.repo.get_job(self.job.id).counts.updated, 0)
        self.mutation("committed")
        self.fixture.clock.now += timedelta(seconds=901)
        self.assertIsNone(self.repo.claim_next())
        recovered = self.repo.get_job(self.job.id)
        self.assertEqual((recovered.state, recovered.generation_state, recovered.counts.updated), ("blocked", "uncertain", 0))
        self.assertEqual(self.repo.recordings_for_note(self.job.snapshot, 11), {})
        self.mutation("committed", state=PostWriteSyncState.MEDIA_PENDING)
        resumed = self.repo.claim_next()
        self.assertIsNotNone(resumed)
        awaiting_media = self.repo.release(resumed)
        self.assertEqual((awaiting_media.state, awaiting_media.generation_state, awaiting_media.sync_state), ("waiting_sync", "completed", "media_pending"))
        self.assertEqual(awaiting_media.counts, AudioRefreshCounts(updated=1, preserved=1))
        self.assertEqual(self.repo.recordings_for_note(self.job.snapshot, 11), {"word": recording})
        self.mutation("committed", state=PostWriteSyncState.SYNCHRONIZED)
        self.assertIsNone(self.repo.claim_next())
        self.assertEqual(self.repo.get_job(self.job.id).state, "completed")

    def test_cancellation_preserves_completed_unit_and_stops_before_next_note(self):
        claim = self.claim_inventory()
        item = self.repo.next_item(claim)
        self.repo.cancel(self.job.id, app_user_id=self.job.snapshot.app_user_id)
        with self.assertRaises(AudioRefreshStoppedError):
            self.repo.begin_mutation(claim, item, "must-not-write")
        self.repo.record_item(claim, item, AudioRefreshItemResult(AudioRefreshCounts(preserved=2)))
        finished = self.repo.release(claim)
        self.assertEqual((finished.state, finished.counts.preserved, finished.processed_notes), ("cancelled", 2, 1))
        self.assertIsNone(self.repo.claim_next())

    def test_safe_prewrite_rejection_can_clear_identity_but_committed_cannot(self):
        claim = self.claim_inventory()
        item = self.repo.next_item(claim)
        item = self.repo.begin_mutation(claim, item, "rejected")
        cleared = self.repo.clear_unstarted_mutation(claim, item)
        self.assertEqual(cleared.mutation_id, "")
        item = self.repo.begin_mutation(claim, cleared, "committed")
        self.mutation("committed")
        with self.assertRaises(ValueError):
            self.repo.clear_unstarted_mutation(claim, item)

    def test_retry_only_failed_notes_preserves_successful_inventory_items(self):
        claim = self.claim_inventory()
        first = self.repo.next_item(claim)
        self.repo.record_item(claim, first, AudioRefreshItemResult(AudioRefreshCounts(current=2)))
        second = self.repo.next_item(claim)
        self.repo.record_item(claim, second, AudioRefreshItemResult(AudioRefreshCounts(failed=1), generation_state="failed", reason_code="provider_failed"))
        settled = self.repo.release(claim)
        self.assertEqual(settled.state, "completed_with_errors")
        self.repo.retry_failed(settled.id, app_user_id=settled.snapshot.app_user_id)
        retry = self.repo.claim_next()
        self.assertEqual(self.repo.next_item(retry).note_id, second.note_id)
        self.assertEqual(self.repo.get_job(settled.id).counts.current, 2)

    def test_retry_rechecks_authoritative_media_delivery_even_after_stored_completion(self):
        claim = self.claim_inventory((11,))
        item = self.repo.next_item(claim)
        self.repo.begin_mutation(claim, item, "retry-delivery")
        self.mutation("retry-delivery", state=PostWriteSyncState.SYNCHRONIZED)
        self.repo.record_item(claim, item, AudioRefreshItemResult(
            AudioRefreshCounts(updated=1, failed=1), generation_state="failed",
            mutation_id="retry-delivery", sync_state="synchronized",
        ))
        self.assertEqual(self.repo.release(claim).state, "completed_with_errors")
        self.mutation("retry-delivery", state=PostWriteSyncState.MEDIA_PENDING)
        with self.assertRaisesRegex(ValueError, "recovery must settle"):
            self.repo.retry_failed(self.job.id, app_user_id=self.job.snapshot.app_user_id)
        self.assertEqual(self.repo.get_job(self.job.id).counts, AudioRefreshCounts(updated=1, failed=1))

    def test_round_robin_releases_allow_another_owner_between_note_quanta(self):
        profile = replace(self.fixture.profile, profile_id="refresh-two", owner_user_id=202)
        self.fixture.users.profile_repository().upsert_profile(profile)
        target = self.fixture.users.targets.target_by_id(profile.profile_id)
        account = self.fixture.users.accounts.account_for_user(target.app_user_id)
        self.fixture.users.accounts.upsert_account(replace(account, registration_status="registered"))
        context = replace(self.fixture.context, user_id=202, profile_id=profile.profile_id)
        settings = self.fixture.settings.read(profile)
        snapshot = self.fixture.service.snapshot_for_owner(context, expected_settings=settings)
        other = self.fixture.service.start(context, expected_settings=settings, expected_snapshot=snapshot)
        first = self.claim_inventory()
        self.assertEqual(first.job.id, self.job.id)
        self.repo.release(first)
        second = self.repo.claim_next()
        self.assertEqual(second.job.id, other.id)

    def test_progress_queries_are_read_only_and_do_not_recover_expired_claims(self):
        claim = self.claim_inventory()
        self.fixture.clock.now += timedelta(seconds=901)
        with self.fixture.users.database.connect() as connection:
            connection.execute("PRAGMA query_only=ON")
            reader = SqliteAudioRefreshRepository(self.fixture.users.database, connection, clock=self.fixture.clock)
            self.assertEqual(reader.get_job(self.job.id).state, "running")
            self.assertEqual(reader.latest_for_owner(self.job.snapshot.app_user_id, self.job.snapshot.profile_id).id, self.job.id)
            self.assertEqual([job.id for job in reader.list_jobs()], [self.job.id])
        with self.assertRaises(AudioRefreshLeaseLostError):
            self.repo.assert_claim(claim)

    def test_media_failure_and_unknown_recovery_states_cannot_look_synchronized(self):
        claim = self.claim_inventory((11,))
        item = self.repo.next_item(claim)
        self.repo.begin_mutation(claim, item, "upload")
        self.mutation("upload")
        self.repo.record_item(claim, item, AudioRefreshItemResult(AudioRefreshCounts(updated=1), mutation_id="upload", sync_state="pending"))
        for raw, expected in (("media_failed", "blocked"), ("unexpected_future_state", "unknown")):
            with self.subTest(raw=raw):
                with self.fixture.users.database.connect() as connection:
                    connection.execute("UPDATE anki_mutation_outcomes SET sync_state=? WHERE mutation_id='upload'", (raw,))
                    connection.commit()
                self.assertEqual(self.repo.get_job(self.job.id).sync_state, expected)
                self.assertEqual(self.repo.reconcile_sync(claim).sync_state, expected)

    def test_ordinary_recording_requires_same_owner_committed_mutation(self):
        recording = AudioRecording("manual", "", "", "a" * 64, "b" * 64, "", "ordinary-edit")
        with self.assertRaises(ValueError):
            self.repo.record_confirmed_recordings(self.job.snapshot, 11, {"word": recording})
        self.mutation("ordinary-edit")
        self.repo.record_confirmed_recordings(self.job.snapshot, 11, {"word": recording})
        self.assertEqual(self.repo.recordings_for_note(self.job.snapshot, 11), {"word": recording})
        self.assertEqual(self.repo.recordings_for_note(replace(self.job.snapshot, account_id="different-account"), 11), {})

    def test_prepared_mutation_identity_and_expected_counts_are_immutable(self):
        claim = self.claim_inventory((11,))
        item = self.repo.next_item(claim)
        planned = AudioRefreshItemResult(AudioRefreshCounts(updated=1), mutation_id="prepared", sync_state="unknown")
        original = self.repo.begin_mutation(claim, item, "prepared", planned_result=planned)
        self.assertEqual(self.repo.begin_mutation(claim, item, "prepared"), original)
        with self.assertRaises(ValueError):
            self.repo.begin_mutation(claim, item, "prepared", planned_result=replace(planned, counts=AudioRefreshCounts(updated=2)))

    def test_late_refresh_recovery_cannot_replace_a_newer_manual_recording(self):
        claim = self.claim_inventory((11, 12))
        item = self.repo.next_item(claim)
        generated = AudioRecording("generated", EDGE_RECIPE, self.job.snapshot.voice_id, "a" * 64, "b" * 64, "c" * 64, "old-refresh")
        planned = AudioRefreshItemResult(AudioRefreshCounts(updated=1), mutation_id="old-refresh", sync_state="pending")
        self.repo.begin_mutation(claim, item, "old-refresh", planned_result=planned, recordings={"word": generated})
        self.mutation("old-refresh", state=PostWriteSyncState.SYNCHRONIZED)
        self.mutation("new-manual", state=PostWriteSyncState.SYNCHRONIZED)
        manual = AudioRecording("manual", "", "", "d" * 64, "e" * 64, "", "new-manual")
        self.repo.record_confirmed_recordings(self.job.snapshot, 11, {"word": manual})
        self.repo.reconcile_sync(claim)
        self.repo.record_recordings(claim, item, {"word": generated})
        self.repo.reconcile_sync(claim)
        self.assertEqual(self.repo.recordings_for_note(self.job.snapshot, 11), {"word": manual})

    def test_verified_collection_allows_next_note_but_cancel_does_not_cancel_media(self):
        claim = self.claim_inventory((11, 12))
        item = self.repo.next_item(claim)
        self.repo.begin_mutation(claim, item, "delivering")
        self.mutation("delivering", state=PostWriteSyncState.MEDIA_PENDING)
        self.repo.record_item(claim, item, AudioRefreshItemResult(AudioRefreshCounts(updated=1), mutation_id="delivering", sync_state="media_pending"))
        self.assertEqual(self.repo.release(claim).state, "queued")
        following = self.repo.claim_next()
        self.assertEqual(self.repo.next_item(following).note_id, 12)
        self.repo.cancel(self.job.id, app_user_id=self.job.snapshot.app_user_id)
        cancelled = self.repo.release(following)
        self.assertEqual((cancelled.state, cancelled.sync_state), ("cancelled", "media_pending"))
        with self.fixture.users.unit_of_work.open() as work:
            self.assertEqual(work.mutation_outcomes.outcome_by_id("delivering").sync_state, "media_pending")
        self.mutation("delivering", state=PostWriteSyncState.SYNCHRONIZED)
        self.assertEqual(self.repo.get_job(self.job.id).sync_state, "synchronized")
        self.assertEqual(self.repo.get_job(self.job.id).state, "cancelled")

    def test_recipe_identity_survives_restart_and_changed_backend_stops_future_notes(self):
        claim = self.claim_inventory((11, 12))
        self.repo.bind_recipe(claim, "index-v3:configuration-a")
        self.repo.release(claim)
        restarted = SqliteAudioRefreshRepository(self.fixture.users.database, clock=self.fixture.clock)
        next_claim = restarted.claim_next()
        restarted.bind_recipe(next_claim, "index-v3:configuration-a")
        with self.assertRaises(AudioRefreshStoppedError):
            restarted.bind_recipe(next_claim, "index-v3:configuration-b")
        job = restarted.get_job(self.job.id)
        self.assertEqual((job.state, job.reason_code), ("cancel_requested", "voice_configuration_changed"))
        with self.assertRaises(AudioRefreshStoppedError):
            restarted.next_item(next_claim)
        stopped = restarted.release(next_claim)
        self.assertEqual((stopped.state, stopped.reason_code), ("cancelled", "voice_configuration_changed"))

    def test_blocked_write_resumes_only_after_later_canonical_commit_proof(self):
        claim = self.claim_inventory((11, 12))
        item = self.repo.next_item(claim)
        planned = AudioRefreshItemResult(AudioRefreshCounts(updated=1), mutation_id="late-proof", sync_state="unknown")
        self.repo.begin_mutation(claim, item, "late-proof", planned_result=planned)
        self.mutation("late-proof", armed=True)
        self.fixture.clock.now += timedelta(seconds=901)
        self.assertIsNone(self.repo.claim_next())
        self.assertEqual(self.repo.get_job(self.job.id).state, "blocked")
        self.mutation("late-proof", state=PostWriteSyncState.SYNCHRONIZED)
        recovered = self.repo.claim_next()
        self.assertIsNotNone(recovered)
        self.assertEqual(self.repo.get_job(self.job.id).counts.updated, 1)
        self.assertEqual(self.repo.next_item(recovered).note_id, 12)

    def test_cancelled_uncertain_work_gains_proven_counts_without_resuming_generation(self):
        claim = self.claim_inventory((11, 12))
        item = self.repo.next_item(claim)
        planned = AudioRefreshItemResult(AudioRefreshCounts(updated=1), mutation_id="cancelled-proof", sync_state="unknown")
        self.repo.begin_mutation(claim, item, "cancelled-proof", planned_result=planned)
        self.mutation("cancelled-proof", armed=True)
        self.fixture.clock.now += timedelta(seconds=901)
        self.assertIsNone(self.repo.claim_next())
        self.repo.cancel(self.job.id, app_user_id=self.job.snapshot.app_user_id)
        self.mutation("cancelled-proof", state=PostWriteSyncState.SYNCHRONIZED)
        self.assertIsNone(self.repo.claim_next())
        cancelled = self.repo.get_job(self.job.id)
        self.assertEqual((cancelled.state, cancelled.counts.updated, cancelled.processed_notes), ("cancelled", 1, 1))

    def test_manual_guards_survive_missing_commit_and_are_scoped_and_append_only(self):
        guard = AudioRecording("manual", "", "", "a" * 64, "b" * 64, "", "not-yet-committed")
        self.repo.prepare_manual_recordings(self.job.snapshot, 11, {"word": guard})
        self.repo.prepare_manual_recordings(self.job.snapshot, 11, {"word": guard})
        self.assertEqual(self.repo.manual_guards_for_note(self.job.snapshot, 11), {"word": (guard,)})
        self.assertEqual(self.repo.manual_guards_for_note(replace(self.job.snapshot, account_id="other"), 11), {})
        self.assertEqual(self.repo.manual_guards_for_note(self.job.snapshot, 12), {})
        with self.assertRaises(ValueError):
            self.repo.prepare_manual_recordings(self.job.snapshot, 11, {"word": replace(guard, media_sha256="c" * 64)})
        with self.assertRaises(AudioRefreshStoppedError):
            self.repo.prepare_manual_recordings(replace(self.job.snapshot, account_id="other"), 11, {"word": guard})


if __name__ == "__main__":
    unittest.main()
