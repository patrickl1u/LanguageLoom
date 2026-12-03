"""Atomic sentence-audio preview transitions."""

from __future__ import annotations

from dataclasses import replace

from anki_builder_app.deck_content.workflows.editing.models import (
    SentenceAudioPreview,
)

from .models import (
    DiscordEditSession,
    DiscordSentenceAudioPreview,
    EditSessionId,
    EditSessionKindError,
    SentencePreviewNotCurrentError,
    SentencePreviewGenerationInProgressError,
    SentencePreviewSaveInProgressError,
)
from .store import EditSessionStore


class SentenceAudioSessionService:
    """Own versioned sentence-audio previews in the shared session store."""

    def __init__(self, store: EditSessionStore) -> None:
        self.store = store

    def begin_generation(self, session_id: EditSessionId, *, revision: int | None = None) -> int:
        """Admit one provider operation before any awaited acknowledgement."""
        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_generation_idle(session)
            current = session.sentence_preview
            if current is not None and current.saving:
                raise SentencePreviewSaveInProgressError("Preview is being saved")
            if revision is not None:
                self._require(session, revision)
            claim = session.sentence_generation_revision + 1
            self.store.records[session_id] = replace(
                session, sentence_generation=claim, sentence_generation_revision=claim,
            )
            return claim

    def finish_generation(self, session_id: EditSessionId, claim: int, preview: SentenceAudioPreview) -> tuple[DiscordSentenceAudioPreview | None, DiscordSentenceAudioPreview]:
        """Publish only the generation still owned by this operation."""
        with self.store.transaction():
            session = self._edit_session(session_id)
            if session.sentence_generation != claim:
                raise SentencePreviewNotCurrentError("Preview generation is no longer current")
            self.store.records[session_id] = replace(session, sentence_generation=None)
            return self.set(session_id, preview)

    def cancel_generation(self, session_id: EditSessionId, claim: int) -> None:
        """Release this operation without changing the retained preview."""
        with self.store.transaction():
            session = self._edit_session(session_id)
            if session.sentence_generation == claim:
                self.store.records[session_id] = replace(session, sentence_generation=None)

    @staticmethod
    def _ensure_generation_idle(session: DiscordEditSession) -> None:
        if session.sentence_generation is not None:
            raise SentencePreviewGenerationInProgressError("Preview is being generated. Please wait.")

    def set(
        self,
        session_id: EditSessionId,
        preview: SentenceAudioPreview,
    ) -> tuple[DiscordSentenceAudioPreview | None, DiscordSentenceAudioPreview]:
        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_generation_idle(session)
            if (
                session.sentence_preview is not None
                and session.sentence_preview.saving
            ):
                raise SentencePreviewSaveInProgressError(
                    f"{session_id} sentence audio preview is being saved"
                )
            current = DiscordSentenceAudioPreview(
                revision=session.sentence_preview_revision + 1,
                preview=preview,
            )
            self.store.records[session_id] = replace(
                session,
                sentence_preview=current,
                sentence_preview_revision=current.revision,
            )
            return session.sentence_preview, current

    def get(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> DiscordSentenceAudioPreview:
        with self.store.transaction():
            return self._require(self._edit_session(session_id), revision)

    def replace(
        self,
        session_id: EditSessionId,
        revision: int,
        preview: SentenceAudioPreview,
    ) -> tuple[DiscordSentenceAudioPreview, DiscordSentenceAudioPreview]:
        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_generation_idle(session)
            previous = self._require(session, revision)
            current = DiscordSentenceAudioPreview(
                revision=session.sentence_preview_revision + 1,
                preview=preview,
            )
            self.store.records[session_id] = replace(
                session,
                sentence_preview=current,
                sentence_preview_revision=current.revision,
            )
            return previous, current

    def clear(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> SentenceAudioPreview:
        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_generation_idle(session)
            current = self._require(session, revision)
            self.store.records[session_id] = replace(
                session,
                sentence_preview=None,
                sentence_preview_revision=session.sentence_preview_revision + 1,
            )
            return current.preview

    def clear_if_current(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> SentenceAudioPreview | None:
        with self.store.transaction():
            session = self._edit_session(session_id)
            current = session.sentence_preview
            if current is None or current.revision != revision or current.saving or session.sentence_generation is not None:
                return None
            self.store.records[session_id] = replace(
                session,
                sentence_preview=None,
                sentence_preview_revision=session.sentence_preview_revision + 1,
            )
            return current.preview

    def begin_save(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> SentenceAudioPreview:
        with self.store.transaction():
            session = self._edit_session(session_id)
            self._ensure_generation_idle(session)
            current = self._require(session, revision)
            claimed = replace(current, saving=True)
            self.store.records[session_id] = replace(
                session,
                sentence_preview=claimed,
            )
            return claimed.preview

    def finish_save(self, session_id: EditSessionId, revision: int) -> None:
        with self.store.transaction():
            session = self._edit_session(session_id)
            current = self._require(session, revision, allow_saving=True)
            if not current.saving:
                raise EditSessionKindError(
                    f"{session_id} sentence audio preview is not being saved"
                )
            self.store.records[session_id] = replace(
                session,
                sentence_preview=None,
                sentence_preview_revision=session.sentence_preview_revision + 1,
            )

    def cancel_save(self, session_id: EditSessionId, revision: int) -> None:
        with self.store.transaction():
            session = self._edit_session(session_id)
            current = self._require(session, revision, allow_saving=True)
            if not current.saving:
                raise EditSessionKindError(
                    f"{session_id} sentence audio preview is not being saved"
                )
            self.store.records[session_id] = replace(
                session,
                sentence_preview=replace(current, saving=False),
            )

    def _edit_session(self, session_id: EditSessionId) -> DiscordEditSession:
        session = self.store.get_touched(session_id)
        if not isinstance(session, DiscordEditSession):
            raise EditSessionKindError(f"{session_id} is not an edit session")
        return session

    @staticmethod
    def _require(
        session: DiscordEditSession,
        revision: int,
        *,
        allow_saving: bool = False,
    ) -> DiscordSentenceAudioPreview:
        current = session.sentence_preview
        if current is None:
            raise SentencePreviewNotCurrentError(
                f"{session.session_id} has no sentence audio preview"
            )
        if current.revision != revision:
            raise SentencePreviewNotCurrentError(
                f"{session.session_id} sentence audio preview is stale"
            )
        if current.saving and not allow_saving:
            raise SentencePreviewSaveInProgressError(
                f"{session.session_id} sentence audio preview is being saved"
            )
        return current
