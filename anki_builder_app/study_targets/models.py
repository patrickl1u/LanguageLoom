"""Canonical study-target persistence models."""

from __future__ import annotations

from dataclasses import dataclass
from anki_builder_app.study_profiles.models import ExampleDifficulty


@dataclass(frozen=True)
class StudyTarget:
    """One concrete language, deck, note-model, and routing target."""

    target_id: str
    app_user_id: int | None
    anki_account_id: str
    display_name: str
    source_language: str
    target_language: str
    language_pack_id: str
    card_template_id: str
    deck_name: str
    lookup_deck_name: str
    model_name: str
    enabled: bool
    default_for_language: bool
    guild_id: int | None
    channel_id: int | None
    created_at: str
    updated_at: str
    example_difficulty: ExampleDifficulty = "advanced"
