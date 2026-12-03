"""Deterministic fixtures shared across test owners."""

from __future__ import annotations

from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveExampleCandidate,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.workflows.edit_cards import EditCardView
from anki_builder_app.interfaces.discord.workflows.rebuild_split.navigation import (
    DefaultRebuildSplitNavigator,
)
from tests.helpers.discord_callbacks import FakeDiscordMessage
from tests.helpers.edit_card_views import _runtime_provider


def _candidate(option_id: str, text: str = "example") -> SelectiveExampleCandidate:
    return SelectiveExampleCandidate(
        option_id=f"{option_id}:candidate",
        text=text,
        translation="",
        source_label="Corpus",
        source_filter="general",
        example_source="corpus",
        example_flag="GEN",
    )


def _navigator(
    session_id,
    sessions,
    runtime,
    *,
    edit_message=None,
) -> DefaultRebuildSplitNavigator:
    return DefaultRebuildSplitNavigator(
        session_id,
        edit_message or FakeDiscordMessage(),
        sessions=sessions,
        rebuild_sessions=RebuildSessionService(sessions.store),
        callback_scope=_runtime_provider(runtime, sessions),
        presenter=DiscordMessagePresenter(),
        view_factory=EditCardView,
    )
