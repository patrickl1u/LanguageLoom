"""Atomic selective-add session transitions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitReviewProvenance,
)
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitReviewCandidateOption,
    AutoSplitSenseDisposition,
    AutoSplitSenseDispositionEntry,
    validate_auto_split_dispositions,
    validate_auto_split_review_candidates,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveExampleCandidate,
    SelectiveSenseSelection,
)

from .models import (
    AutoSplitReviewNotCurrentError,
    AutoSplitReviewSaveInProgressError,
    DiscordAutoSplitReview,
    DiscordSelectiveAddSession,
    EditSessionId,
    EditSessionKindError,
    SelectiveAddRefreshInProgressError,
    SelectiveAddSaveInProgressError,
    SelectiveAddSelectionNotCurrentError,
)
from .auto_split_review_state import (
    apply_abstention_disposition,
    claim_confirmation,
    publish_example_candidates,
    require_active_example_sense,
    select_custom_example,
    select_example,
    select_review_candidate,
    validate_auto_split_selection,
)
from .store import EditSessionStore
from anki_builder_app.deck_content.workflows.unsplit_examples import UnsplitExampleSelection


class SelectiveAddSessionService:
    """Own selective-add records in the shared session store."""

    def __init__(self, store: EditSessionStore) -> None:
        self.store = store

    def create(
        self,
        selection: SelectiveSenseSelection,
        *,
        user_id: int,
        guild_id: int | None,
    ) -> EditSessionId:
        cleaned_profile_id = selection.preview.profile_id.strip()
        if not cleaned_profile_id:
            raise ValueError("selective-add session profile id is required")
        now = self.store.clock()
        with self.store.transaction():
            self.store.prune(now)
            session_id = self.store.new_session_id()
            self.store.insert(
                DiscordSelectiveAddSession(
                    session_id=session_id,
                    user_id=user_id,
                    guild_id=guild_id,
                    profile_id=cleaned_profile_id,
                    selection=selection,
                    created_at=now,
                    accessed_at=now,
                )
            )
            return session_id

    def get(self, session_id: EditSessionId) -> DiscordSelectiveAddSession:
        with self.store.transaction():
            return self._selective_session(session_id)

    def update(
        self,
        session_id: EditSessionId,
        transition: Callable[[SelectiveSenseSelection], SelectiveSenseSelection],
    ) -> SelectiveSenseSelection:
        with self.store.transaction():
            session = self._selective_session(session_id)
            if session.saving:
                raise SelectiveAddSaveInProgressError(
                    f"{session.session_id} selective-add card write is already saving"
                )
            current_review = session.auto_split_review
            if current_review is not None and current_review.saving:
                raise AutoSplitReviewSaveInProgressError(
                    f"{session.session_id} Auto-Split confirmation is already saving"
                )
            selection = transition(session.selection)
            self.store.records[session_id] = replace(
                session,
                selection=selection,
                unsplit_examples=None,
                selection_revision=session.selection_revision + 1,
                refreshing=False,
                card_state_revision=session.card_state_revision + 1,
                card_state_loading=False,
                auto_split_review=None,
                auto_split_review_revision=(
                    session.auto_split_review_revision
                    + (1 if session.auto_split_review is not None else 0)
                ),
            )
            return selection

    def update_unsplit(
        self, session_id: EditSessionId, *, expected_revision: int,
        transition: Callable[[UnsplitExampleSelection | None], UnsplitExampleSelection],
    ) -> UnsplitExampleSelection:
        """Publish a whole-card choice only for the active owner revision."""
        with self.store.transaction():
            session = self._selective_session(session_id)
            self._ensure_review_is_not_saving(session)
            if session.selection_revision != expected_revision or session.auto_split_review is not None:
                raise SelectiveAddSelectionNotCurrentError("This example chooser changed.")
            draft = transition(session.unsplit_examples)
            if not draft.matches(session.selection.preview):
                raise SelectiveAddSelectionNotCurrentError("The card identity or definition changed.")
            self.store.records[session_id] = replace(
                session, unsplit_examples=draft, selection_revision=expected_revision + 1,
                card_state_loading=False, card_state_revision=session.card_state_revision + 1,
            )
            return draft

    def begin_card_state_read(
        self, session_id: EditSessionId, *, expected_selection_revision: int,
    ) -> tuple[SelectiveSenseSelection, int]:
        """Claim background state work without locking dictionary interactions."""
        with self.store.transaction():
            session = self._selective_session(session_id)
            if (
                session.selection_revision != expected_selection_revision
                or session.saving or session.refreshing or session.card_state_loading
                or session.auto_split_review is not None
            ):
                raise SelectiveAddSelectionNotCurrentError("Card status read is stale or already active")
            revision = session.card_state_revision + 1
            self.store.records[session_id] = replace(
                session, card_state_revision=revision, card_state_loading=True,
            )
            return session.selection, revision

    def publish_card_state_read(
        self, session_id: EditSessionId, *, expected_selection_revision: int,
        card_state_revision: int, preview: SelectiveAddPreview,
    ) -> bool:
        """Merge state into the current draft only while its exact read still owns it."""
        with self.store.transaction():
            session = self._selective_session(session_id)
            original = session.selection.preview
            if (
                session.selection_revision != expected_selection_revision
                or session.card_state_revision != card_state_revision
                or not session.card_state_loading or session.saving or session.refreshing
                or session.auto_split_review is not None
                or (preview.profile_id, preview.term, preview.language_pack_id, preview.card_template_id, preview.anki_account_binding)
                != (original.profile_id, original.term, original.language_pack_id, original.card_template_id, original.anki_account_binding)
            ):
                return False
            self.store.records[session_id] = replace(
                session, selection=session.selection.with_preview(preview),
                card_state_loading=False,
            )
            return True

    def cancel_card_state_read(self, session_id: EditSessionId, *, card_state_revision: int) -> None:
        with self.store.transaction():
            session = self._selective_session(session_id)
            if session.card_state_revision == card_state_revision:
                self.store.records[session_id] = replace(session, card_state_loading=False)

    def begin_manual_save(
        self,
        session_id: EditSessionId,
        *,
        expected_selection_revision: int,
        expected_review_revision: int,
    ) -> tuple[SelectiveSenseSelection, int]:
        """Claim one revision-bound non-Auto-Split write."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            self._ensure_review_is_not_saving(session)
            if (
                session.selection_revision != expected_selection_revision
                or session.auto_split_review_revision != expected_review_revision
                or session.auto_split_review is not None
            ):
                raise SelectiveAddSelectionNotCurrentError(
                    f"{session_id} selective-add selection is stale"
                )
            claimed_revision = session.selection_revision + 1
            self.store.records[session_id] = replace(
                session,
                selection_revision=claimed_revision,
                saving=True,
                card_state_revision=session.card_state_revision + 1,
                card_state_loading=False,
            )
            return session.selection, claimed_revision

    def begin_selection_refresh(
        self,
        session_id: EditSessionId,
        *,
        expected_selection_revision: int,
        expected_review_revision: int,
    ) -> tuple[SelectiveSenseSelection, int]:
        """Claim one revision-bound external selection refresh."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            self._ensure_review_is_not_saving(session)
            if (
                session.selection_revision != expected_selection_revision
                or session.auto_split_review_revision != expected_review_revision
                or session.auto_split_review is not None
            ):
                raise SelectiveAddSelectionNotCurrentError(
                    f"{session_id} selective-add selection is stale"
                )
            claimed_revision = session.selection_revision + 1
            self.store.records[session_id] = replace(
                session,
                selection_revision=claimed_revision,
                refreshing=True,
                card_state_revision=session.card_state_revision + 1,
                card_state_loading=False,
            )
            return session.selection, claimed_revision

    def finish_selection_refresh(
        self,
        session_id: EditSessionId,
        *,
        claimed_revision: int,
        transition: Callable[[SelectiveSenseSelection], SelectiveSenseSelection],
    ) -> SelectiveSenseSelection:
        """Publish refresh output only while its source claim remains current."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            if not session.refreshing or session.selection_revision != claimed_revision:
                raise SelectiveAddSelectionNotCurrentError(
                    f"{session_id} selective-add refresh claim is stale"
                )
            selection = transition(session.selection)
            self.store.records[session_id] = replace(
                session,
                selection=selection,
                selection_revision=session.selection_revision + 1,
                refreshing=False,
            )
            return selection

    def cancel_selection_refresh(
        self,
        session_id: EditSessionId,
        *,
        claimed_revision: int,
    ) -> int:
        """Release a failed refresh claim without publishing partial state."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            if not session.refreshing or session.selection_revision != claimed_revision:
                raise SelectiveAddSelectionNotCurrentError(
                    f"{session_id} selective-add refresh claim is stale"
                )
            released_revision = session.selection_revision + 1
            self.store.records[session_id] = replace(
                session,
                selection_revision=released_revision,
                refreshing=False,
            )
            return released_revision

    def cancel_manual_save(
        self,
        session_id: EditSessionId,
        *,
        claimed_revision: int,
    ) -> int:
        """Release a failed manual-write claim without reviving stale work."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            if not session.saving or session.selection_revision != claimed_revision:
                raise SelectiveAddSelectionNotCurrentError(
                    f"{session_id} selective-add save claim is stale"
                )
            released_revision = session.selection_revision + 1
            self.store.records[session_id] = replace(
                session,
                selection_revision=released_revision,
                saving=False,
            )
            return released_revision

    def begin_refresh_after_manual_save(
        self,
        session_id: EditSessionId,
        *,
        claimed_revision: int,
    ) -> tuple[SelectiveSenseSelection, int]:
        """Atomically turn a drifted pre-write save claim into a refresh claim."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            if not session.saving or session.selection_revision != claimed_revision:
                raise SelectiveAddSelectionNotCurrentError(
                    f"{session_id} selective-add save claim is stale"
                )
            refresh_revision = session.selection_revision + 1
            self.store.records[session_id] = replace(
                session,
                selection_revision=refresh_revision,
                saving=False,
                refreshing=True,
            )
            return session.selection, refresh_revision

    def finish_manual_save(
        self,
        session_id: EditSessionId,
        *,
        claimed_revision: int,
    ) -> None:
        """Consume a successful manual-write claim and its session."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            if not session.saving or session.selection_revision != claimed_revision:
                raise SelectiveAddSelectionNotCurrentError(
                    f"{session_id} selective-add save claim is stale"
                )
            self.store.records.pop(session_id, None)

    def update_if_current(
        self,
        session_id: EditSessionId,
        expected_selection_revision: int,
        expected_review_revision: int,
        transition: Callable[[SelectiveSenseSelection], SelectiveSenseSelection],
    ) -> SelectiveSenseSelection:
        """Apply a transition only if its full workflow source is still current."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            if (
                session.selection_revision != expected_selection_revision
                or session.auto_split_review_revision != expected_review_revision
            ):
                raise SelectiveAddSelectionNotCurrentError(
                    f"{session_id} selective-add selection is stale"
                )
            self._ensure_review_is_not_saving(session)
            selection = transition(session.selection)
            self.store.records[session_id] = replace(
                session,
                selection=selection,
                unsplit_examples=None,
                selection_revision=session.selection_revision + 1,
                auto_split_review=None,
                auto_split_review_revision=(
                    session.auto_split_review_revision
                    + (1 if session.auto_split_review is not None else 0)
                ),
            )
            return selection

    def navigate(
        self,
        session_id: EditSessionId,
        transition: Callable[[SelectiveSenseSelection], SelectiveSenseSelection],
    ) -> SelectiveSenseSelection:
        """Update presentation position without invalidating provenance."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            self._ensure_review_is_not_saving(session)
            selection = transition(session.selection)
            self.store.records[session_id] = replace(
                session,
                selection=selection,
                selection_revision=session.selection_revision + 1,
                card_state_revision=session.card_state_revision + 1,
                card_state_loading=False,
            )
            return selection

    def apply_auto_split_if_current(
        self,
        session_id: EditSessionId,
        expected_selection_revision: int,
        expected_review_revision: int,
        selection: SelectiveSenseSelection,
        provenance: AutoSplitReviewProvenance,
        dispositions: tuple[AutoSplitSenseDispositionEntry, ...],
        review_candidates: tuple[AutoSplitReviewCandidateOption, ...] = (),
    ) -> DiscordAutoSplitReview:
        """Apply a proposal only if its source selection is still current."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            if (
                session.selection_revision != expected_selection_revision
                or session.auto_split_review_revision != expected_review_revision
            ):
                raise SelectiveAddSelectionNotCurrentError(
                    f"{session_id} selective-add selection is stale"
                )
            self._ensure_review_is_not_saving(session)
            return self._store_auto_split(
                session,
                selection,
                provenance,
                dispositions,
                review_candidates,
            )

    def _store_auto_split(
        self,
        session: DiscordSelectiveAddSession,
        selection: SelectiveSenseSelection,
        provenance: AutoSplitReviewProvenance,
        dispositions: tuple[AutoSplitSenseDispositionEntry, ...],
        review_candidates: tuple[AutoSplitReviewCandidateOption, ...],
    ) -> DiscordAutoSplitReview:
        dispositions = validate_auto_split_dispositions(
            dispositions,
            expected_option_ids=tuple(
                option.option_id for option in selection.preview.options
            ),
        )
        review_candidates = validate_auto_split_review_candidates(
            review_candidates,
            dispositions=dispositions,
        )
        validate_auto_split_selection(
            selection,
            provenance,
            dispositions,
        )
        revision = session.auto_split_review_revision + 1
        current = DiscordAutoSplitReview(
            revision=revision,
            provenance=provenance,
            recommended_option_ids=selection.selected_option_ids,
            recommended_example_ids=tuple(
                (
                    option_id,
                    selection.selected_examples[option_id].option_id,
                )
                for option_id in selection.selected_option_ids
            ),
            dispositions=dispositions,
            review_candidates=review_candidates,
        )
        self.store.records[session.session_id] = replace(
            session,
            selection=selection,
            selection_revision=session.selection_revision + 1,
            auto_split_review=current,
            auto_split_review_revision=revision,
        )
        return current

    def set_auto_split_abstention_disposition(
        self,
        session_id: EditSessionId,
        *,
        revision: int,
        option_id: str,
        disposition: AutoSplitSenseDisposition,
    ) -> DiscordAutoSplitReview:
        """Suspend or omit one unmatched or manually overridden sense."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            self._ensure_review_is_not_saving(session)
            current = self._require_review(session, revision)
            revision = session.auto_split_review_revision + 1
            selection, review = apply_abstention_disposition(
                session.selection,
                current,
                revision=revision,
                option_id=option_id,
                disposition=disposition,
                clear_preserved_option=False,
            )
            self.store.records[session_id] = replace(
                session,
                selection=selection,
                selection_revision=session.selection_revision + 1,
                auto_split_review=review,
                auto_split_review_revision=revision,
            )
            return review

    def publish_auto_split_example_candidates(
        self,
        session_id: EditSessionId,
        *,
        expected_selection_revision: int,
        expected_review_revision: int,
        option_id: str,
        candidates: tuple[SelectiveExampleCandidate, ...],
    ) -> DiscordAutoSplitReview:
        """Publish one exact sense's externally fetched replacement candidates."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            current = self._require_example_review_if_current(
                session,
                expected_selection_revision=expected_selection_revision,
                expected_review_revision=expected_review_revision,
            )
            require_active_example_sense(current, option_id)
            selection, review = publish_example_candidates(
                session.selection,
                current,
                option_id=option_id,
                candidates=candidates,
                revision=session.auto_split_review_revision + 1,
            )
            self.store.records[session_id] = replace(
                session,
                selection=selection,
                selection_revision=session.selection_revision + 1,
                auto_split_review=review,
                auto_split_review_revision=review.revision,
            )
            return review

    def select_auto_split_example(
        self,
        session_id: EditSessionId,
        *,
        expected_selection_revision: int,
        expected_review_revision: int,
        option_id: str,
        example_id: str,
    ) -> DiscordAutoSplitReview:
        """Choose one published example without clearing Auto-Split provenance."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            current = self._require_example_review_if_current(
                session,
                expected_selection_revision=expected_selection_revision,
                expected_review_revision=expected_review_revision,
            )
            require_active_example_sense(current, option_id)
            selection, review = select_example(
                session.selection,
                current,
                option_id=option_id,
                example_id=example_id,
                revision=session.auto_split_review_revision + 1,
            )
            self.store.records[session_id] = replace(
                session,
                selection=selection,
                selection_revision=session.selection_revision + 1,
                auto_split_review=review,
                auto_split_review_revision=review.revision,
            )
            return review

    def set_custom_auto_split_example(
        self,
        session_id: EditSessionId,
        *,
        expected_selection_revision: int,
        expected_review_revision: int,
        option_id: str,
        sentence: str,
        source: str = "",
    ) -> DiscordAutoSplitReview:
        """Create and select one custom example without changing sibling senses."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            current = self._require_example_review_if_current(
                session,
                expected_selection_revision=expected_selection_revision,
                expected_review_revision=expected_review_revision,
            )
            require_active_example_sense(current, option_id)
            selection, review = select_custom_example(
                session.selection,
                current,
                option_id=option_id,
                sentence=sentence,
                source=source,
                revision=session.auto_split_review_revision + 1,
            )
            self.store.records[session_id] = replace(
                session,
                selection=selection,
                selection_revision=session.selection_revision + 1,
                auto_split_review=review,
                auto_split_review_revision=review.revision,
            )
            return review

    def select_auto_split_review_candidate(
        self,
        session_id: EditSessionId,
        *,
        revision: int,
        option_id: str,
        example_id: str,
    ) -> DiscordAutoSplitReview:
        """Activate one unconfirmed candidate after an explicit human choice."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            self._ensure_review_is_not_saving(session)
            current = self._require_review(session, revision)
            selection, review = select_review_candidate(
                session.selection,
                current,
                option_id=option_id,
                example_id=example_id,
                revision=session.auto_split_review_revision + 1,
            )
            self.store.records[session_id] = replace(
                session,
                selection=selection,
                selection_revision=session.selection_revision + 1,
                auto_split_review=review,
                auto_split_review_revision=review.revision,
            )
            return review

    def begin_auto_split_confirmation(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> DiscordAutoSplitReview:
        """Claim the current recommendation before the existing write wrapper runs."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            current = self._require_review(session, revision)
            if current.saving:
                raise AutoSplitReviewSaveInProgressError(
                    f"{session_id} Auto-Split confirmation is already saving"
                )
            claimed = claim_confirmation(current)
            self.store.records[session_id] = replace(
                session,
                auto_split_review=claimed,
                selection_revision=session.selection_revision + 1,
            )
            return claimed

    def clear_auto_split_review(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> SelectiveSenseSelection:
        """Return an Auto-Split review to an empty manual sense selection."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            current = self._require_review(session, revision)
            if current.saving:
                raise AutoSplitReviewSaveInProgressError(
                    f"{session_id} Auto-Split confirmation is already saving"
                )
            selection = SelectiveSenseSelection(session.selection.preview)
            self.store.records[session_id] = replace(
                session,
                selection=selection,
                selection_revision=session.selection_revision + 1,
                auto_split_review=None,
                auto_split_review_revision=session.auto_split_review_revision + 1,
            )
            return selection

    def finish_auto_split_confirmation(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> None:
        with self.store.transaction():
            session = self._selective_session(session_id)
            current = self._require_review(session, revision)
            if not current.saving:
                raise AutoSplitReviewNotCurrentError(
                    f"{session_id} Auto-Split confirmation is not saving"
                )
            self.store.records[session_id] = replace(
                session,
                selection_revision=session.selection_revision + 1,
                auto_split_review=None,
                auto_split_review_revision=session.auto_split_review_revision + 1,
            )

    def cancel_auto_split_confirmation(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> None:
        with self.store.transaction():
            session = self._selective_session(session_id)
            current = self._require_review(session, revision)
            if not current.saving:
                raise AutoSplitReviewNotCurrentError(
                    f"{session_id} Auto-Split confirmation is not saving"
                )
            self.store.records[session_id] = replace(
                session,
                selection_revision=session.selection_revision + 1,
                auto_split_review=replace(current, saving=False),
            )

    def begin_refresh_after_auto_split_confirmation(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> tuple[SelectiveSenseSelection, int]:
        """Atomically invalidate a drifted recommendation and claim refresh."""

        with self.store.transaction():
            session = self._selective_session(session_id)
            current = self._require_review(session, revision)
            if not current.saving:
                raise AutoSplitReviewNotCurrentError(
                    f"{session_id} Auto-Split confirmation is not saving"
                )
            refresh_revision = session.selection_revision + 1
            self.store.records[session_id] = replace(
                session,
                selection_revision=refresh_revision,
                refreshing=True,
                auto_split_review=None,
                auto_split_review_revision=session.auto_split_review_revision + 1,
            )
            return session.selection, refresh_revision

    def discard(self, session_id: EditSessionId) -> None:
        with self.store.transaction():
            session = self.store.records.get(session_id)
            if session is None:
                return
            if not isinstance(session, DiscordSelectiveAddSession):
                raise EditSessionKindError(
                    f"{session_id} is not a selective-add session"
                )
            self._ensure_review_is_not_saving(session)
            self.store.records.pop(session_id, None)

    def _selective_session(
        self,
        session_id: EditSessionId,
    ) -> DiscordSelectiveAddSession:
        session = self.store.get_touched(session_id)
        if not isinstance(session, DiscordSelectiveAddSession):
            raise EditSessionKindError(f"{session_id} is not a selective-add session")
        return session

    @staticmethod
    def _ensure_review_is_not_saving(session: DiscordSelectiveAddSession) -> None:
        if session.refreshing:
            raise SelectiveAddRefreshInProgressError(
                f"{session.session_id} selective-add state is being refreshed"
            )
        if session.saving:
            raise SelectiveAddSaveInProgressError(
                f"{session.session_id} selective-add card write is already saving"
            )
        current = session.auto_split_review
        if current is not None and current.saving:
            raise AutoSplitReviewSaveInProgressError(
                f"{session.session_id} Auto-Split confirmation is already saving"
            )

    @staticmethod
    def _require_review(
        session: DiscordSelectiveAddSession,
        revision: int,
    ) -> DiscordAutoSplitReview:
        current = session.auto_split_review
        if current is None or current.revision != revision:
            raise AutoSplitReviewNotCurrentError(
                f"{session.session_id} Auto-Split recommendation is stale"
            )
        return current

    def _require_example_review_if_current(
        self,
        session: DiscordSelectiveAddSession,
        *,
        expected_selection_revision: int,
        expected_review_revision: int,
    ) -> DiscordAutoSplitReview:
        if (
            session.selection_revision != expected_selection_revision
            or session.auto_split_review_revision != expected_review_revision
        ):
            raise SelectiveAddSelectionNotCurrentError(
                f"{session.session_id} selective-add selection is stale"
            )
        self._ensure_review_is_not_saving(session)
        return self._require_review(session, expected_review_revision)
