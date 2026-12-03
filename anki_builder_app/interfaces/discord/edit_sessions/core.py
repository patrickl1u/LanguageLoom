"""Core edit-session lifecycle."""

from __future__ import annotations

from collections.abc import Iterable

from anki_builder_app.deck_content.workflows.note_state import NoteEditState

from .models import (
    DiscordEditSession,
    EditSessionId,
    EditSessionKindError,
)
from .store import EditSessionStore


class EditSessionService:
    """Create, read, and discard core editable-note sessions."""

    def __init__(self, store: EditSessionStore) -> None:
        self.store = store

    def create(
        self,
        state: NoteEditState,
        *,
        user_id: int,
        guild_id: int | None,
    ) -> EditSessionId:
        now = self.store.clock()
        with self.store.transaction():
            self.store.prune(now)
            session_id = self.store.new_session_id()
            self.store.insert(
                DiscordEditSession(
                    session_id=session_id,
                    user_id=user_id,
                    guild_id=guild_id,
                    state=state,
                    created_at=now,
                    accessed_at=now,
                )
            )
            return session_id

    def create_many(
        self,
        states: Iterable[NoteEditState],
        *,
        user_id: int,
        guild_id: int | None,
    ) -> tuple[EditSessionId, ...]:
        return tuple(
            self.create(state, user_id=user_id, guild_id=guild_id)
            for state in states
        )

    def get(self, session_id: EditSessionId) -> DiscordEditSession:
        with self.store.transaction():
            session = self.store.get_touched(session_id)
            if not isinstance(session, DiscordEditSession):
                raise EditSessionKindError(
                    f"{session_id} is not an edit session"
                )
            return session

    def discard(self, session_id: EditSessionId) -> None:
        with self.store.transaction():
            self.store.records.pop(session_id, None)

    def __len__(self) -> int:
        return len(self.store)
