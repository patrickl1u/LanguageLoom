"""Row conversion for canonical study-target SQLite persistence."""

from __future__ import annotations

import sqlite3
from typing import cast

from anki_builder_app.study_profiles.models import ExampleDifficulty

from anki_builder_app.users.sqlite_rows import optional_int

from .models import StudyTarget


def target_from_row(row: sqlite3.Row) -> StudyTarget:
    return StudyTarget(
        target_id=str(row["target_id"]),
        app_user_id=optional_int(row["app_user_id"]),
        anki_account_id=str(row["anki_account_id"]),
        display_name=str(row["display_name"]),
        source_language=str(row["source_language"]),
        target_language=str(row["target_language"]),
        language_pack_id=str(row["language_pack_id"]),
        card_template_id=str(row["card_template_id"]),
        deck_name=str(row["deck_name"]),
        lookup_deck_name=str(row["lookup_deck_name"]),
        model_name=str(row["model_name"]),
        enabled=bool(row["enabled"]),
        default_for_language=bool(row["default_for_language"]),
        guild_id=optional_int(row["guild_id"]),
        channel_id=optional_int(row["channel_id"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        example_difficulty=cast(ExampleDifficulty, str(row["example_difficulty"])),
    )


def optional_int_text(value: int | None) -> str | None:
    return str(value) if value is not None else None
