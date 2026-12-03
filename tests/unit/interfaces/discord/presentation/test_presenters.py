"""Tests for Discord message presenters."""

from __future__ import annotations

import unittest

from anki_builder_app.deck_content.models import CardPositioningResult, UpsertSummary
from anki_builder_app.deck_content.mutation_results import (
    MutationCommitState,
    MutationIdentity,
    MutationResult,
    PostWriteSyncOutcome,
    PostWriteSyncState,
    PreWriteSyncOutcome,
    PreWriteSyncState,
    no_change_mutation,
    pending_mutation,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.deck_content.workflows.note_state import NoteEditState


class DiscordMessagePresenterTests(unittest.TestCase):
    def test_add_cards_summary_groups_results_without_emoji(self) -> None:
        summary = UpsertSummary(
            parsed_terms=["term-a", "term-b"],
            total_candidates=3,
            added=1,
            updated=1,
            rejected=1,
            candidates=[],
            messages=[
                "added term-a (Verb)",
                "updated/moved term-b (Noun)",
                "rejected term-c (Adj)",
            ],
            positioning_results=[],
            mutation=_committed_sync(PostWriteSyncState.SYNCHRONIZED),
        )

        payload = DiscordMessagePresenter().add_cards_summary(summary)

        self.assertEqual(
            payload.content,
            "Add Cards: added=1 updated=1 suspended=0 rejected=1 total=3\n"
            "Card and audio synced to AnkiWeb. Sync your Anki app to download them.",
        )
        self.assertEqual(payload.embeds[0].title, "Add Cards")
        field_names = [field.name for field in payload.embeds[0].fields]
        self.assertEqual(field_names[:3], ["Created", "Updated", "Rejected"])
        self.assertNotIn("\u2705", payload.embeds[0].fields[0].value)
        self.assertNotIn("\u274c", payload.embeds[0].fields[2].value)

    def test_add_cards_summary_includes_queue_positioning(self) -> None:
        summary = UpsertSummary(
            parsed_terms=["term-a"],
            total_candidates=1,
            added=1,
            updated=0,
            rejected=0,
            candidates=[],
            messages=["added term-a (Verb)"],
            positioning_results=[
                CardPositioningResult(
                    label="term-a",
                    card_ids=(201,),
                    action="added",
                    status="moved",
                    reason="frequency rank",
                    current_ranks=(13,),
                    new_ranks=(4,),
                    current_due_values=(41,),
                    new_due_values=(11,),
                    frequency=42,
                    matched_term="term-a",
                    updated_due_count=4,
                )
            ],
            mutation=_committed_sync(PostWriteSyncState.SYNCHRONIZED),
        )

        payload = DiscordMessagePresenter().add_cards_summary(summary)

        field = payload.embeds[0].fields[1]
        self.assertEqual(field.name, "Queue Position")
        self.assertIn("profile frequency rank 13 -> 4", field.value)
        self.assertIn("Anki due value #41 -> #11", field.value)
        self.assertIn("frequency 42 for term-a", field.value)

    def test_add_cards_summary_reports_committed_add_with_pending_sync(self) -> None:
        summary = UpsertSummary(
            parsed_terms=["term"],
            total_candidates=1,
            added=1,
            updated=0,
            rejected=0,
            candidates=[],
            messages=["added term"],
            positioning_results=[],
            mutation=pending_mutation(
                MutationIdentity("pending-add"),
                pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
            ),
        )

        payload = DiscordMessagePresenter().add_cards_summary(summary)

        self.assertIn("Saved locally", payload.content)
        self.assertIn("Do not retry", payload.content)
        self.assertEqual(payload.embeds[0].color, 0xD69E2E)

    def test_add_cards_summary_hides_internal_queue_positioning_failure(self) -> None:
        summary = UpsertSummary(
            parsed_terms=["term"],
            total_candidates=1,
            added=1,
            updated=0,
            rejected=0,
            candidates=[],
            messages=["added term"],
            positioning_results=[
                CardPositioningResult(
                    label="term",
                    card_ids=(201,),
                    action="added",
                    status="failed",
                    reason=(
                        "1 validation error for FrequencyLookupRequest\n"
                        "https://errors.pydantic.dev/2.13/v/too_long"
                    ),
                )
            ],
            mutation=_committed_sync(PostWriteSyncState.SYNCHRONIZED),
        )

        payload = DiscordMessagePresenter().add_cards_summary(summary)

        positioning = payload.embeds[0].fields[1].value
        self.assertIn("check its position in Anki", positioning)
        self.assertNotIn("pydantic", positioning)
        self.assertNotIn("validation error", positioning)

    def test_add_cards_summary_reports_queued_media_as_success(self) -> None:
        identity = MutationIdentity("media-add")
        summary = UpsertSummary(
            parsed_terms=["term"],
            total_candidates=1,
            added=1,
            updated=0,
            rejected=0,
            candidates=[],
            messages=["added term"],
            positioning_results=[],
            mutation=MutationResult(
                identity=identity,
                commit_state=MutationCommitState.COMMITTED,
                pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
                sync=PostWriteSyncOutcome(
                    PostWriteSyncState.MEDIA_PENDING,
                    sync_job_id="job-1",
                ),
            ),
        )

        payload = DiscordMessagePresenter().add_cards_summary(summary)

        self.assertIn("Audio is still uploading automatically", payload.content)
        self.assertEqual(payload.embeds[0].color, 0x2F855A)

    def test_no_change_summary_reports_sync_without_claiming_a_save(self) -> None:
        summary = UpsertSummary(
            parsed_terms=["term"],
            total_candidates=1,
            added=0,
            updated=0,
            rejected=1,
            candidates=[],
            messages=["rejected term"],
            positioning_results=[],
            mutation=no_change_mutation(
                MutationIdentity("no-change"),
                pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
            ),
        )

        payload = DiscordMessagePresenter().add_cards_summary(summary)

        self.assertIn("No local changes were needed", payload.content)
        self.assertNotIn("Saved locally", payload.content)

    def test_edit_preview_keeps_short_content_and_identity_footer(self) -> None:
        state = NoteEditState(
            note_id=123,
            note_key="note-key",
            revision="test-revision",
            fields={},
            profile_id="profile-a",
            template_id="template-a",
            display_label="Display Term",
        )

        payload = DiscordMessagePresenter().edit_card_preview(
            term="term",
            state=state,
            rendered_card="**Display Term**\nDefinition: value",
        )

        self.assertEqual(payload.content, "Edit card: Display Term")
        self.assertEqual(payload.embeds[0].title, "Edit Card: Display Term")
        self.assertIn("Definition: value", payload.embeds[0].description)
        self.assertEqual(payload.embeds[0].footer, "profile=profile-a | template=template-a | note=123")

    def test_edit_preview_unescapes_html_entities(self) -> None:
        state = NoteEditState(
            note_id=123,
            note_key="note-key",
            revision="test-revision",
            fields={},
            display_label="Display Term",
        )

        payload = DiscordMessagePresenter().edit_card_preview(
            term="term",
            state=state,
            rendered_card="Pinyin: `x\u012bn&#x27;\u0101nl\u01d0d\u00e9`",
        )

        self.assertIn("Pinyin: `x\u012bn'\u0101nl\u01d0d\u00e9`", payload.embeds[0].description)
        self.assertNotIn("&#x27;", payload.embeds[0].description)

    def test_note_selection_summarizes_overflow(self) -> None:
        notes = [
            NoteEditState(
                note_id=index,
                note_key=f"key-{index}",
                fields={},
                revision="test-revision",
            )
            for index in range(15)
        ]

        payload = DiscordMessagePresenter().note_selection(
            term="term",
            notes=notes,
            action="edit",
        )

        self.assertEqual(payload.embeds[0].title, "Select Card to Edit")
        self.assertEqual(payload.embeds[0].fields[-1].name, "More Cards")


def _committed_sync(state: PostWriteSyncState) -> MutationResult:
    return MutationResult(
        identity=MutationIdentity(f"presenter-{state.value}"),
        commit_state=MutationCommitState.COMMITTED,
        pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
        sync=PostWriteSyncOutcome(state),
    )


if __name__ == "__main__":
    unittest.main()
