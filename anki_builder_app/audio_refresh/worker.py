"""Durable one-note quanta, cancellation and restart-safe refresh ownership."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import logging
import math
import threading
from typing import Iterator

from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.anki_runtime.errors import AnkiBusyError, AnkiConflictError, AnkiRuntimeUnavailableError
from anki_builder_app.deck_content.mutation_results import MutationRecoveryRequiredError, PreWriteSyncError
from anki_builder_app.libs.tts.priority import TtsBusyError

from .models import (
    AudioRefreshClaim, AudioRefreshCounts, AudioRefreshItem, AudioRefreshItemResult,
    AudioRefreshLeaseLostError, AudioRefreshStoppedError,
)
from .ports import AudioRefreshRepository
from .processor import AudioRefreshProcessor

LOGGER = logging.getLogger(__name__)


class _LeaseHeartbeat:
    def __init__(self, repository: AudioRefreshRepository, claim: AudioRefreshClaim, interval_seconds: float) -> None:
        self.repository = repository
        self.claim = claim
        self.interval_seconds = interval_seconds
        self.stop = threading.Event()
        self.failure: Exception | None = None
        self.thread = threading.Thread(target=self._run, name="audio-refresh-lease", daemon=True)

    def _run(self) -> None:
        while not self.stop.wait(self.interval_seconds):
            try:
                self.repository.renew_lease(self.claim)
            except Exception as error:
                self.failure = error
                return

    def checkpoint(self) -> None:
        if self.failure is not None:
            raise self.failure
        self.repository.assert_claim(self.claim)


@contextmanager
def _heartbeat(
    repository: AudioRefreshRepository, claim: AudioRefreshClaim, interval_seconds: float,
) -> Iterator[_LeaseHeartbeat]:
    lease = _LeaseHeartbeat(repository, claim, interval_seconds)
    lease.thread.start()
    try:
        yield lease
    finally:
        lease.stop.set()
        lease.thread.join()


@dataclass(frozen=True)
class AudioRefreshWorker:
    repository: AudioRefreshRepository
    processor: AudioRefreshProcessor
    heartbeat_interval_seconds: float = 30

    def __post_init__(self) -> None:
        if not math.isfinite(self.heartbeat_interval_seconds) or self.heartbeat_interval_seconds <= 0:
            raise ValueError("audio refresh heartbeat interval must be finite and positive")

    def run_once(self) -> bool:
        claim = self.repository.claim_next()
        if claim is None:
            return False
        item: AudioRefreshItem | None = None
        try:
            with _heartbeat(self.repository, claim, self.heartbeat_interval_seconds) as lease:
                job = self.repository.assert_claim(claim)
                if job.total_notes is None:
                    note_ids = self.processor.runtime.inventory(job)
                    lease.checkpoint()
                    self.repository.set_inventory(claim, note_ids)
                else:
                    item = self.repository.next_item(claim)
                    if item is not None:
                        if item.mutation_id:
                            # Only canonical reconciliation may resolve a prior
                            # write. Never regenerate/replay it from lease expiry.
                            self.repository.reconcile_sync(claim)
                            self.repository.defer(claim, reason_code="waiting_for_sync")
                            return True
                        result = self.processor.process(
                            claim, item, mutation_id=new_operation_id(),
                            checkpoint=lease.checkpoint,
                        )
                        self.repository.record_item(claim, item, result)
                self.repository.release(claim)
        except (AnkiBusyError, AnkiRuntimeUnavailableError, TtsBusyError):
            self._defer(claim, "waiting_for_runtime")
        except AudioRefreshStoppedError:
            try:
                self.repository.cancel_claim(claim, reason_code="refresh_stopped")
            except AudioRefreshLeaseLostError:
                pass
            self._defer(claim, "refresh_stopped")
        except AudioRefreshLeaseLostError:
            # A replacement owner, or a blocked uncertain mutation, now owns
            # recovery. The stale worker must not alter progress or cleanup.
            pass
        except PreWriteSyncError as error:
            if item is not None:
                try:
                    item = self.repository.clear_unstarted_mutation(claim, item)
                    if not error.retryable:
                        self.repository.record_item(claim, item, AudioRefreshItemResult(
                            counts=AudioRefreshCounts(failed=2), generation_state="failed",
                            reason_code="prewrite_sync_unavailable",
                        ))
                except (AudioRefreshLeaseLostError, AudioRefreshStoppedError, ValueError):
                    pass
            self._defer(claim, "waiting_for_sync")
        except AnkiConflictError:
            if item is not None:
                try:
                    self.repository.record_item(claim, item, AudioRefreshItemResult(
                        counts=AudioRefreshCounts(preserved=2), generation_state="preserved",
                        reason_code="note_changed",
                    ))
                except (AudioRefreshLeaseLostError, AudioRefreshStoppedError, ValueError):
                    # A fenced identity or a replacement owner must survive an
                    # error raised while handling the original conflict.
                    pass
            self._defer(claim, "note_changed", delay=0)
        except MutationRecoveryRequiredError:
            # The item already contains the stable pre-write identity, planned
            # counts and media digests. Keep those for authoritative recovery.
            self._defer(claim, "mutation_recovery_required")
        except Exception as error:
            LOGGER.warning("Audio refresh quantum failed job=%s failure_type=%s", claim.job.id, type(error).__name__)
            # defer marks any fenced write uncertain rather than erasing it.
            # A generation-only failure is safe to expose for explicit retry.
            if item is not None:
                try:
                    self.repository.record_item(claim, item, AudioRefreshItemResult(
                        counts=AudioRefreshCounts(failed=2), generation_state="failed",
                        reason_code="audio_generation_failed",
                    ))
                except (AudioRefreshLeaseLostError, AudioRefreshStoppedError, ValueError):
                    # record_item rejects dropping a persisted write identity.
                    # Do not advance inventory while handling this note's error.
                    pass
            self._defer(claim, "worker_error")
        return True

    def _defer(self, claim: AudioRefreshClaim, reason: str, *, delay: int = 5) -> None:
        try:
            self.repository.defer(claim, delay_seconds=delay, reason_code=reason)
        except (AudioRefreshLeaseLostError, AudioRefreshStoppedError):
            pass
