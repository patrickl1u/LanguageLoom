"""Tests for card formatting helpers."""

from __future__ import annotations

import unittest

from anki_builder_app.deck_content.formatting import (
    render_mutation_sync,
    render_summary,
)
from anki_builder_app.deck_content.models import UpsertSummary
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    MutationResult,
    MutationCommitState,
    PostWriteSyncOutcome,
    PostWriteSyncState,
    PreWriteSyncOutcome,
    PreWriteSyncState,
    no_change_mutation,
)


class CardFormattingTests(unittest.TestCase):
    """Verify reusable card formatting behavior."""

    def test_render_summary_limits_messages(self) -> None:
        summary = UpsertSummary(
            parsed_terms=["å‹™å¯¦"],
            total_candidates=1,
            added=1,
            updated=0,
            rejected=0,
            candidates=[],
            messages=[f"message {index}" for index in range(14)],
            positioning_results=[],
            mutation=no_change_mutation(MutationIdentity("test-formatting")),
        )

        text = render_summary(summary)

        self.assertIn("Results:", text)
        self.assertIn("message 0", text)
        self.assertIn("and 2 more", text)

    def test_media_pending_is_informational_after_collection_sync(self) -> None:
        text = render_mutation_sync(
            _mutation_with_sync(PostWriteSyncState.MEDIA_PENDING)
        )

        self.assertEqual(
            text,
            "Pre-write collection sync passed. Saved locally and synced to "
            "AnkiWeb. Media synchronization is queued.",
        )
        self.assertNotIn("attention", text)

    def test_pending_sync_reports_queued_recovery_without_manual_retry(self) -> None:
        text = render_mutation_sync(
            _mutation_with_sync(PostWriteSyncState.PENDING)
        )

        self.assertEqual(
            text,
            "Pre-write collection sync passed. Saved locally. AnkiWeb sync is "
            "pending confirmation and recovery "
            "is queued. Do not retry this mutation.",
        )
        self.assertNotIn("/anki_sync", text)

    def test_blocked_sync_requires_administrator_attention(self) -> None:
        text = render_mutation_sync(
            _mutation_with_sync(PostWriteSyncState.BLOCKED)
        )

        self.assertEqual(
            text,
            "Pre-write collection sync passed. Saved locally. AnkiWeb sync "
            "requires administrator attention. "
            "Do not retry this mutation.",
        )
        self.assertNotIn("/anki_sync", text)

    def test_successful_collection_sync_is_explicit(self) -> None:
        text = render_mutation_sync(
            _mutation_with_sync(PostWriteSyncState.SYNCHRONIZED)
        )

        self.assertEqual(
            text,
            "Pre-write collection sync passed. Saved locally and synced to AnkiWeb.",
        )

    def test_no_change_does_not_claim_a_local_save(self) -> None:
        text = render_mutation_sync(
            no_change_mutation(
                MutationIdentity("no-change"),
                pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
            )
        )

        self.assertEqual(
            text,
            "Pre-write collection sync passed. No local changes were needed.",
        )

    def test_disabled_sync_is_explicit(self) -> None:
        result = MutationResult(
            identity=MutationIdentity("disabled-sync"),
            commit_state=MutationCommitState.COMMITTED,
            pre_sync=PreWriteSyncOutcome(PreWriteSyncState.NOT_REQUESTED),
            sync=PostWriteSyncOutcome(PostWriteSyncState.NOT_REQUESTED),
        )

        self.assertEqual(
            render_mutation_sync(result),
            "Pre-write collection sync was not requested. Saved locally. AnkiWeb "
            "sync was not requested.",
        )


def _mutation_with_sync(state: PostWriteSyncState) -> MutationResult:
    return MutationResult(
        identity=MutationIdentity(f"mutation-{state.value}"),
        commit_state=MutationCommitState.COMMITTED,
        pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
        sync=PostWriteSyncOutcome(state, sync_job_id="job-1"),
    )


if __name__ == "__main__":
    unittest.main()
