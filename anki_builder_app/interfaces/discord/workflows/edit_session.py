"""Repository-backed session access for Discord edit workflow controls."""

from __future__ import annotations

from collections.abc import Callable

from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.selective_add_models import (
    CardScheduleSummary,
    RebuildSelectionState,
    SelectiveAddPreview,
    SelectiveSenseSelection,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import (
    EditSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
)
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)


class EditSessionBound:
    """Resolve mutable edit state from an explicit repository by opaque id."""

    _session_id: EditSessionId
    _sessions: EditSessionService

    def _bind_edit_session(
        self,
        session_id: EditSessionId,
        sessions: EditSessionService,
    ) -> None:
        self._session_id = session_id
        self._sessions = sessions

    @property
    def session_id(self) -> EditSessionId:
        return self._session_id

    @property
    def sessions(self) -> EditSessionService:
        return self._sessions

    @property
    def state(self) -> NoteEditState:
        return self._sessions.get(self._session_id).state

    @property
    def user_id(self) -> int:
        return self._sessions.get(self._session_id).user_id

    @property
    def guild_id(self) -> int | None:
        return self._sessions.get(self._session_id).guild_id

class RebuildSessionBound(EditSessionBound):
    """Expose repository-backed split rebuild state to adapter controls."""

    _rebuild_sessions: RebuildSessionService

    def _bind_rebuild_session(
        self,
        session_id: EditSessionId,
        sessions: EditSessionService,
        rebuild_sessions: RebuildSessionService,
    ) -> None:
        self._bind_edit_session(session_id, sessions)
        self._rebuild_sessions = rebuild_sessions

    @property
    def rebuild(self) -> RebuildSelectionState:
        return self._rebuild_sessions.get_selection(self._session_id)

    @property
    def rebuild_selection(self) -> SelectiveSenseSelection:
        return self.rebuild.selection

    def update_rebuild_selection(
        self,
        transition: Callable[[SelectiveSenseSelection], SelectiveSenseSelection],
    ) -> SelectiveSenseSelection:
        return self._rebuild_sessions.update_selection(
            self._session_id,
            transition,
        )

    def navigate_rebuild_selection(
        self,
        transition: Callable[[SelectiveSenseSelection], SelectiveSenseSelection],
    ) -> SelectiveSenseSelection:
        """Change only presentation position while retaining provenance."""

        return self._rebuild_sessions.navigate_selection(
            self._session_id,
            transition,
        )

    @property
    def word(self) -> str:
        return self.rebuild.word

    @property
    def preview(self) -> SelectiveAddPreview:
        return self.rebuild_selection.preview

    @property
    def schedule_summary(self) -> CardScheduleSummary:
        return self.rebuild.schedule_summary
