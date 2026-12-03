"""Worker quanta use real leases and deterministic external processing ports."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest

from anki_builder_app.audio_refresh.models import (
    AudioRefreshCounts, AudioRefreshItemResult, AudioRefreshStoppedError,
)
from anki_builder_app.audio_refresh.repository import SqliteAudioRefreshRepository
from anki_builder_app.audio_refresh.worker import AudioRefreshWorker
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity, PostWriteSyncOutcome, PostWriteSyncState,
    PreWriteSyncOutcome, PreWriteSyncRetryableError, PreWriteSyncState,
    armed_mutation, pending_mutation,
)
from anki_builder_app.libs.tts.priority import TtsBusyError
from tests.helpers.audio_refresh import refresh_fixture


class _Inventory:
    def __init__(self, ids=(11, 12)):
        self.ids = ids
        self.calls = 0

    def inventory(self, _job):
        self.calls += 1
        return list(self.ids)


class _Processor:
    def __init__(self, action=None, *, ids=(11, 12)):
        self.runtime = _Inventory(ids)
        self.action = action
        self.calls = []

    def process(self, claim, item, *, mutation_id, checkpoint):
        self.calls.append(item.note_id)
        checkpoint()
        if self.action is not None:
            return self.action(claim, item, mutation_id, checkpoint)
        return AudioRefreshItemResult(AudioRefreshCounts(current=2))


class _RenewalRepository(SqliteAudioRefreshRepository):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.renewed = threading.Event()
        self.renewal_thread = None
        self.allow_renewal = threading.Event()
        self.allow_renewal.set()

    def renew_lease(self, claim):
        if not self.allow_renewal.wait(5):
            raise AssertionError("test did not release heartbeat renewal")
        result = super().renew_lease(claim)
        self.renewal_thread = threading.current_thread()
        self.renewed.set()
        return result


class AudioRefreshWorkerTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.fixture = refresh_fixture(Path(self.directory.name) / "users.sqlite3")
        self.repo = self.fixture.repository
        self.job = self.fixture.start()

    def inventory(self, worker):
        self.assertTrue(worker.run_once())
        self.assertEqual(self.repo.get_job(self.job.id).total_notes, 2)

    def outcome(self, mutation_id, *, armed=False, state=PostWriteSyncState.PENDING):
        factory = armed_mutation if armed else pending_mutation
        result = factory(MutationIdentity(mutation_id), pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED))
        result = replace(result, sync=PostWriteSyncOutcome(state, sync_job_id="synthetic-sync"))
        with self.fixture.users.unit_of_work.open() as work:
            work.mutation_outcomes.record(result, app_user_id=self.job.snapshot.app_user_id, operation_name="audio_refresh_commit", sync_job_id="synthetic-sync")

    def test_inventory_and_each_note_are_separate_durable_quanta(self):
        processor = _Processor()
        worker = AudioRefreshWorker(self.repo, processor)
        self.inventory(worker)
        self.assertEqual(processor.calls, [])
        self.assertTrue(worker.run_once())
        self.assertEqual(processor.calls, [11])
        self.assertEqual(self.repo.get_job(self.job.id).processed_notes, 1)
        self.assertTrue(worker.run_once())
        self.assertEqual(processor.calls, [11, 12])
        self.assertEqual(self.repo.get_job(self.job.id).state, "completed")
        self.assertFalse(worker.run_once())

    def test_retryable_preflight_yields_same_note_without_counting_failed_clips(self):
        def temporarily_busy(*_args):
            raise PreWriteSyncRetryableError(PreWriteSyncOutcome(
                PreWriteSyncState.RETRYABLE_FAILURE, error_code="anki_sync_in_progress",
            ))
        processor = _Processor(temporarily_busy)
        worker = AudioRefreshWorker(self.repo, processor)
        self.inventory(worker)
        self.assertTrue(worker.run_once())
        waiting = self.repo.get_job(self.job.id)
        self.assertEqual((waiting.state, waiting.processed_notes, waiting.counts.failed), ("queued", 0, 0))
        processor.action = None
        self.fixture.clock.now += timedelta(seconds=6)
        worker.run_once()
        self.assertEqual(processor.calls, [11, 11])

    def test_runtime_binding_stop_is_persisted_instead_of_repeated_forever(self):
        def changed(*_args):
            raise AudioRefreshStoppedError("voice_configuration_changed")
        worker = AudioRefreshWorker(self.repo, _Processor(changed))
        self.inventory(worker)
        self.assertTrue(worker.run_once())
        stopped = self.repo.get_job(self.job.id)
        self.assertEqual(stopped.state, "cancelled")
        self.assertTrue(stopped.cancel_requested)
        self.fixture.clock.now += timedelta(seconds=6)
        self.assertFalse(worker.run_once())

    def test_busy_provider_defers_and_returns_the_global_claim(self):
        def busy(*_args):
            raise TtsBusyError("interactive inference is active")
        worker = AudioRefreshWorker(self.repo, _Processor(busy))
        self.inventory(worker)
        worker.run_once()
        job = self.repo.get_job(self.job.id)
        self.assertEqual((job.state, job.processed_notes, job.counts.failed), ("queued", 0, 0))
        self.fixture.clock.now += timedelta(seconds=6)
        self.assertIsNotNone(self.repo.claim_next())

    def test_cancel_during_generation_prevents_write_and_drains_heartbeat(self):
        started, resume = threading.Event(), threading.Event()
        passed_checkpoint = []
        def active(_claim, _item, _mutation_id, checkpoint):
            started.set()
            if not resume.wait(5):
                raise AssertionError("test did not release active synthesis")
            checkpoint()
            passed_checkpoint.append(True)
            return AudioRefreshItemResult(AudioRefreshCounts(current=2))
        worker = AudioRefreshWorker(self.repo, _Processor(active))
        self.inventory(worker)
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(worker.run_once)
            try:
                self.assertTrue(started.wait(5))
                self.repo.cancel(self.job.id, app_user_id=self.job.snapshot.app_user_id)
            finally:
                resume.set()
            self.assertTrue(future.result(timeout=5))
        self.assertEqual(passed_checkpoint, [])
        self.assertEqual(self.repo.get_job(self.job.id).state, "cancelled")

    def test_expired_fenced_write_is_not_sent_back_to_processor(self):
        claim = self.repo.claim_next()
        self.repo.set_inventory(claim, [11])
        item = self.repo.next_item(claim)
        self.repo.begin_mutation(claim, item, "unproven-write")
        self.outcome("unproven-write", armed=True)
        self.fixture.clock.now += timedelta(seconds=901)
        processor = _Processor()
        self.assertFalse(AudioRefreshWorker(self.repo, processor).run_once())
        self.assertEqual(processor.calls, [])
        self.assertEqual(self.repo.get_job(self.job.id).state, "blocked")

    def test_restart_reconciles_proven_write_without_regenerating_or_replaying(self):
        claim = self.repo.claim_next()
        self.repo.set_inventory(claim, [11])
        item = self.repo.next_item(claim)
        self.repo.begin_mutation(claim, item, "proven-write", planned_result=AudioRefreshItemResult(
            AudioRefreshCounts(updated=2), mutation_id="proven-write", sync_state="pending",
        ))
        self.outcome("proven-write", state=PostWriteSyncState.MEDIA_PENDING)
        self.fixture.clock.now += timedelta(seconds=901)
        processor = _Processor()
        worker = AudioRefreshWorker(self.repo, processor)
        self.assertTrue(worker.run_once())
        self.assertEqual(processor.calls, [])
        self.assertEqual(self.repo.get_job(self.job.id).counts.updated, 2)
        self.outcome("proven-write", state=PostWriteSyncState.SYNCHRONIZED)
        self.fixture.clock.now += timedelta(seconds=6)
        self.assertFalse(worker.run_once())
        self.assertEqual(processor.calls, [])
        self.assertEqual(self.repo.get_job(self.job.id).state, "completed")

    def test_heartbeat_renews_through_slow_provider_and_stops_on_quantum_exit(self):
        started, resume = threading.Event(), threading.Event()
        repository = _RenewalRepository(self.fixture.users.database, clock=self.fixture.clock, lease_seconds=10)
        def active(_claim, _item, _mutation_id, checkpoint):
            started.set()
            if not resume.wait(5):
                raise AssertionError("test did not release active synthesis")
            checkpoint()
            return AudioRefreshItemResult(AudioRefreshCounts(current=2))
        worker = AudioRefreshWorker(repository, _Processor(active), heartbeat_interval_seconds=0.01)
        self.inventory(worker)
        repository.renewed.clear()
        repository.allow_renewal.clear()
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(worker.run_once)
            try:
                self.assertTrue(started.wait(5))
                self.fixture.clock.now += timedelta(seconds=5)
                # Only a renewal committed after this clock advance can cover
                # the next six seconds. An earlier heartbeat is insufficient.
                repository.allow_renewal.set()
                self.assertTrue(repository.renewed.wait(5))
                self.fixture.clock.now += timedelta(seconds=6)
            finally:
                repository.allow_renewal.set()
                resume.set()
            self.assertTrue(future.result(timeout=5))
        self.assertEqual(self.repo.get_job(self.job.id).processed_notes, 1)
        self.assertIsNotNone(repository.renewal_thread)
        self.assertFalse(repository.renewal_thread.is_alive())

    def test_generation_failure_is_content_free_and_available_for_explicit_retry(self):
        def fail(*_args):
            raise RuntimeError("private-note-and-credential-canary")
        worker = AudioRefreshWorker(self.repo, _Processor(fail))
        self.inventory(worker)
        with self.assertLogs("anki_builder_app.audio_refresh.worker", level="WARNING") as captured:
            worker.run_once()
        self.assertIn("RuntimeError", " ".join(captured.output))
        self.assertNotIn("private-note-and-credential-canary", " ".join(captured.output))
        job = self.repo.get_job(self.job.id)
        self.assertEqual((job.counts.failed, job.processed_notes), (2, 1))

    def test_failure_after_proven_write_cannot_mark_the_next_unvisited_note_failed(self):
        def after_write(claim, item, mutation_id, _checkpoint):
            self.repo.begin_mutation(claim, item, mutation_id, planned_result=AudioRefreshItemResult(
                AudioRefreshCounts(updated=2), mutation_id=mutation_id, sync_state="pending",
            ))
            self.outcome(mutation_id, state=PostWriteSyncState.MEDIA_PENDING)
            raise RuntimeError("progress acknowledgement failed")
        processor = _Processor(after_write)
        worker = AudioRefreshWorker(self.repo, processor)
        self.inventory(worker)
        with self.assertLogs("anki_builder_app.audio_refresh.worker", level="WARNING"):
            worker.run_once()
        job = self.repo.get_job(self.job.id)
        self.assertEqual((job.state, job.processed_notes, job.counts.failed), ("queued", 1, 0))
        self.assertEqual(job.counts.updated, 2)
        processor.action = None
        self.fixture.clock.now += timedelta(seconds=6)
        worker.run_once()
        self.assertEqual(processor.calls, [11, 12])


if __name__ == "__main__":
    unittest.main()
