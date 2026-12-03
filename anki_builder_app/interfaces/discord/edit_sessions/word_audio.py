"""Atomic word-audio preview transitions."""

from __future__ import annotations

from dataclasses import replace

from anki_builder_app.deck_content.workflows.editing.models import WordAudioPreview

from .models import (
    DiscordEditSession,
    DiscordWordAudioPreview,
    EditSessionId,
    EditSessionKindError,
    WordPreviewNotCurrentError,
    WordPreviewSaveInProgressError,
)
from .store import EditSessionStore


class WordAudioSessionService:
    """Own versioned word-audio previews in the shared session store."""

    def __init__(self, store: EditSessionStore) -> None:
        self.store = store

    def set(
        self,
        session_id: EditSessionId,
        preview: WordAudioPreview,
    ) -> tuple[DiscordWordAudioPreview | None, DiscordWordAudioPreview]:
        with self.store.transaction():
            session = self._edit_session(session_id)
            if session.word_preview is not None and session.word_preview.saving:
                raise WordPreviewSaveInProgressError(
                    f"{session_id} word audio preview is being saved"
                )
            current = DiscordWordAudioPreview(
                revision=session.word_preview_revision + 1,
                preview=preview,
            )
            self.store.records[session_id] = replace(
                session,
                word_preview=current,
                word_preview_revision=current.revision,
            )
            return session.word_preview, current

    def get(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> DiscordWordAudioPreview:
        with self.store.transaction():
            return self._require(self._edit_session(session_id), revision)

    def clear(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> WordAudioPreview:
        with self.store.transaction():
            session = self._edit_session(session_id)
            current = self._require(session, revision)
            self.store.records[session_id] = replace(
                session,
                word_preview=None,
                word_preview_revision=session.word_preview_revision + 1,
            )
            return current.preview

    def clear_if_current(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> WordAudioPreview | None:
        with self.store.transaction():
            session = self._edit_session(session_id)
            current = session.word_preview
            if current is None or current.revision != revision or current.saving:
                return None
            self.store.records[session_id] = replace(
                session,
                word_preview=None,
                word_preview_revision=session.word_preview_revision + 1,
            )
            return current.preview

    def begin_save(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> WordAudioPreview:
        with self.store.transaction():
            session = self._edit_session(session_id)
            current = self._require(session, revision)
            claimed = replace(current, saving=True)
            self.store.records[session_id] = replace(
                session,
                word_preview=claimed,
            )
            return claimed.preview

    def finish_save(self, session_id: EditSessionId, revision: int) -> None:
        with self.store.transaction():
            session = self._edit_session(session_id)
            current = self._require(session, revision, allow_saving=True)
            if not current.saving:
                raise EditSessionKindError(
                    f"{session_id} word audio preview is not being saved"
                )
            self.store.records[session_id] = replace(
                session,
                word_preview=None,
                word_preview_revision=session.word_preview_revision + 1,
            )

    def cancel_save(self, session_id: EditSessionId, revision: int) -> None:
        with self.store.transaction():
            session = self._edit_session(session_id)
            current = self._require(session, revision, allow_saving=True)
            if not current.saving:
                raise EditSessionKindError(
                    f"{session_id} word audio preview is not being saved"
                )
            self.store.records[session_id] = replace(
                session,
                word_preview=replace(current, saving=False),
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
    ) -> DiscordWordAudioPreview:
        current = session.word_preview
        if current is None:
            raise WordPreviewNotCurrentError(
                f"{session.session_id} has no word audio preview"
            )
        if current.revision != revision:
            raise WordPreviewNotCurrentError(
                f"{session.session_id} word audio preview is stale"
            )
        if current.saving and not allow_saving:
            raise WordPreviewSaveInProgressError(
                f"{session.session_id} word audio preview is being saved"
            )
        return current
