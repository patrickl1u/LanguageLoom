"""Background card-state ownership without locking or replacing user drafts."""

from dataclasses import replace
import unittest

from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveCardStateSnapshot,
    SelectiveCardStatus,
    SelectiveSenseSelection,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionNotFound,
    SelectiveAddSelectionNotCurrentError,
)
from tests.helpers.edit_sessions import build_edit_session_services
from tests.helpers.selective_add_views import FIRST_READING, OPTION_ID, selective_preview


from anki_builder_app.content.auto_split.models import (AutoSplitReasonCode)
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (AutoSplitSenseDisposition, AutoSplitSenseDispositionEntry)
from anki_builder_app.interfaces.discord.edit_sessions.models import (AutoSplitReviewSaveInProgressError)
from tests.helpers.edit_session_fixtures import (
    fixture_selection,
    fixture_review_selection,
    fixture_review_provenance,
    fixture_review_dispositions,
    fixture_selective_candidate,
)


class SelectiveAddStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 0.0
        self.services = build_edit_session_services(retention_seconds=10, clock=lambda: self.now)
        self.sessions = self.services.selective_add
        self.preview = replace(
            selective_preview(), anki_account_binding="account-one",
            card_state_snapshot=SelectiveCardStateSnapshot(status=SelectiveCardStatus.PENDING),
        )
        self.selection = SelectiveSenseSelection(
            self.preview, selected_option_ids=(OPTION_ID,),
            bundle_pronunciations=((0, FIRST_READING),),
            definition_overrides=((OPTION_ID, DefinitionOverride("A reviewed definition")),),
        )
        self.session_id = self.sessions.create(self.selection, user_id=1, guild_id=None)

    def claim(self):
        return self.sessions.begin_card_state_read(self.session_id, expected_selection_revision=0)

    def publish(self, revision, preview=None):
        return self.sessions.publish_card_state_read(
            self.session_id, expected_selection_revision=0, card_state_revision=revision,
            preview=preview or replace(self.preview, card_state_snapshot=SelectiveCardStateSnapshot()),
        )

    def test_status_publication_preserves_choices_and_selection_revision(self) -> None:
        _, revision = self.claim()
        self.assertFalse(self.sessions.get(self.session_id).refreshing)
        self.assertTrue(self.publish(revision))
        current = self.sessions.get(self.session_id)
        self.assertEqual(current.selection_revision, 0)
        self.assertFalse(current.card_state_loading)
        self.assertEqual(current.selection.selected_option_ids, (OPTION_ID,))
        self.assertEqual(current.selection.bundle_pronunciations, self.selection.bundle_pronunciations)
        self.assertEqual(current.selection.definition_overrides, self.selection.definition_overrides)
        self.assertIs(current.selection.preview.card_state_snapshot.status, SelectiveCardStatus.READY)

    def test_selection_changes_reject_old_reads_without_locking_edits(self) -> None:
        _, revision = self.claim()
        self.sessions.update(self.session_id, lambda selection: replace(selection, selected_option_ids=(), definition_overrides=()))
        self.assertFalse(self.publish(revision))
        self.assertFalse(self.sessions.get(self.session_id).card_state_loading)
        self.assertEqual(self.sessions.get(self.session_id).selection.selected_option_ids, ())

    def test_account_word_profile_and_template_mismatches_reject_publication(self) -> None:
        _, revision = self.claim()
        for field in ("anki_account_binding", "profile_id", "term", "language_pack_id", "card_template_id"):
            with self.subTest(field=field):
                self.assertFalse(self.publish(revision, replace(self.preview, **{field: "changed"})))
        self.assertTrue(self.sessions.get(self.session_id).card_state_loading)
        self.sessions.cancel_card_state_read(self.session_id, card_state_revision=revision)
        self.assertFalse(self.sessions.get(self.session_id).card_state_loading)

    def test_save_claim_rejects_late_publication(self) -> None:
        _, revision = self.claim()
        self.sessions.begin_manual_save(self.session_id, expected_selection_revision=0, expected_review_revision=0)
        self.assertFalse(self.publish(revision))

    def test_refresh_releases_old_read_claim_so_replacement_can_read_status(self) -> None:
        _, old_revision = self.claim()
        _, refresh_revision = self.sessions.begin_selection_refresh(
            self.session_id, expected_selection_revision=0, expected_review_revision=0,
        )
        self.sessions.finish_selection_refresh(self.session_id, claimed_revision=refresh_revision, transition=lambda selection: selection)
        current = self.sessions.get(self.session_id)
        _, new_revision = self.sessions.begin_card_state_read(self.session_id, expected_selection_revision=current.selection_revision)
        self.sessions.cancel_card_state_read(self.session_id, card_state_revision=old_revision)
        self.assertTrue(self.sessions.get(self.session_id).card_state_loading)
        self.assertGreater(new_revision, old_revision)

    def test_duplicate_claim_and_stale_cancel_do_not_release_new_owner(self) -> None:
        _, revision = self.claim()
        with self.assertRaises(SelectiveAddSelectionNotCurrentError):
            self.claim()
        self.sessions.cancel_card_state_read(self.session_id, card_state_revision=revision)
        _, next_revision = self.claim()
        self.sessions.cancel_card_state_read(self.session_id, card_state_revision=revision)
        self.assertTrue(self.sessions.get(self.session_id).card_state_loading)
        self.assertTrue(self.publish(next_revision))

    def test_expired_session_cannot_accept_result(self) -> None:
        _, revision = self.claim()
        self.now = 11
        with self.assertRaises(EditSessionNotFound):
            self.publish(revision)


class SelectiveAddRevisionTests(unittest.TestCase):
    def test_selective_auto_split_provenance_is_atomic_and_manual_updates_clear_it(
        self,
    ) -> None:
        repository = build_edit_session_services(id_factory=lambda: "selective")
        session_id = repository.selective_add.create(
            fixture_selection(),
            user_id=42,
            guild_id=None,
        )
        recommended = fixture_review_selection()

        auto_split_source = repository.selective_add.get(session_id)
        review = repository.selective_add.apply_auto_split_if_current(
            session_id,
            auto_split_source.selection_revision,
            auto_split_source.auto_split_review_revision,
            recommended,
            fixture_review_provenance(),
            fixture_review_dispositions(),
        )
        repository.selective_add.navigate(
            session_id,
            lambda selection: selection.with_index(1),
        )
        self.assertEqual(
            repository.selective_add.get(session_id).auto_split_review,
            review,
        )

        repository.selective_add.update(
            session_id,
            lambda selection: selection.choose_example("two:reviewed"),
        )

        self.assertIsNone(repository.selective_add.get(session_id).auto_split_review)

    def test_selective_auto_split_example_override_is_revision_bound_and_reversible(
        self,
    ) -> None:
        repository = build_edit_session_services(id_factory=lambda: "selective-override")
        session_id = repository.selective_add.create(
            fixture_selection(),
            user_id=42,
            guild_id=None,
        )
        initial_selection = fixture_review_selection()
        initial_examples = initial_selection.selected_examples
        auto_split_source = repository.selective_add.get(session_id)
        initial = repository.selective_add.apply_auto_split_if_current(
            session_id,
            auto_split_source.selection_revision,
            auto_split_source.auto_split_review_revision,
            initial_selection,
            fixture_review_provenance(),
            fixture_review_dispositions(),
        )
        self.assertEqual(
            initial.recommended_example_ids,
            (("one", "one:reviewed"), ("two", "two:reviewed")),
        )
        self.assertEqual(initial.manually_overridden_option_ids, ())
        source = repository.selective_add.get(session_id)
        duplicate = fixture_selective_candidate("one:duplicate", " SENTENCE\u30001 ")
        alternative = fixture_selective_candidate("one:alternative", "better sentence")

        published = repository.selective_add.publish_auto_split_example_candidates(
            session_id,
            expected_selection_revision=source.selection_revision,
            expected_review_revision=source.auto_split_review_revision,
            option_id="one",
            candidates=(duplicate, alternative),
        )
        current = repository.selective_add.get(session_id)
        self.assertEqual(current.selection_revision, source.selection_revision + 1)
        self.assertEqual(
            current.auto_split_review_revision,
            source.auto_split_review_revision + 1,
        )
        self.assertEqual(
            current.selection.examples_by_option["one"],
            (initial_examples["one"], alternative),
        )
        self.assertIs(
            current.selection.selected_examples["two"],
            initial_examples["two"],
        )
        self.assertIs(published.provenance, initial.provenance)
        self.assertEqual(published.dispositions, initial.dispositions)
        self.assertEqual(
            published.recommended_example_ids,
            initial.recommended_example_ids,
        )

        selected = repository.selective_add.select_auto_split_example(
            session_id,
            expected_selection_revision=current.selection_revision,
            expected_review_revision=current.auto_split_review_revision,
            option_id="one",
            example_id=alternative.option_id,
        )
        self.assertEqual(selected.manually_overridden_option_ids, ("one",))
        current = repository.selective_add.get(session_id)
        self.assertIs(current.selection.selected_examples["one"], alternative)
        with self.assertRaises(SelectiveAddSelectionNotCurrentError):
            repository.selective_add.select_auto_split_example(
                session_id,
                expected_selection_revision=source.selection_revision,
                expected_review_revision=source.auto_split_review_revision,
                option_id="one",
                example_id=alternative.option_id,
            )

        repository.selective_add.publish_auto_split_example_candidates(
            session_id,
            expected_selection_revision=current.selection_revision,
            expected_review_revision=current.auto_split_review_revision,
            option_id="one",
            candidates=(
                fixture_selective_candidate("one:fresh", "fresh sentence"),
            ),
        )
        current = repository.selective_add.get(session_id)
        self.assertIn(
            "one:reviewed",
            tuple(
                candidate.option_id
                for candidate in current.selection.examples_by_option["one"]
            ),
        )
        restored = repository.selective_add.select_auto_split_example(
            session_id,
            expected_selection_revision=current.selection_revision,
            expected_review_revision=current.auto_split_review_revision,
            option_id="one",
            example_id="one:reviewed",
        )
        self.assertEqual(restored.manually_overridden_option_ids, ())
        current = repository.selective_add.get(session_id)
        custom = repository.selective_add.set_custom_auto_split_example(
            session_id,
            expected_selection_revision=current.selection_revision,
            expected_review_revision=current.auto_split_review_revision,
            option_id="one",
            sentence="  operator sentence  ",
            source="  operator  ",
        )
        self.assertEqual(custom.manually_overridden_option_ids, ("one",))
        current = repository.selective_add.get(session_id)
        self.assertEqual(
            current.selection.selected_examples["one"].text,
            "operator sentence",
        )
        self.assertEqual(
            current.selection.selected_examples["one"].source_label,
            "operator",
        )
        revision_snapshot = (
            current.selection_revision,
            current.auto_split_review_revision,
        )
        with self.assertRaisesRegex(ValueError, "reuse a sibling sentence"):
            repository.selective_add.set_custom_auto_split_example(
                session_id,
                expected_selection_revision=current.selection_revision,
                expected_review_revision=current.auto_split_review_revision,
                option_id="one",
                sentence="SENTENCE 2",
            )
        unchanged = repository.selective_add.get(session_id)
        self.assertEqual(
            (
                unchanged.selection_revision,
                unchanged.auto_split_review_revision,
            ),
            revision_snapshot,
        )

        repository.selective_add.begin_auto_split_confirmation(
            session_id,
            custom.revision,
        )
        saving = repository.selective_add.get(session_id)
        with self.assertRaises(AutoSplitReviewSaveInProgressError):
            repository.selective_add.publish_auto_split_example_candidates(
                session_id,
                expected_selection_revision=saving.selection_revision,
                expected_review_revision=saving.auto_split_review_revision,
                option_id="one",
                candidates=(alternative,),
            )

    def test_auto_split_session_rejects_selection_disposition_mismatch(self) -> None:
        repository = build_edit_session_services(id_factory=lambda: "selective")
        session_id = repository.selective_add.create(
            fixture_selection(),
            user_id=42,
            guild_id=None,
        )
        mismatched = (
            AutoSplitSenseDispositionEntry(
                "one",
                AutoSplitSenseDisposition.ACTIVE,
            ),
            AutoSplitSenseDispositionEntry(
                "two",
                AutoSplitSenseDisposition.SUSPEND,
                AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
            ),
        )

        with self.assertRaisesRegex(ValueError, "match the reviewed selection"):
            auto_split_source = repository.selective_add.get(session_id)
            repository.selective_add.apply_auto_split_if_current(
                session_id,
                auto_split_source.selection_revision,
                auto_split_source.auto_split_review_revision,
                fixture_review_selection(),
                fixture_review_provenance(),
                mismatched,
            )

        self.assertIsNone(repository.selective_add.get(session_id).auto_split_review)

    def test_auto_split_session_rejects_duplicate_active_sibling_sentences(
        self,
    ) -> None:
        repository = build_edit_session_services(id_factory=lambda: "selective-duplicates")
        session_id = repository.selective_add.create(
            fixture_selection(),
            user_id=42,
            guild_id=None,
        )
        selection = fixture_review_selection()
        first = selection.selected_examples["one"]
        duplicate = fixture_selective_candidate("two:duplicate", " SENTENCE\u30001 ")
        selection = replace(
            selection,
            example_groups=(("one", (first,)), ("two", (duplicate,))),
            chosen_examples=(("one", first), ("two", duplicate)),
        )

        with self.assertRaisesRegex(ValueError, "reuse a sibling sentence"):
            auto_split_source = repository.selective_add.get(session_id)
            repository.selective_add.apply_auto_split_if_current(
                session_id,
                auto_split_source.selection_revision,
                auto_split_source.auto_split_review_revision,
                selection,
                fixture_review_provenance(),
                fixture_review_dispositions(),
            )

        current = repository.selective_add.get(session_id)
        self.assertIsNone(current.auto_split_review)
        self.assertEqual(current.selection_revision, 0)
        self.assertEqual(current.auto_split_review_revision, 0)
