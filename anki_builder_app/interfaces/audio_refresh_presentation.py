"""Shared, content-free wording for persisted audio refresh progress."""

from __future__ import annotations

from anki_builder_app.audio_refresh.models import AudioRefreshJob


STATE_LABELS = {
    "queued": "Queued",
    "running": "Updating audio",
    "waiting_sync": "Waiting for sync",
    "completed": "Audio processing finished",
    "completed_with_errors": "Finished with failed clips",
    "cancel_requested": "Stopping after the current note",
    "cancelled": "Cancelled",
    "blocked": "Needs attention",
}
GENERATION_LABELS = {
    "pending": "Waiting to prepare notes",
    "running": "Updating existing word and sentence audio",
    "completed": "Audio processing finished",
    "failed": "Audio processing has failures",
    "preserved": "Custom audio preserved",
    "uncertain": "Checking a previous write",
    "cancelled": "Future notes stopped",
}
SYNC_LABELS = {
    "not_required": "No sync needed",
    "pending": "Collection sync pending; continues automatically",
    "media_pending": "Audio upload pending; continues automatically",
    "synchronized": "Sync complete. Sync your Anki app to download the audio.",
    "blocked": "Sync needs attention",
    "remote_state_conflict": "Sync conflict needs recovery",
    "unknown": "Sync status needs verification",
    "discarded_by_server_recovery": "Previous changes were superseded by recovery",
}
REASON_LABELS = {
    "cancelled_by_owner": "Cancellation requested; completed updates are kept.",
    "voice_changed": "The saved voice changed. Review the profile settings.",
    "voice_configuration_changed": "The voice model changed. Confirm a new audio update to continue.",
    "account_binding_changed": "The account or profile changed. Review the profile settings.",
    "target_changed": "The profile or deck changed. Review the profile settings.",
    "worker_lease_expired": "Recovering interrupted work before continuing.",
    "mutation_recovery_required": "A previous write needs recovery before continuing.",
    "waiting_for_sync": "Waiting for the existing sync queue.",
    "waiting_for_runtime": "Waiting for Anki or speech capacity. The update continues automatically.",
    "prewrite_sync_unavailable": "Waiting for collection sync before updating another note.",
    "note_changed": "A note changed during the update; its edits were preserved.",
    "refresh_stopped": "Further updates stopped. Review the profile settings.",
    "audio_generation_failed": "Some audio could not be generated.",
    "synthesis_failed": "Some audio could not be generated.",
    "no_eligible_audio": "Existing audio was preserved; no eligible clips needed updating.",
    "worker_error": "The update is paused and will check again automatically.",
    "failed_items": "Some audio clips failed. Retry is available after audio processing and collection sync settle.",
}


def wait_reason(job: AudioRefreshJob) -> str:
    """Never expose unrecognized stored diagnostics as user-facing text."""
    if not job.reason_code:
        return ""
    return REASON_LABELS.get(job.reason_code, "This update needs attention. Check its current phase and sync status.")


def can_retry_failed(job: AudioRefreshJob) -> bool:
    """A retry is an explicit new attempt after generation and sync settle."""
    return (
        job.state == "completed_with_errors"
        and job.counts.failed > 0
        and job.sync_state in {"not_required", "synchronized"}
    )
