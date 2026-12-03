"""Stable physical Anki profile names for canonical accounts."""

from __future__ import annotations

import secrets

IDLE_ANKI_PROFILE_NAME = "AnkiBuilderIdle"


def anki_profile_name_for_discord_user(discord_user_id: int) -> str:
    """Return the isolated Anki profile name for one Discord identity."""

    return f"AnkiBuilderUser-{int(discord_user_id)}"


def new_anki_account_profile_name(app_user_id: int) -> str:
    """Allocate a connection generation, never a shared or legacy directory."""

    if app_user_id <= 0:
        raise ValueError("Anki account profile requires an application user")
    return f"AnkiBuilderAccount-{app_user_id}-{secrets.token_hex(16)}"
