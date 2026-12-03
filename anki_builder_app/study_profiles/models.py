"""Study-profile domain models."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ExampleDifficulty = Literal["beginner", "advanced"]


DEFAULT_STUDY_PROFILE_ID = "default-chinese"
DEFAULT_LANGUAGE_PACK_ID = "chinese"
DEFAULT_CARD_TEMPLATE_ID = "chinese-vocab-v1"


@dataclass(frozen=True)
class StudyProfile:
    """Runtime profile that selects Anki, language, and card-template behavior."""

    profile_id: str
    display_name: str
    anki_runtime_id: str
    deck_name: str
    model_name: str
    lookup_deck_name: str = ""
    source_language: str = "en"
    target_language: str = "zh"
    language_pack_id: str = DEFAULT_LANGUAGE_PACK_ID
    card_template_id: str = DEFAULT_CARD_TEMPLATE_ID
    owner_user_id: int | None = None
    guild_id: int | None = None
    channel_id: int | None = None
    is_default: bool = False
    example_difficulty: ExampleDifficulty = "advanced"

    @property
    def resolved_lookup_deck_name(self) -> str:
        """Return the deck scope used for existing-note lookup."""

        return self.lookup_deck_name or self.deck_name


@dataclass(frozen=True)
class StudyProfileContext:
    """Request metadata used to resolve the active study profile."""

    user_id: int | None = None
    guild_id: int | None = None
    channel_id: int | None = None
    profile_id: str | None = None
