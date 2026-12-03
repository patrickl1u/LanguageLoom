"""Atomic rebuild-selection and preview transitions."""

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
from anki_builder_app.deck_content.workflows.rebuild import RebuildPreview
from anki_builder_app.deck_content.workflows.selective_add_models import (
    RebuildSelectionState,
    SelectiveExampleCandidate,
    SelectiveSenseSelection,
)

from .models import (
    AutoSplitReviewNotCurrentError,
    AutoSplitReviewSaveInProgressError,
    DiscordAutoSplitReview,
    DiscordEditSession,
    DiscordRebuildPreview,
    EditSessionId,
    EditSessionKindError,
    RebuildPreviewNotCurrentError,
    RebuildPreviewGenerationInProgressError,
    RebuildPreviewSaveInProgressError,
    RebuildRefreshInProgressError,
    RebuildSaveInProgressError,
    RebuildSelectionNotCurrentError,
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


class RebuildSessionService:
    """Own rebuild selection and versioned previews in the shared store."""

    def __init__(self, store: EditSessionStore) -> None:
        self.store = store

    def set_selection(
        self,
        session_id: EditSessionId,
        rebuild: RebuildSelectionState,
    ) -> None:
        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_review_is_not_saving(session)
            self.store.records[session_id] = replace(
                session,
                rebuild=rebuild,
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
                auto_split_review=None,
                auto_split_review_revision=(
                    session.auto_split_review_revision
                    + (1 if session.auto_split_review is not None else 0)
                ),
            )

    def get_selection(
        self,
        session_id: EditSessionId,
    ) -> RebuildSelectionState:
        with self.store.transaction():
            session = self._edit_session(session_id)
            if session.rebuild is None:
                raise EditSessionKindError(f"{session_id} has no rebuild selection")
            return session.rebuild

    def get_selection_with_revisions(
        self,
        session_id: EditSessionId,
    ) -> tuple[RebuildSelectionState, int, int]:
        """Return rebuild state and its workflow revisions atomically."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            if session.rebuild is None:
                raise EditSessionKindError(f"{session_id} has no rebuild selection")
            return (
                session.rebuild,
                session.rebuild_selection_revision,
                session.auto_split_review_revision,
            )

    def update_selection(
        self,
        session_id: EditSessionId,
        transition: Callable[[SelectiveSenseSelection], SelectiveSenseSelection],
    ) -> SelectiveSenseSelection:
        with self.store.transaction():
            session = self._edit_session(session_id)
            if session.rebuild is None:
                raise EditSessionKindError(f"{session_id} has no rebuild selection")
            current_review = session.auto_split_review
            if session.rebuild_saving:
                raise RebuildSaveInProgressError(
                    f"{session.session_id} rebuild card write is already saving"
                )
            if current_review is not None and current_review.saving:
                raise AutoSplitReviewSaveInProgressError(
                    f"{session.session_id} Auto-Split confirmation is already saving"
                )
            selection = transition(session.rebuild.selection)
            rebuild = replace(session.rebuild, selection=selection)
            self.store.records[session_id] = replace(
                session,
                rebuild=rebuild,
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
                rebuild_refreshing=False,
                auto_split_review=None,
                auto_split_review_revision=(
                    session.auto_split_review_revision
                    + (1 if session.auto_split_review is not None else 0)
                ),
            )
            return selection

    def begin_manual_save(
        self,
        session_id: EditSessionId,
        *,
        expected_selection_revision: int,
        expected_review_revision: int,
    ) -> tuple[RebuildSelectionState, int]:
        """Claim one revision-bound non-Auto-Split rebuild write."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_review_is_not_saving(session)
            if (
                session.rebuild_selection_revision != expected_selection_revision
                or session.auto_split_review_revision != expected_review_revision
                or session.auto_split_review is not None
                or session.rebuild is None
            ):
                raise RebuildSelectionNotCurrentError(
                    f"{session_id} rebuild selection is stale"
                )
            claimed_revision = session.rebuild_selection_revision + 1
            self.store.records[session_id] = replace(
                session,
                rebuild_selection_revision=claimed_revision,
                rebuild_saving=True,
            )
            return session.rebuild, claimed_revision

    def cancel_manual_save(
        self,
        session_id: EditSessionId,
        *,
        claimed_revision: int,
    ) -> int:
        """Release a failed rebuild-write claim without publishing state."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            if (
                not session.rebuild_saving
                or session.rebuild_selection_revision != claimed_revision
                or session.rebuild is None
            ):
                raise RebuildSelectionNotCurrentError(
                    f"{session_id} rebuild save claim is stale"
                )
            released_revision = session.rebuild_selection_revision + 1
            self.store.records[session_id] = replace(
                session,
                rebuild_selection_revision=released_revision,
                rebuild_saving=False,
            )
            return released_revision

    def finish_manual_save(
        self,
        session_id: EditSessionId,
        *,
        claimed_revision: int,
    ) -> None:
        """Consume a successful rebuild-write claim and its selection."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            if (
                not session.rebuild_saving
                or session.rebuild_selection_revision != claimed_revision
                or session.rebuild is None
            ):
                raise RebuildSelectionNotCurrentError(
                    f"{session_id} rebuild save claim is stale"
                )
            self.store.records[session_id] = replace(
                session,
                rebuild=None,
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
                rebuild_saving=False,
                auto_split_review=None,
                auto_split_review_revision=(
                    session.auto_split_review_revision
                    + (1 if session.auto_split_review is not None else 0)
                ),
            )

    def update_selection_if_current(
        self,
        session_id: EditSessionId,
        expected_selection_revision: int,
        expected_review_revision: int,
        transition: Callable[[SelectiveSenseSelection], SelectiveSenseSelection],
    ) -> SelectiveSenseSelection:
        """Apply a transition only if its full workflow source is still current."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            if (
                session.rebuild_selection_revision != expected_selection_revision
                or session.auto_split_review_revision != expected_review_revision
            ):
                raise RebuildSelectionNotCurrentError(
                    f"{session_id} rebuild selection is stale"
                )
            self._ensure_review_is_not_saving(session)
            if session.rebuild is None:
                raise EditSessionKindError(f"{session_id} has no rebuild selection")
            selection = transition(session.rebuild.selection)
            self.store.records[session_id] = replace(
                session,
                rebuild=replace(session.rebuild, selection=selection),
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
                auto_split_review=None,
                auto_split_review_revision=(
                    session.auto_split_review_revision
                    + (1 if session.auto_split_review is not None else 0)
                ),
            )
            return selection

    def begin_selection_refresh(
        self,
        session_id: EditSessionId,
        *,
        expected_selection_revision: int,
        expected_review_revision: int,
    ) -> tuple[SelectiveSenseSelection, int]:
        """Claim one revision-bound external rebuild-state refresh."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_review_is_not_saving(session)
            if (
                session.rebuild_selection_revision != expected_selection_revision
                or session.auto_split_review_revision != expected_review_revision
                or session.auto_split_review is not None
                or session.rebuild is None
            ):
                raise RebuildSelectionNotCurrentError(
                    f"{session_id} rebuild selection is stale"
                )
            claimed_revision = session.rebuild_selection_revision + 1
            self.store.records[session_id] = replace(
                session,
                rebuild_selection_revision=claimed_revision,
                rebuild_refreshing=True,
            )
            return session.rebuild.selection, claimed_revision

    def finish_selection_refresh(
        self,
        session_id: EditSessionId,
        *,
        claimed_revision: int,
        transition: Callable[[SelectiveSenseSelection], SelectiveSenseSelection],
    ) -> SelectiveSenseSelection:
        """Publish rebuild refresh output while its source claim is current."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            if (
                not session.rebuild_refreshing
                or session.rebuild_selection_revision != claimed_revision
                or session.rebuild is None
            ):
                raise RebuildSelectionNotCurrentError(
                    f"{session_id} rebuild refresh claim is stale"
                )
            selection = transition(session.rebuild.selection)
            self.store.records[session_id] = replace(
                session,
                rebuild=replace(session.rebuild, selection=selection),
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
                rebuild_refreshing=False,
            )
            return selection

    def cancel_selection_refresh(
        self,
        session_id: EditSessionId,
        *,
        claimed_revision: int,
    ) -> int:
        """Release a failed rebuild refresh claim."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            if (
                not session.rebuild_refreshing
                or session.rebuild_selection_revision != claimed_revision
            ):
                raise RebuildSelectionNotCurrentError(
                    f"{session_id} rebuild refresh claim is stale"
                )
            released_revision = session.rebuild_selection_revision + 1
            self.store.records[session_id] = replace(
                session,
                rebuild_selection_revision=released_revision,
                rebuild_refreshing=False,
            )
            return released_revision

    def navigate_selection(
        self,
        session_id: EditSessionId,
        transition: Callable[[SelectiveSenseSelection], SelectiveSenseSelection],
    ) -> SelectiveSenseSelection:
        """Update presentation position while retaining recommendation provenance."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_review_is_not_saving(session)
            if session.rebuild is None:
                raise EditSessionKindError(f"{session_id} has no rebuild selection")
            selection = transition(session.rebuild.selection)
            self.store.records[session_id] = replace(
                session,
                rebuild=replace(session.rebuild, selection=selection),
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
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
        """Apply a proposal only if its full rebuild source is still current."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            if (
                session.rebuild_selection_revision != expected_selection_revision
                or session.auto_split_review_revision != expected_review_revision
            ):
                raise RebuildSelectionNotCurrentError(
                    f"{session_id} rebuild selection is stale"
                )
            self._ensure_review_is_not_saving(session)
            if session.rebuild is None:
                raise EditSessionKindError(f"{session_id} has no rebuild selection")
            return self._store_auto_split(
                session,
                selection,
                provenance,
                dispositions,
                review_candidates,
            )

    def _store_auto_split(
        self,
        session: DiscordEditSession,
        selection: SelectiveSenseSelection,
        provenance: AutoSplitReviewProvenance,
        dispositions: tuple[AutoSplitSenseDispositionEntry, ...],
        review_candidates: tuple[AutoSplitReviewCandidateOption, ...],
    ) -> DiscordAutoSplitReview:
        if session.rebuild is None:
            raise EditSessionKindError(f"{session.session_id} has no rebuild selection")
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
            rebuild=replace(session.rebuild, selection=selection),
            rebuild_selection_revision=(session.rebuild_selection_revision + 1),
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
        """Suspend or omit one unmatched or manually overridden rebuild sense."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_review_is_not_saving(session)
            current = self._require_auto_split_review(session, revision)
            assert session.rebuild is not None
            selection, review = apply_abstention_disposition(
                session.rebuild.selection,
                current,
                revision=session.auto_split_review_revision + 1,
                option_id=option_id,
                disposition=disposition,
                clear_preserved_option=True,
            )
            self.store.records[session_id] = replace(
                session,
                rebuild=replace(session.rebuild, selection=selection),
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
                auto_split_review=review,
                auto_split_review_revision=review.revision,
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
        """Publish one rebuild sense's revision-bound replacement candidates."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            current = self._require_example_review_if_current(
                session,
                expected_selection_revision=expected_selection_revision,
                expected_review_revision=expected_review_revision,
            )
            require_active_example_sense(current, option_id)
            if session.rebuild is None:
                raise EditSessionKindError(f"{session_id} has no rebuild selection")
            selection, review = publish_example_candidates(
                session.rebuild.selection,
                current,
                option_id=option_id,
                candidates=candidates,
                revision=session.auto_split_review_revision + 1,
            )
            self.store.records[session_id] = replace(
                session,
                rebuild=replace(session.rebuild, selection=selection),
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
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
        """Choose one rebuild example without clearing Auto-Split provenance."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            current = self._require_example_review_if_current(
                session,
                expected_selection_revision=expected_selection_revision,
                expected_review_revision=expected_review_revision,
            )
            require_active_example_sense(current, option_id)
            if session.rebuild is None:
                raise EditSessionKindError(f"{session_id} has no rebuild selection")
            selection, review = select_example(
                session.rebuild.selection,
                current,
                option_id=option_id,
                example_id=example_id,
                revision=session.auto_split_review_revision + 1,
            )
            self.store.records[session_id] = replace(
                session,
                rebuild=replace(session.rebuild, selection=selection),
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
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
        """Create and choose one custom rebuild example for an active sense."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            current = self._require_example_review_if_current(
                session,
                expected_selection_revision=expected_selection_revision,
                expected_review_revision=expected_review_revision,
            )
            require_active_example_sense(current, option_id)
            if session.rebuild is None:
                raise EditSessionKindError(f"{session_id} has no rebuild selection")
            selection, review = select_custom_example(
                session.rebuild.selection,
                current,
                option_id=option_id,
                sentence=sentence,
                source=source,
                revision=session.auto_split_review_revision + 1,
            )
            self.store.records[session_id] = replace(
                session,
                rebuild=replace(session.rebuild, selection=selection),
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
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
        """Activate one unconfirmed rebuild candidate after human review."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_review_is_not_saving(session)
            current = self._require_auto_split_review(session, revision)
            if session.rebuild is None:
                raise EditSessionKindError(f"{session_id} has no rebuild selection")
            selection, review = select_review_candidate(
                session.rebuild.selection,
                current,
                option_id=option_id,
                example_id=example_id,
                revision=session.auto_split_review_revision + 1,
            )
            self.store.records[session_id] = replace(
                session,
                rebuild=replace(session.rebuild, selection=selection),
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
                auto_split_review=review,
                auto_split_review_revision=review.revision,
            )
            return review

    def begin_auto_split_confirmation(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> DiscordAutoSplitReview:
        with self.store.transaction():
            session = self._edit_session(session_id)
            current = self._require_auto_split_review(session, revision)
            if current.saving:
                raise AutoSplitReviewSaveInProgressError(
                    f"{session_id} Auto-Split confirmation is already saving"
                )
            claimed = claim_confirmation(current)
            self.store.records[session_id] = replace(
                session,
                auto_split_review=claimed,
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
            )
            return claimed

    def set_auto_split_preserve_option(
        self,
        session_id: EditSessionId,
        *,
        expected_selection_revision: int,
        expected_review_revision: int,
        option_id: str,
    ) -> DiscordAutoSplitReview:
        """Choose one retained Auto-Split sense to keep the existing schedule."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            current = self._require_example_review_if_current(
                session,
                expected_selection_revision=expected_selection_revision,
                expected_review_revision=expected_review_revision,
            )
            entry = next(
                (
                    value
                    for value in current.dispositions
                    if value.option_id == option_id
                ),
                None,
            )
            if entry is None or entry.disposition is AutoSplitSenseDisposition.OMIT:
                raise ValueError("the preserved Auto-Split sense must be retained")
            next_revision = session.auto_split_review_revision + 1
            review = replace(
                current,
                revision=next_revision,
                preserve_option_id=option_id,
            )
            self.store.records[session_id] = replace(
                session,
                auto_split_review=review,
                auto_split_review_revision=next_revision,
            )
            return review

    def clear_auto_split_review(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> SelectiveSenseSelection:
        """Return an Auto-Split review to an empty manual rebuild selection."""

        with self.store.transaction():
            session = self._edit_session(session_id)
            current = self._require_auto_split_review(session, revision)
            if current.saving:
                raise AutoSplitReviewSaveInProgressError(
                    f"{session_id} Auto-Split confirmation is already saving"
                )
            if session.rebuild is None:
                raise EditSessionKindError(f"{session_id} has no rebuild selection")
            selection = SelectiveSenseSelection(session.rebuild.selection.preview)
            self.store.records[session_id] = replace(
                session,
                rebuild=replace(session.rebuild, selection=selection),
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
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
            session = self._edit_session(session_id)
            current = self._require_auto_split_review(session, revision)
            if not current.saving:
                raise AutoSplitReviewNotCurrentError(
                    f"{session_id} Auto-Split confirmation is not saving"
                )
            self.store.records[session_id] = replace(
                session,
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
                auto_split_review=None,
                auto_split_review_revision=session.auto_split_review_revision + 1,
            )

    def cancel_auto_split_confirmation(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> None:
        with self.store.transaction():
            session = self._edit_session(session_id)
            current = self._require_auto_split_review(session, revision)
            if not current.saving:
                raise AutoSplitReviewNotCurrentError(
                    f"{session_id} Auto-Split confirmation is not saving"
                )
            self.store.records[session_id] = replace(
                session,
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
                auto_split_review=replace(current, saving=False),
            )

    def clear_selection(self, session_id: EditSessionId) -> None:
        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_review_is_not_saving(session)
            self.store.records[session_id] = replace(
                session,
                rebuild=None,
                rebuild_selection_revision=(session.rebuild_selection_revision + 1),
                auto_split_review=None,
                auto_split_review_revision=(
                    session.auto_split_review_revision
                    + (1 if session.auto_split_review is not None else 0)
                ),
            )

    def begin_generation(self, session_id: EditSessionId, *, selection_revision: int | None = None) -> int:
        """Admit one provider operation before any awaited acknowledgement."""
        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_review_is_not_saving(session)
            current = session.rebuild_preview
            if current is not None and current.saving:
                raise RebuildPreviewSaveInProgressError("Preview is being saved")
            if selection_revision is not None and session.rebuild_selection_revision != selection_revision:
                raise RebuildPreviewNotCurrentError("Rebuild choices are no longer current")
            claim = session.rebuild_generation_revision + 1
            self.store.records[session_id] = replace(
                session, rebuild_generation=claim, rebuild_generation_revision=claim,
            )
            return claim

    def finish_generation(self, session_id: EditSessionId, claim: int, preview: RebuildPreview) -> tuple[DiscordRebuildPreview | None, DiscordRebuildPreview]:
        """Publish only the generation still owned by this operation."""
        with self.store.transaction():
            session = self._edit_session(session_id)
            if session.rebuild_generation != claim:
                raise RebuildPreviewNotCurrentError("Preview generation is no longer current")
            self.store.records[session_id] = replace(session, rebuild_generation=None)
            self.clear_selection(session_id)
            return self.set_preview(session_id, preview)

    def finish_generation_selection(self, session_id: EditSessionId, claim: int, selection: RebuildSelectionState) -> None:
        """Publish a split prompt only while its preparation is still current."""
        with self.store.transaction():
            session = self._edit_session(session_id)
            if session.rebuild_generation != claim:
                raise RebuildPreviewNotCurrentError("Preview generation is no longer current")
            self.store.records[session_id] = replace(session, rebuild_generation=None)
            self.set_selection(session_id, selection)

    def cancel_generation(self, session_id: EditSessionId, claim: int) -> None:
        """Release this operation without changing the retained preview."""
        with self.store.transaction():
            session = self._edit_session(session_id)
            if session.rebuild_generation == claim:
                self.store.records[session_id] = replace(session, rebuild_generation=None)

    @staticmethod
    def _ensure_generation_idle(session: DiscordEditSession) -> None:
        if session.rebuild_generation is not None:
            raise RebuildPreviewGenerationInProgressError("Preview is being generated. Please wait.")

    def set_preview(
        self,
        session_id: EditSessionId,
        preview: RebuildPreview,
    ) -> tuple[DiscordRebuildPreview | None, DiscordRebuildPreview]:
        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_generation_idle(session)
            if session.rebuild_preview is not None and session.rebuild_preview.saving:
                raise RebuildPreviewSaveInProgressError(
                    f"{session_id} rebuild preview is being saved"
                )
            current = DiscordRebuildPreview(
                revision=session.rebuild_preview_revision + 1,
                preview=preview,
            )
            self.store.records[session_id] = replace(
                session,
                rebuild_preview=current,
                rebuild_preview_revision=current.revision,
            )
            return session.rebuild_preview, current

    def get_preview(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> DiscordRebuildPreview:
        with self.store.transaction():
            return self._require_preview(
                self._edit_session(session_id),
                revision,
            )

    def begin_preview_save(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> RebuildPreview:
        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_generation_idle(session)
            current = self._require_preview(session, revision)
            claimed = replace(current, saving=True)
            self.store.records[session_id] = replace(
                session,
                rebuild_preview=claimed,
            )
            return claimed.preview

    def finish_preview_save(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> None:
        with self.store.transaction():
            session = self._edit_session(session_id)
            current = self._require_preview(
                session,
                revision,
                allow_saving=True,
            )
            if not current.saving:
                raise EditSessionKindError(
                    f"{session_id} rebuild preview is not being saved"
                )
            self.store.records[session_id] = replace(
                session,
                rebuild_preview=None,
                rebuild_preview_revision=session.rebuild_preview_revision + 1,
            )

    def cancel_preview_save(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> None:
        with self.store.transaction():
            session = self._edit_session(session_id)
            current = self._require_preview(
                session,
                revision,
                allow_saving=True,
            )
            if not current.saving:
                raise EditSessionKindError(
                    f"{session_id} rebuild preview is not being saved"
                )
            self.store.records[session_id] = replace(
                session,
                rebuild_preview=replace(current, saving=False),
            )

    def clear_preview(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> RebuildPreview:
        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_generation_idle(session)
            current = self._require_preview(session, revision)
            self.store.records[session_id] = replace(
                session,
                rebuild_preview=None,
                rebuild_preview_revision=session.rebuild_preview_revision + 1,
            )
            return current.preview

    def clear_preview_if_current(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> RebuildPreview | None:
        with self.store.transaction():
            session = self._edit_session(session_id)
            current = session.rebuild_preview
            if current is None or current.revision != revision or current.saving or session.rebuild_generation is not None:
                return None
            self.store.records[session_id] = replace(
                session,
                rebuild_preview=None,
                rebuild_preview_revision=session.rebuild_preview_revision + 1,
            )
            return current.preview

    def _edit_session(self, session_id: EditSessionId) -> DiscordEditSession:
        session = self.store.get_touched(session_id)
        if not isinstance(session, DiscordEditSession):
            raise EditSessionKindError(f"{session_id} is not an edit session")
        return session

    @staticmethod
    def _ensure_review_is_not_saving(session: DiscordEditSession) -> None:
        RebuildSessionService._ensure_generation_idle(session)
        if session.rebuild_saving:
            raise RebuildSaveInProgressError(
                f"{session.session_id} rebuild card write is already saving"
            )
        if session.rebuild_refreshing:
            raise RebuildRefreshInProgressError(
                f"{session.session_id} rebuild state is being refreshed"
            )
        current = session.auto_split_review
        if current is not None and current.saving:
            raise AutoSplitReviewSaveInProgressError(
                f"{session.session_id} Auto-Split confirmation is already saving"
            )

    @staticmethod
    def _require_auto_split_review(
        session: DiscordEditSession,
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
        session: DiscordEditSession,
        *,
        expected_selection_revision: int,
        expected_review_revision: int,
    ) -> DiscordAutoSplitReview:
        if (
            session.rebuild_selection_revision != expected_selection_revision
            or session.auto_split_review_revision != expected_review_revision
        ):
            raise RebuildSelectionNotCurrentError(
                f"{session.session_id} rebuild selection is stale"
            )
        self._ensure_review_is_not_saving(session)
        return self._require_auto_split_review(session, expected_review_revision)

    @staticmethod
    def _require_preview(
        session: DiscordEditSession,
        revision: int,
        *,
        allow_saving: bool = False,
    ) -> DiscordRebuildPreview:
        current = session.rebuild_preview
        if current is None:
            raise RebuildPreviewNotCurrentError(
                f"{session.session_id} has no rebuild preview"
            )
        if current.revision != revision:
            raise RebuildPreviewNotCurrentError(
                f"{session.session_id} rebuild preview is stale"
            )
        if current.saving and not allow_saving:
            raise RebuildPreviewSaveInProgressError(
                f"{session.session_id} rebuild preview is being saved"
            )
        return current
