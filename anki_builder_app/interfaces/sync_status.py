"""Shared plain-language feedback for persisted Anki synchronization."""

from anki_builder_app.deck_content.formatting import render_mutation_sync as render_original_sync
from anki_builder_app.deck_content.mutation_results import MutationResult, PostWriteSyncState
from anki_builder_app.user_sync.status import UserSyncStatus


def sync_status_text(status: UserSyncStatus) -> str:
    if status.state == "media_pending":
        retry = " The upload will retry automatically." if status.retrying else ""
        return (
            "Card saved to AnkiWeb. Audio is still uploading automatically."
            + retry + " Check /anki_status if this message stops updating."
        )
    return {
        "synchronized": "Card and audio synced to AnkiWeb. Sync your Anki app to download them.",
        "media_failed": "Card saved to AnkiWeb, but audio upload failed. Run /anki_sync to retry; do not add the card again.",
        "pending": "Card saved locally. AnkiWeb sync is pending and will continue automatically. Do not add it again. Check /anki_status for progress.",
        "blocked": "Anki sync needs attention. Do not repeat the card change; ask an administrator to inspect it.",
        "remote_state_conflict": "AnkiWeb did not retain the saved card state. Review the refreshed preview before saving again.",
        "discarded_by_server_recovery": "This local change was discarded during account recovery.",
        "not_connected": "Connect your Anki account with /setup to view sync status.",
        "idle": "Your Anki account is connected. No synchronization has completed yet.",
        "not_requested": "Saved locally. AnkiWeb sync was not requested.",
    }.get(status.state, "Sync status is unavailable. Check /anki_status before repeating the card change.")


def render_mutation_sync(result: MutationResult) -> str:
    if result.sync.state in {PostWriteSyncState.MEDIA_PENDING, PostWriteSyncState.SYNCHRONIZED}:
        return sync_status_text(UserSyncStatus(result.sync.state.value))
    return render_original_sync(result)
