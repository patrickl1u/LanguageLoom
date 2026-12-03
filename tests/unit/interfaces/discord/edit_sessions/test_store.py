"""Tests for application-scoped Discord edit session storage."""

from __future__ import annotations

import unittest
from dataclasses import dataclass
from pathlib import Path

import anki_builder_app.interfaces.discord as discord_interface
from anki_builder_app.content.corpora.indexed_examples import (
    EXAMPLE_SOURCE_GENERAL,
)
from anki_builder_app.deck_content.workflows.edit_examples import (
    EXAMPLE_SOURCE_ALL,
    EditExampleCandidate,
    EditExamplePicker,
    EditExampleSourceResult,
)
from anki_builder_app.deck_content.workflows.editing.models import (
    WordAudioPreview,
)
from anki_builder_app.deck_content.workflows.rebuild import RebuildPreview
from anki_builder_app.deck_content.workflows.selective_add_models import (
    CardScheduleSummary,
    RebuildSelectionState,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.examples import (
    ExamplePickerSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    AutoSplitReviewSaveInProgressError,
    EditSessionId,
    EditSessionKindError,
    EditSessionNotFound,
    ExamplePickerNotCurrentError,
    RebuildPreviewNotCurrentError,
    RebuildPreviewSaveInProgressError,
    RebuildRefreshInProgressError,
    RebuildSaveInProgressError,
    RebuildSelectionNotCurrentError,
    SelectiveAddRefreshInProgressError,
    SelectiveAddSaveInProgressError,
    SelectiveAddSelectionNotCurrentError,
    WordPreviewNotCurrentError,
    WordPreviewSaveInProgressError,
)
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import (
    SelectiveAddSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.sentence_audio import (
    SentenceAudioSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.store import EditSessionStore
from anki_builder_app.interfaces.discord.edit_sessions.word_audio import (
    WordAudioSessionService,
)


from tests.helpers.edit_session_fixtures import (
    fixture_state,
    fixture_selection,
    fixture_review_selection,
    fixture_review_provenance,
    fixture_review_dispositions,
    fixture_sentence_preview,
)


class DiscordSessionStoreTests(unittest.TestCase):
    """Verify edit sessions have opaque identity, ownership, and bounded lifetime."""

    def test_create_stores_owner_scope_and_note_state(self) -> None:
        state = fixture_state(1)
        repository = _session_services(id_factory=lambda: "opaque-session")

        session_id = repository.core.create(state, user_id=123, guild_id=456)
        session = repository.core.get(session_id)

        self.assertEqual(session_id, EditSessionId("opaque-session"))
        self.assertEqual(session.user_id, 123)
        self.assertEqual(session.guild_id, 456)
        self.assertIs(session.state, state)

    def test_create_many_preserves_input_order_and_unique_ids(self) -> None:
        identifiers = iter(("first", "second"))
        repository = _session_services(id_factory=lambda: next(identifiers))

        session_ids = repository.core.create_many(
            (fixture_state(1), fixture_state(2)),
            user_id=123,
            guild_id=None,
        )

        self.assertEqual(session_ids, (EditSessionId("first"), EditSessionId("second")))
        self.assertEqual(
            [
                repository.core.get(session_id).state.note_id
                for session_id in session_ids
            ],
            [1, 2],
        )

    def test_get_touches_session_and_retention_expires_inactive_entries(self) -> None:
        clock = _Clock()
        repository = _session_services(
            retention_seconds=10,
            clock=clock,
            id_factory=lambda: "session",
        )
        session_id = repository.core.create(fixture_state(1), user_id=1, guild_id=None)
        clock.value = 9
        repository.core.get(session_id)
        clock.value = 18

        self.assertEqual(repository.core.get(session_id).state.note_id, 1)
        clock.value = 28
        with self.assertRaises(EditSessionNotFound):
            repository.core.get(session_id)

    def test_capacity_evicts_least_recently_accessed_session(self) -> None:
        clock = _Clock()
        identifiers = iter(("first", "second", "third"))
        repository = _session_services(
            max_sessions=2,
            clock=clock,
            id_factory=lambda: next(identifiers),
        )
        first = repository.core.create(fixture_state(1), user_id=1, guild_id=None)
        clock.value = 1
        second = repository.core.create(fixture_state(2), user_id=1, guild_id=None)
        clock.value = 2
        repository.core.get(first)
        clock.value = 3
        third = repository.core.create(fixture_state(3), user_id=1, guild_id=None)

        with self.assertRaises(EditSessionNotFound):
            repository.core.get(second)
        self.assertEqual(repository.core.get(first).state.note_id, 1)
        self.assertEqual(repository.core.get(third).state.note_id, 3)

    def test_discard_is_idempotent(self) -> None:
        repository = _session_services(id_factory=lambda: "session")
        session_id = repository.core.create(fixture_state(1), user_id=1, guild_id=None)

        repository.core.discard(session_id)
        repository.core.discard(session_id)

        self.assertEqual(len(repository.core), 0)
        with self.assertRaises(EditSessionNotFound):
            repository.core.get(session_id)

    def test_configuration_rejects_non_positive_bounds(self) -> None:
        with self.assertRaisesRegex(ValueError, "retention_seconds"):
            _session_services(retention_seconds=0)
        with self.assertRaisesRegex(ValueError, "max_sessions"):
            _session_services(max_sessions=0)

    def test_id_factory_rejects_empty_ids_and_retries_collisions(self) -> None:
        empty = _session_services(id_factory=lambda: " ")
        with self.assertRaisesRegex(ValueError, "empty edit session id"):
            empty.core.create(fixture_state(1), user_id=1, guild_id=None)

        identifiers = iter(("same", "same", "different"))
        repository = _session_services(id_factory=lambda: next(identifiers))
        first = repository.core.create(fixture_state(1), user_id=1, guild_id=None)
        second = repository.core.create(fixture_state(2), user_id=1, guild_id=None)
        self.assertEqual((first, second), ("same", "different"))

    def test_removed_global_storage_contract_is_not_reexported(self) -> None:
        self.assertFalse(hasattr(discord_interface, "edit_session_key"))
        self.assertFalse(hasattr(discord_interface, "EditSessionKey"))
        self.assertFalse(hasattr(discord_interface, "EditSessionRepository"))

    def test_selective_add_session_has_typed_atomic_updates(self) -> None:
        repository = _session_services(id_factory=lambda: "selective")
        selection = fixture_selection()
        session_id = repository.selective.create(
            selection,
            user_id=123,
            guild_id=456,
        )

        updated = repository.selective.update(
            session_id,
            lambda current: current.with_page(1, page_size=1),
        )
        session = repository.selective.get(session_id)

        self.assertEqual(updated.page, 0)
        self.assertIs(session.selection, updated)
        self.assertEqual(session.user_id, 123)
        self.assertEqual(session.guild_id, 456)
        with self.assertRaisesRegex(EditSessionKindError, "not an edit session"):
            repository.core.get(session_id)

    def test_selective_add_conditional_update_rejects_superseded_state(self) -> None:
        repository = _session_services(id_factory=lambda: "selective-cas")
        original = fixture_selection()
        session_id = repository.selective.create(
            original,
            user_id=123,
            guild_id=456,
        )
        newer = repository.selective.update(
            session_id,
            lambda current: current.with_page(1, page_size=1),
        )

        with self.assertRaisesRegex(
            SelectiveAddSelectionNotCurrentError,
            "selection is stale",
        ):
            repository.selective.update_if_current(
                session_id,
                0,
                0,
                lambda current: current.with_page(0, page_size=1),
            )

        session = repository.selective.get(session_id)
        self.assertIs(session.selection, newer)
        self.assertEqual(session.selection_revision, 1)

    def test_selective_add_manual_save_claim_blocks_mutation_and_cancel(self) -> None:
        repository = _session_services(id_factory=lambda: "selective-save")
        selection = fixture_selection()
        session_id = repository.selective.create(
            selection,
            user_id=123,
            guild_id=456,
        )

        claimed_selection, claimed_revision = (
            repository.selective.begin_manual_save(
                session_id,
                expected_selection_revision=0,
                expected_review_revision=0,
            )
        )

        self.assertIs(claimed_selection, selection)
        self.assertTrue(repository.selective.get(session_id).saving)
        with self.assertRaises(SelectiveAddSaveInProgressError):
            repository.selective.begin_manual_save(
                session_id,
                expected_selection_revision=claimed_revision,
                expected_review_revision=0,
            )
        with self.assertRaises(SelectiveAddSaveInProgressError):
            repository.selective.update(session_id, lambda current: current)
        with self.assertRaises(SelectiveAddSaveInProgressError):
            repository.selective.discard(session_id)

        released_revision = repository.selective.cancel_manual_save(
            session_id,
            claimed_revision=claimed_revision,
        )
        self.assertEqual(released_revision, claimed_revision + 1)
        self.assertFalse(repository.selective.get(session_id).saving)

        _, retry_revision = repository.selective.begin_manual_save(
            session_id,
            expected_selection_revision=released_revision,
            expected_review_revision=0,
        )
        repository.selective.finish_manual_save(
            session_id,
            claimed_revision=retry_revision,
        )
        with self.assertRaises(EditSessionNotFound):
            repository.selective.get(session_id)

    def test_selective_refresh_claim_blocks_cancel_but_can_be_superseded(self) -> None:
        repository = _session_services(id_factory=lambda: "selective-refresh")
        original = fixture_selection()
        session_id = repository.selective.create(
            original,
            user_id=123,
            guild_id=456,
        )
        _, claimed_revision = repository.selective.begin_selection_refresh(
            session_id,
            expected_selection_revision=0,
            expected_review_revision=0,
        )

        with self.assertRaises(SelectiveAddRefreshInProgressError):
            repository.selective.discard(session_id)
        newer = repository.selective.update(
            session_id,
            lambda current: current.with_page(1, page_size=1),
        )
        with self.assertRaises(SelectiveAddSelectionNotCurrentError):
            repository.selective.finish_selection_refresh(
                session_id,
                claimed_revision=claimed_revision,
                transition=lambda current: current,
            )
        self.assertIs(repository.selective.get(session_id).selection, newer)
        self.assertFalse(repository.selective.get(session_id).refreshing)

    def test_rebuild_refresh_claim_blocks_clear_but_can_be_superseded(self) -> None:
        repository = _session_services(id_factory=lambda: "rebuild-refresh")
        session_id = repository.core.create(
            fixture_state(1),
            user_id=123,
            guild_id=456,
        )
        repository.rebuild.set_selection(
            session_id,
            RebuildSelectionState(
                "term",
                CardScheduleSummary(1, (), False),
                fixture_selection(),
            ),
        )
        source = repository.core.get(session_id)
        _, claimed_revision = repository.rebuild.begin_selection_refresh(
            session_id,
            expected_selection_revision=source.rebuild_selection_revision,
            expected_review_revision=source.auto_split_review_revision,
        )

        with self.assertRaises(RebuildRefreshInProgressError):
            repository.rebuild.clear_selection(session_id)
        newer = repository.rebuild.update_selection(
            session_id,
            lambda current: current.with_page(1, page_size=1),
        )
        with self.assertRaises(RebuildSelectionNotCurrentError):
            repository.rebuild.finish_selection_refresh(
                session_id,
                claimed_revision=claimed_revision,
                transition=lambda current: current,
            )
        self.assertIs(repository.rebuild.get_selection(session_id).selection, newer)
        self.assertFalse(repository.core.get(session_id).rebuild_refreshing)

    def test_rebuild_manual_save_claim_blocks_mutation_and_cancel(self) -> None:
        repository = _session_services(id_factory=lambda: "rebuild-save")
        session_id = repository.core.create(
            fixture_state(1),
            user_id=123,
            guild_id=456,
        )
        rebuild = RebuildSelectionState(
            "term",
            CardScheduleSummary(1, (), False),
            fixture_selection(),
        )
        repository.rebuild.set_selection(session_id, rebuild)
        source = repository.core.get(session_id)

        claimed_rebuild, claimed_revision = repository.rebuild.begin_manual_save(
            session_id,
            expected_selection_revision=source.rebuild_selection_revision,
            expected_review_revision=source.auto_split_review_revision,
        )

        self.assertIs(claimed_rebuild, rebuild)
        self.assertTrue(repository.core.get(session_id).rebuild_saving)
        with self.assertRaises(RebuildSaveInProgressError):
            repository.rebuild.begin_manual_save(
                session_id,
                expected_selection_revision=claimed_revision,
                expected_review_revision=source.auto_split_review_revision,
            )
        with self.assertRaises(RebuildSaveInProgressError):
            repository.rebuild.update_selection(session_id, lambda current: current)
        with self.assertRaises(RebuildSaveInProgressError):
            repository.rebuild.clear_selection(session_id)

        released_revision = repository.rebuild.cancel_manual_save(
            session_id,
            claimed_revision=claimed_revision,
        )
        self.assertEqual(released_revision, claimed_revision + 1)
        self.assertFalse(repository.core.get(session_id).rebuild_saving)

        _, retry_revision = repository.rebuild.begin_manual_save(
            session_id,
            expected_selection_revision=released_revision,
            expected_review_revision=source.auto_split_review_revision,
        )
        repository.rebuild.finish_manual_save(
            session_id,
            claimed_revision=retry_revision,
        )
        current = repository.core.get(session_id)
        self.assertIsNone(current.rebuild)
        self.assertFalse(current.rebuild_saving)

    def test_edit_session_owns_and_updates_rebuild_selection(self) -> None:
        repository = _session_services(id_factory=lambda: "rebuild")
        session_id = repository.core.create(fixture_state(1), user_id=123, guild_id=None)
        rebuild = RebuildSelectionState(
            word="term",
            schedule_summary=CardScheduleSummary(
                note_id=1,
                card_ids=(10,),
                studied=True,
            ),
            selection=fixture_selection(),
        )

        repository.rebuild.set_selection(session_id, rebuild)
        updated = repository.rebuild.update_selection(
            session_id,
            lambda current: current.with_page(1, page_size=1),
        )

        self.assertIs(repository.rebuild.get_selection(session_id).selection, updated)
        repository.rebuild.clear_selection(session_id)
        with self.assertRaisesRegex(EditSessionKindError, "no rebuild selection"):
            repository.rebuild.get_selection(session_id)

    def test_session_kind_checks_reject_cross_workflow_updates(self) -> None:
        identifiers = iter(("edit", "selective"))
        repository = _session_services(id_factory=lambda: next(identifiers))
        edit_id = repository.core.create(fixture_state(1), user_id=1, guild_id=None)
        selective_id = repository.selective.create(
            fixture_selection(),
            user_id=1,
            guild_id=None,
        )

        with self.assertRaisesRegex(EditSessionKindError, "not a selective-add"):
            repository.selective.get(edit_id)
        with self.assertRaisesRegex(EditSessionKindError, "not a selective-add"):
            repository.selective.update(edit_id, lambda current: current)
        with self.assertRaisesRegex(EditSessionKindError, "not an edit session"):
            repository.rebuild.set_selection(
                selective_id,
                RebuildSelectionState(
                    "term",
                    CardScheduleSummary(note_id=1, card_ids=(), studied=False),
                    fixture_selection(),
                ),
            )
        with self.assertRaisesRegex(EditSessionKindError, "not an edit session"):
            repository.rebuild.update_selection(
                selective_id,
                lambda current: current,
            )
        with self.assertRaisesRegex(EditSessionKindError, "no rebuild selection"):
            repository.rebuild.update_selection(edit_id, lambda current: current)
        with self.assertRaisesRegex(EditSessionKindError, "not an edit session"):
            repository.rebuild.clear_selection(selective_id)
        with self.assertRaisesRegex(EditSessionKindError, "not an edit session"):
            repository.sentence_audio.set(
                selective_id,
                fixture_sentence_preview("selective.mp3"),
            )
        with self.assertRaisesRegex(EditSessionKindError, "not an edit session"):
            repository.word_audio.set(
                selective_id,
                _word_preview("selective.mp3"),
            )
        with self.assertRaisesRegex(EditSessionKindError, "not an edit session"):
            repository.word_audio.get(selective_id, 1)
        with self.assertRaisesRegex(EditSessionKindError, "not an edit session"):
            repository.word_audio.clear(selective_id, 1)
        with self.assertRaisesRegex(EditSessionKindError, "not an edit session"):
            repository.word_audio.clear_if_current(selective_id, 1)
        with self.assertRaisesRegex(EditSessionKindError, "not an edit session"):
            repository.word_audio.begin_save(selective_id, 1)
        with self.assertRaisesRegex(EditSessionKindError, "not an edit session"):
            repository.word_audio.finish_save(selective_id, 1)
        with self.assertRaisesRegex(EditSessionKindError, "not an edit session"):
            repository.word_audio.cancel_save(selective_id, 1)
        with self.assertRaisesRegex(EditSessionKindError, "not an edit session"):
            repository.examples.set(selective_id, _example_picker("selective"))
        with self.assertRaisesRegex(EditSessionKindError, "not an edit session"):
            repository.rebuild.set_preview(
                selective_id,
                _rebuild_preview("selective"),
            )

    def test_rebuild_preview_revisions_claim_saves_and_reject_stale_views(self) -> None:
        repository = _session_services(id_factory=lambda: "edit")
        session_id = repository.core.create(fixture_state(1), user_id=1, guild_id=None)
        first_preview = _rebuild_preview("first")
        second_preview = _rebuild_preview("second")

        previous, first = repository.rebuild.set_preview(session_id, first_preview)
        self.assertIsNone(previous)
        self.assertEqual(first.revision, 1)
        self.assertIs(
            repository.rebuild.get_preview(session_id, first.revision).preview,
            first_preview,
        )

        self.assertIs(
            repository.rebuild.begin_preview_save(session_id, first.revision),
            first_preview,
        )
        with self.assertRaisesRegex(RebuildPreviewSaveInProgressError, "being saved"):
            repository.rebuild.get_preview(session_id, first.revision)
        with self.assertRaisesRegex(RebuildPreviewSaveInProgressError, "being saved"):
            repository.rebuild.set_preview(session_id, second_preview)
        self.assertIsNone(
            repository.rebuild.clear_preview_if_current(
                session_id,
                first.revision,
            )
        )
        repository.rebuild.cancel_preview_save(session_id, first.revision)

        replaced, second = repository.rebuild.set_preview(session_id, second_preview)
        self.assertEqual(replaced, first)
        self.assertEqual(second.revision, 2)
        with self.assertRaisesRegex(RebuildPreviewNotCurrentError, "stale"):
            repository.rebuild.get_preview(session_id, first.revision)
        self.assertIsNone(
            repository.rebuild.clear_preview_if_current(
                session_id,
                first.revision,
            )
        )

        repository.rebuild.begin_preview_save(session_id, second.revision)
        repository.rebuild.finish_preview_save(session_id, second.revision)
        with self.assertRaisesRegex(
            RebuildPreviewNotCurrentError, "no rebuild preview"
        ):
            repository.rebuild.get_preview(session_id, second.revision)

        _, third = repository.rebuild.set_preview(session_id, first_preview)
        self.assertEqual(third.revision, 4)
        self.assertIs(
            repository.rebuild.clear_preview(session_id, third.revision),
            first_preview,
        )

    def test_example_picker_revisions_reject_stale_views(self) -> None:
        repository = _session_services(id_factory=lambda: "edit")
        session_id = repository.core.create(fixture_state(1), user_id=1, guild_id=None)
        first_picker = _example_picker("first")
        second_picker = _example_picker("second")

        previous, first = repository.examples.set(session_id, first_picker)
        self.assertIsNone(previous)
        self.assertEqual(first.revision, 1)
        self.assertIs(
            repository.examples.get(session_id, first.revision).picker,
            first_picker,
        )

        replaced, second = repository.examples.replace(
            session_id,
            first.revision,
            second_picker,
        )
        self.assertEqual(replaced, first)
        self.assertEqual(second.revision, 2)
        self.assertIs(second.picker, second_picker)
        with self.assertRaisesRegex(ExamplePickerNotCurrentError, "stale"):
            repository.examples.get(session_id, first.revision)
        with self.assertRaisesRegex(ExamplePickerNotCurrentError, "stale"):
            repository.examples.replace(
                session_id,
                first.revision,
                first_picker,
            )
        self.assertIsNone(
            repository.examples.clear_if_current(
                session_id,
                first.revision,
            )
        )
        self.assertIs(
            repository.examples.get(session_id, second.revision).picker,
            second_picker,
        )

        self.assertIs(
            repository.examples.clear_if_current(
                session_id,
                second.revision,
            ),
            second_picker,
        )
        with self.assertRaisesRegex(
            ExamplePickerNotCurrentError, "no edit example picker"
        ):
            repository.examples.get(session_id, second.revision)

        _, third = repository.examples.set(session_id, first_picker)
        self.assertEqual(third.revision, 4)

    def test_word_preview_revisions_and_save_claims_reject_stale_views(self) -> None:
        repository = _session_services(id_factory=lambda: "edit")
        session_id = repository.core.create(fixture_state(1), user_id=1, guild_id=None)
        first = _word_preview("first.mp3")
        second = _word_preview("second.mp3")

        previous, current = repository.word_audio.set(session_id, first)
        self.assertIsNone(previous)
        self.assertEqual(current.revision, 1)
        self.assertIs(
            repository.word_audio.get(session_id, current.revision).preview,
            first,
        )

        replaced, latest = repository.word_audio.set(session_id, second)
        self.assertEqual(replaced, current)
        self.assertEqual(latest.revision, 2)
        with self.assertRaisesRegex(WordPreviewNotCurrentError, "stale"):
            repository.word_audio.get(session_id, current.revision)
        self.assertIsNone(
            repository.word_audio.clear_if_current(
                session_id,
                current.revision,
            )
        )

        self.assertIs(
            repository.word_audio.begin_save(session_id, latest.revision),
            second,
        )
        with self.assertRaisesRegex(WordPreviewSaveInProgressError, "being saved"):
            repository.word_audio.get(session_id, latest.revision)
        with self.assertRaisesRegex(WordPreviewSaveInProgressError, "being saved"):
            repository.word_audio.set(session_id, _word_preview("blocked.mp3"))
        self.assertIsNone(
            repository.word_audio.clear_if_current(
                session_id,
                latest.revision,
            )
        )
        repository.word_audio.cancel_save(session_id, latest.revision)
        cleared = repository.word_audio.clear(session_id, latest.revision)
        self.assertIs(cleared, second)
        with self.assertRaisesRegex(
            WordPreviewNotCurrentError, "no word audio preview"
        ):
            repository.word_audio.get(session_id, latest.revision)

        third = repository.word_audio.set(
            session_id,
            _word_preview("third.mp3"),
        )[1]
        with self.assertRaisesRegex(EditSessionKindError, "not being saved"):
            repository.word_audio.finish_save(session_id, third.revision)
        with self.assertRaisesRegex(EditSessionKindError, "not being saved"):
            repository.word_audio.cancel_save(session_id, third.revision)
        repository.word_audio.begin_save(session_id, third.revision)
        repository.word_audio.finish_save(session_id, third.revision)
        with self.assertRaisesRegex(
            WordPreviewNotCurrentError, "no word audio preview"
        ):
            repository.word_audio.get(session_id, third.revision)


    def test_selective_cas_rejects_review_claim_before_saving_guard(self) -> None:
        repository = _session_services(id_factory=lambda: "selective-cas-review")
        session_id = repository.selective.create(
            fixture_selection(),
            user_id=42,
            guild_id=None,
        )
        auto_split_source = repository.selective.get(session_id)
        review = repository.selective.apply_auto_split_if_current(
            session_id,
            auto_split_source.selection_revision,
            auto_split_source.auto_split_review_revision,
            fixture_review_selection(),
            fixture_review_provenance(),
            fixture_review_dispositions(),
        )
        source = repository.selective.get(session_id)
        repository.selective.begin_auto_split_confirmation(
            session_id,
            review.revision,
        )

        with self.assertRaises(SelectiveAddSelectionNotCurrentError):
            repository.selective.update_if_current(
                session_id,
                source.selection_revision,
                source.auto_split_review_revision,
                lambda selection: selection,
            )
        with self.assertRaises(AutoSplitReviewSaveInProgressError):
            repository.selective.discard(session_id)
        current = repository.selective.get(session_id).auto_split_review
        assert current is not None
        self.assertTrue(current.saving)

    def test_rebuild_cas_rejects_review_only_preserve_change(self) -> None:
        repository = _session_services(id_factory=lambda: "rebuild-cas-review")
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
        repository.rebuild.set_auto_split_preserve_option(
            session_id,
            expected_selection_revision=source.rebuild_selection_revision,
            expected_review_revision=review.revision,
            option_id="one",
        )

        with self.assertRaises(RebuildSelectionNotCurrentError):
            repository.rebuild.update_selection_if_current(
                session_id,
                source.rebuild_selection_revision,
                source.auto_split_review_revision,
                lambda selection: selection,
            )

        current = repository.core.get(session_id)
        assert current.auto_split_review is not None
        self.assertEqual(current.auto_split_review.preserve_option_id, "one")

    def test_rebuild_schedule_owner_rejects_stale_selection_revision(self) -> None:
        repository = _session_services(id_factory=lambda: "rebuild-schedule-cas")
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
        stale = repository.core.get(session_id)
        repository.rebuild.navigate_selection(
            session_id,
            lambda selection: selection.with_index(0),
        )

        with self.assertRaises(RebuildSelectionNotCurrentError):
            repository.rebuild.set_auto_split_preserve_option(
                session_id,
                expected_selection_revision=(
                    stale.rebuild_selection_revision
                ),
                expected_review_revision=review.revision,
                option_id="one",
            )

        current = repository.core.get(session_id)
        assert current.auto_split_review is not None
        self.assertEqual(current.auto_split_review.preserve_option_id, "")


class _Clock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value


@dataclass(frozen=True)
class _SessionServices:
    core: EditSessionService
    selective: SelectiveAddSessionService
    rebuild: RebuildSessionService
    examples: ExamplePickerSessionService
    word_audio: WordAudioSessionService
    sentence_audio: SentenceAudioSessionService


def _session_services(
    *,
    retention_seconds: float = 86_400,
    max_sessions: int = 4_096,
    clock=None,
    id_factory=lambda: "session",
) -> _SessionServices:
    resolved_clock = clock or _Clock()
    store = EditSessionStore(
        retention_seconds=retention_seconds,
        max_sessions=max_sessions,
        clock=resolved_clock,
        id_factory=id_factory,
    )
    return _SessionServices(
        core=EditSessionService(store),
        selective=SelectiveAddSessionService(store),
        rebuild=RebuildSessionService(store),
        examples=ExamplePickerSessionService(store),
        word_audio=WordAudioSessionService(store),
        sentence_audio=SentenceAudioSessionService(store),
    )


def _word_preview(filename: str) -> WordAudioPreview:
    return WordAudioPreview(
        pronunciation_input="pin1",
        display_pronunciation="p\u012bn",
        tts_input="tts:pin1",
        anki_field_updates=(("Pinyin", "p\u012bn"),),
        audio_field=f"[sound:{filename}]",
        audio_path=Path(filename),
        original_audio_field="",
    )


def _example_picker(text: str) -> EditExamplePicker:
    candidate = EditExampleCandidate(
        text=text,
        translation="",
        source="source",
        source_filter=EXAMPLE_SOURCE_GENERAL,
        example_source="corpus",
        example_flag="SRC",
    )
    return EditExamplePicker(
        EXAMPLE_SOURCE_ALL,
        (EditExampleSourceResult(EXAMPLE_SOURCE_ALL, (candidate,)),),
    )


def _rebuild_preview(value: str) -> RebuildPreview:
    return RebuildPreview(
        field_updates=(("Definition", value),),
        word_audio_path=None,
        sentence_audio_path=None,
        original_word_audio_field="",
        original_sentence_audio_field="",
        alt_form_patches=(),
    )


if __name__ == "__main__":
    unittest.main()
