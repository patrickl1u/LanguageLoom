"""Explicit composition helpers for Discord edit-session tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from uuid import uuid4

from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.examples import (
    ExamplePickerSessionService,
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


@dataclass(frozen=True)
class EditSessionServices:
    """Real session capabilities sharing one process-local store."""

    store: EditSessionStore
    core: EditSessionService
    selective_add: SelectiveAddSessionService
    rebuild: RebuildSessionService
    examples: ExamplePickerSessionService
    word_audio: WordAudioSessionService
    sentence_audio: SentenceAudioSessionService


def build_edit_session_services(
    *,
    retention_seconds: float = 86_400,
    max_sessions: int = 4_096,
    clock: Callable[[], float] = monotonic,
    id_factory: Callable[[], str] = lambda: uuid4().hex,
) -> EditSessionServices:
    """Construct the complete real session service graph for one test."""

    store = EditSessionStore(
        retention_seconds=retention_seconds,
        max_sessions=max_sessions,
        clock=clock,
        id_factory=id_factory,
    )
    return EditSessionServices(
        store=store,
        core=EditSessionService(store),
        selective_add=SelectiveAddSessionService(store),
        rebuild=RebuildSessionService(store),
        examples=ExamplePickerSessionService(store),
        word_audio=WordAudioSessionService(store),
        sentence_audio=SentenceAudioSessionService(store),
    )
