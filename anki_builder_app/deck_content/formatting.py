"""Formatting helpers for card command responses."""

from __future__ import annotations

from .models import UpsertSummary
from .mutation_results import (
    EditMutationResult,
    MutationCommitState,
    MutationResult,
    PostWriteSyncState,
    PreWriteSyncState,
)


def render_mutation_sync(result: MutationResult) -> str:
    """Describe both collection-sync boundaries and the local commit exactly."""

    if result.pre_sync.state is PreWriteSyncState.SYNCHRONIZED:
        preface = "Pre-write collection sync passed."
    elif result.pre_sync.state is PreWriteSyncState.NOT_REQUESTED:
        preface = "Pre-write collection sync was not requested."
    else:
        return "Pre-write collection sync did not pass. Nothing was saved."

    if result.commit_state is MutationCommitState.NO_CHANGES:
        return f"{preface} No local changes were needed."

    if result.sync.state is PostWriteSyncState.SYNCHRONIZED:
        completion = "Saved locally and synced to AnkiWeb."
    elif result.sync.state is PostWriteSyncState.MEDIA_PENDING:
        completion = (
            "Saved locally and synced to AnkiWeb. Media synchronization is queued."
        )
    elif result.sync.state is PostWriteSyncState.PENDING:
        completion = (
            "Saved locally. AnkiWeb sync is pending confirmation and recovery "
            "is queued. Do not retry this mutation."
        )
    elif result.sync.state is PostWriteSyncState.BLOCKED:
        completion = (
            "Saved locally. AnkiWeb sync requires administrator attention. "
            "Do not retry this mutation."
        )
    elif result.sync.state is PostWriteSyncState.REMOTE_STATE_CONFLICT:
        completion = (
            "AnkiWeb did not retain the saved card state. Review the refreshed "
            "preview before saving again."
        )
    elif result.sync.state is PostWriteSyncState.DISCARDED_BY_SERVER_RECOVERY:
        completion = (
            "The local mutation was discarded by server-authoritative recovery."
        )
    else:
        completion = "Saved locally. AnkiWeb sync was not requested."
    return f"{preface} {completion}"


def render_edit_mutation_result(
    result: EditMutationResult,
    success_message: str,
) -> str:
    """Render a completed edit independently from its sync outcome."""

    sync_status = render_mutation_sync(result.mutation)
    return f"{success_message}\n{sync_status}"


def render_summary(summary: UpsertSummary) -> str:
    """Return a Discord-safe text summary for an upsert result."""
    lines: list[str] = []
    preview = summary.messages[:12]
    if preview:
        lines.extend(["", "Results:"])
        lines.extend(f"- {line}" for line in preview)
        if len(summary.messages) > len(preview):
            lines.append(f"- ... and {len(summary.messages) - len(preview)} more")

    lines.extend(["", render_mutation_sync(summary.mutation)])

    text = "\n".join(lines)
    if len(text) > 1800:
        text = text[:1750].rstrip() + "\n..."
    return text
