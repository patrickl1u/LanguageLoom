"""Language resolution for study profiles."""

from __future__ import annotations

from .models import StudyProfile


_LANGUAGE_ALIASES = {
    "zh": "zh",
    "chinese": "zh",
    "cn": "zh",
    "ja": "ja",
    "japanese": "ja",
    "jp": "ja",
}


def effective_profile_language(profile: StudyProfile) -> str:
    """Return the canonical audio/card language for a study profile."""

    target = _canonical_language(profile.target_language)
    if target:
        return target
    pack_language = _canonical_language(profile.language_pack_id)
    if pack_language:
        return pack_language
    return profile.target_language.strip() or "zh"


def _canonical_language(value: str) -> str:
    return _LANGUAGE_ALIASES.get(value.strip().casefold(), "")
