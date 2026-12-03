"""Rebuild preparation admission and retained-preview contracts."""
import unittest
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.rebuild import RebuildPreview
from anki_builder_app.interfaces.discord.edit_sessions.models import RebuildPreviewGenerationInProgressError, RebuildPreviewNotCurrentError
from tests.helpers.edit_sessions import build_edit_session_services


from anki_builder_app.deck_content.workflows.selective_add_models import (CardScheduleSummary, RebuildSelectionState)
from anki_builder_app.interfaces.discord.edit_sessions.models import (AutoSplitReviewSaveInProgressError, RebuildSelectionNotCurrentError)
from tests.helpers.edit_session_fixtures import (
    fixture_state,
    fixture_selection,
    fixture_review_selection,
    fixture_review_provenance,
    fixture_review_dispositions,
    fixture_selective_candidate,
)


class RebuildGenerationTests(unittest.TestCase):
    def test_preparation_blocks_navigation_and_save_and_preserves_retry(self):
        services = build_edit_session_services()
        session = services.core.create(NoteEditState(1, "one", {}, "rev"), user_id=123, guild_id=None)
        service = services.rebuild
        original = RebuildPreview((("Definition", "original"),), None, None, "", "", ())
        _, old = service.set_preview(session, original)
        with self.assertRaises(RebuildPreviewNotCurrentError):
            service.begin_generation(session, selection_revision=services.core.get(session).rebuild_selection_revision + 1)
        claim = service.begin_generation(session)
        for action in (lambda: service.begin_generation(session), lambda: service.clear_selection(session),
                       lambda: service.clear_preview(session, old.revision), lambda: service.begin_preview_save(session, old.revision)):
            with self.assertRaises(RebuildPreviewGenerationInProgressError):
                action()
        self.assertIsNone(service.clear_preview_if_current(session, old.revision))
        service.cancel_generation(session, claim)
        self.assertIs(service.get_preview(session, old.revision).preview, original)
        retry = service.begin_generation(session)
        service.cancel_generation(session, claim)
        with self.assertRaises(RebuildPreviewNotCurrentError):
            service.finish_generation(session, claim, original)
        previous, current = service.finish_generation(session, retry, original)
        self.assertEqual(previous, old)
        self.assertGreater(current.revision, old.revision)


class RebuildRevisionTests(unittest.TestCase):
    def test_rebuild_auto_split_example_override_preserves_schedule_owner_and_siblings(
        self,
    ) -> None:
        repository = build_edit_session_services(id_factory=lambda: "rebuild-override")
        session_id = repository.core.create(
            fixture_state(1),
            user_id=42,
            guild_id=None,
        )
        schedule = CardScheduleSummary(1, (10,), True, total_reps=3)
        repository.rebuild.set_selection(
            session_id,
            RebuildSelectionState("term", schedule, fixture_selection()),
        )
        initial_selection = fixture_review_selection()
        auto_split_revisions = repository.rebuild.get_selection_with_revisions(session_id)[1:]
        initial = repository.rebuild.apply_auto_split_if_current(
            session_id,
            *auto_split_revisions,
            initial_selection,
            fixture_review_provenance(),
            fixture_review_dispositions(),
        )
        preserve_source = repository.core.get(session_id)
        preserved = repository.rebuild.set_auto_split_preserve_option(
            session_id,
            expected_selection_revision=(
                preserve_source.rebuild_selection_revision
            ),
            expected_review_revision=initial.revision,
            option_id="two",
        )
        source = repository.core.get(session_id)
        alternative = fixture_selective_candidate("one:alternative", "better sentence")

        published = repository.rebuild.publish_auto_split_example_candidates(
            session_id,
            expected_selection_revision=source.rebuild_selection_revision,
            expected_review_revision=source.auto_split_review_revision,
            option_id="one",
            candidates=(alternative,),
        )
        self.assertEqual(published.preserve_option_id, preserved.preserve_option_id)
        current = repository.core.get(session_id)
        selected = repository.rebuild.select_auto_split_example(
            session_id,
            expected_selection_revision=current.rebuild_selection_revision,
            expected_review_revision=current.auto_split_review_revision,
            option_id="one",
            example_id=alternative.option_id,
        )
        self.assertEqual(selected.manually_overridden_option_ids, ("one",))
        self.assertEqual(selected.preserve_option_id, "two")
        current = repository.core.get(session_id)
        assert current.rebuild is not None
        self.assertIs(current.rebuild.schedule_summary, schedule)
        self.assertEqual(current.rebuild.word, "term")
        self.assertEqual(
            current.rebuild.selection.selected_examples["two"].option_id,
            "two:reviewed",
        )

        custom = repository.rebuild.set_custom_auto_split_example(
            session_id,
            expected_selection_revision=current.rebuild_selection_revision,
            expected_review_revision=current.auto_split_review_revision,
            option_id="one",
            sentence="custom rebuild sentence",
        )
        self.assertEqual(custom.manually_overridden_option_ids, ("one",))
        self.assertEqual(custom.preserve_option_id, "two")

    def test_rebuild_auto_split_claim_prevents_double_confirmation(self) -> None:
        repository = build_edit_session_services(id_factory=lambda: "rebuild")
        session_id = repository.core.create(
            fixture_state(1),
            user_id=42,
            guild_id=None,
        )
        repository.rebuild.set_selection(
            session_id,
            RebuildSelectionState(
                "term",
                CardScheduleSummary(1, (), False),
                fixture_selection(),
            ),
        )
        auto_split_revisions = repository.rebuild.get_selection_with_revisions(session_id)[1:]
        review = repository.rebuild.apply_auto_split_if_current(
            session_id,
            *auto_split_revisions,
            fixture_review_selection(),
            fixture_review_provenance(),
            fixture_review_dispositions(),
        )
        source = repository.core.get(session_id)

        claimed = repository.rebuild.begin_auto_split_confirmation(
            session_id,
            review.revision,
        )
        self.assertIsNotNone(claimed)
        with self.assertRaises(AutoSplitReviewSaveInProgressError):
            repository.rebuild.begin_auto_split_confirmation(
                session_id,
                review.revision,
            )
        with self.assertRaises(AutoSplitReviewSaveInProgressError):
            repository.rebuild.update_selection(
                session_id,
                lambda selection: selection,
            )
        with self.assertRaises(RebuildSelectionNotCurrentError):
            repository.rebuild.update_selection_if_current(
                session_id,
                source.rebuild_selection_revision,
                source.auto_split_review_revision,
                lambda selection: selection,
            )

        repository.rebuild.cancel_auto_split_confirmation(
            session_id,
            review.revision,
        )
        claimed = repository.rebuild.begin_auto_split_confirmation(
            session_id,
            review.revision,
        )
        assert claimed is not None
        repository.rebuild.finish_auto_split_confirmation(
            session_id,
            claimed.revision,
        )
        self.assertIsNone(repository.core.get(session_id).auto_split_review)
