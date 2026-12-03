"""Configured defaults for study-profile workflows."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from anki_builder_app.configuration.runtime import BotConfig

from .models import (
    DEFAULT_CARD_TEMPLATE_ID as _DEFAULT_CARD_TEMPLATE_ID,
    DEFAULT_LANGUAGE_PACK_ID as _DEFAULT_LANGUAGE_PACK_ID,
    DEFAULT_STUDY_PROFILE_ID as _DEFAULT_STUDY_PROFILE_ID,
    StudyProfile as _StudyProfile,
)


def default_study_profile(config: BotConfig) -> _StudyProfile:
    """Return the configured default Chinese study profile."""

    return _StudyProfile(
        profile_id=_DEFAULT_STUDY_PROFILE_ID,
        display_name="Default Chinese",
        anki_runtime_id=config.anki_runtime_id,
        deck_name=config.anki_deck_name,
        model_name=config.anki_model_name,
        lookup_deck_name=config.anki_lookup_deck_name,
        source_language="en",
        target_language="zh",
        language_pack_id=_DEFAULT_LANGUAGE_PACK_ID,
        card_template_id=_DEFAULT_CARD_TEMPLATE_ID,
        is_default=True,
    )
