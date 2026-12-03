"""Stable identifiers for browser-managed study profiles."""

from __future__ import annotations

import re


def build_profile_id(user_id: int, display_name: str, deck_name: str) -> str:
    base = slug_identifier(display_name or deck_name) or "profile"
    return f"web-{int(user_id)}-{base}"


def default_language_profile_id(user_id: int, language_pack_id: str) -> str:
    suffix = slug_identifier(language_pack_id) or "language"
    return f"web-{int(user_id)}-{suffix}"


def remap_imported_profile_id(
    *,
    user_id: int,
    source_user_id: int,
    source_profile_id: str,
    language_pack_id: str,
) -> str:
    source_id = source_profile_id.strip()
    if int(user_id) == int(source_user_id) and source_id:
        return source_id
    source_prefix = f"web-{int(source_user_id)}-"
    if source_id.startswith(source_prefix):
        suffix = source_id.removeprefix(source_prefix)
    else:
        suffix = slug_identifier(source_id)
    resolved_suffix = suffix or slug_identifier(language_pack_id) or "language"
    return f"web-{int(user_id)}-{resolved_suffix}"


def slug_identifier(value: str) -> str:
    return re.sub(r"[^a-z0-9_.-]+", "-", value.strip().casefold()).strip("-._")
