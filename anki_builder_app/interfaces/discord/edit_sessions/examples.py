"""Atomic example-picker transitions."""

from __future__ import annotations

from dataclasses import replace

from anki_builder_app.deck_content.workflows.edit_examples import EditExamplePicker

from .models import (
    DiscordEditExamplePicker,
    DiscordEditSession,
    EditSessionId,
    EditSessionKindError,
    ExamplePickerNotCurrentError,
)
from .store import EditSessionStore


class ExamplePickerSessionService:
    """Own versioned example pickers in the shared session store."""

    def __init__(self, store: EditSessionStore) -> None:
        self.store = store

    def set(
        self,
        session_id: EditSessionId,
        picker: EditExamplePicker,
    ) -> tuple[DiscordEditExamplePicker | None, DiscordEditExamplePicker]:
        with self.store.transaction():
            session = self._edit_session(session_id)
            current = DiscordEditExamplePicker(
                revision=session.example_picker_revision + 1,
                picker=picker,
            )
            self.store.records[session_id] = replace(
                session,
                example_picker=current,
                example_picker_revision=current.revision,
            )
            return session.example_picker, current

    def get(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> DiscordEditExamplePicker:
        with self.store.transaction():
            return self._require(
                self._edit_session(session_id),
                revision,
            )

    def replace(
        self,
        session_id: EditSessionId,
        revision: int,
        picker: EditExamplePicker,
    ) -> tuple[DiscordEditExamplePicker, DiscordEditExamplePicker]:
        with self.store.transaction():
            session = self._edit_session(session_id)
            previous = self._require(session, revision)
            current = DiscordEditExamplePicker(
                revision=session.example_picker_revision + 1,
                picker=picker,
            )
            self.store.records[session_id] = replace(
                session,
                example_picker=current,
                example_picker_revision=current.revision,
            )
            return previous, current

    def clear_if_current(
        self,
        session_id: EditSessionId,
        revision: int,
    ) -> EditExamplePicker | None:
        with self.store.transaction():
            session = self._edit_session(session_id)
            current = session.example_picker
            if current is None or current.revision != revision:
                return None
            self.store.records[session_id] = replace(
                session,
                example_picker=None,
                example_picker_revision=session.example_picker_revision + 1,
            )
            return current.picker

    def _edit_session(self, session_id: EditSessionId) -> DiscordEditSession:
        session = self.store.get_touched(session_id)
        if not isinstance(session, DiscordEditSession):
            raise EditSessionKindError(f"{session_id} is not an edit session")
        return session

    @staticmethod
    def _require(
        session: DiscordEditSession,
        revision: int,
    ) -> DiscordEditExamplePicker:
        current = session.example_picker
        if current is None:
            raise ExamplePickerNotCurrentError(
                f"{session.session_id} has no edit example picker"
            )
        if current.revision != revision:
            raise ExamplePickerNotCurrentError(
                f"{session.session_id} edit example picker is stale"
            )
        return current
