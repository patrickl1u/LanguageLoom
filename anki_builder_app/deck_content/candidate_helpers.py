"""Pure helpers for building and updating card candidates."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

from .models import MediaAsset

TAG_SOURCE_DISCORD = "source::discord"
TAG_INGEST_AUTO = "ingest::auto"
TAG_POS_PREFIX = "pos::"
TAG_DISCORD_USER_PREFIX = "discord_user::"
TAG_DISCORD_GUILD_PREFIX = "discord_guild::"
TAG_DATE_FORMAT = "date::%Y-%m-%d"
TAG_HAS_ALT_FORMS = "has-alt-forms"
TAG_HAS_SENTENCE_AUDIO = "has-sentence-audio"
UNSPECIFIED_TAG_VALUE = "unspecified"
ALT_FORMS_SEPARATOR = "  /  "

TAG_BASE = [TAG_SOURCE_DISCORD, TAG_INGEST_AUTO]


def parse_terms(raw: str) -> list[str]:
    """Return unique non-empty terms split by line breaks."""
    terms: list[str] = []
    seen: set[str] = set()
    for chunk in raw.splitlines():
        term = chunk.strip()
        if not term or term in seen:
            continue
        seen.add(term)
        terms.append(term)
    return terms


def parse_term_batch(raw: str, max_terms: int) -> list[str]:
    """Return a validated line-delimited term batch."""

    if max_terms < 1:
        raise ValueError("max terms must be positive")
    terms = parse_terms(raw)
    if not terms:
        raise ValueError("no terms found; enter one term or phrase per line")
    if len(terms) > max_terms:
        raise ValueError(f"too many terms; max per command is {max_terms}")
    return terms


def slugify_tag(value: str) -> str:
    """Return a Discord/Anki-safe tag fragment for free-form text."""
    tag = value.strip().lower()
    tag = re.sub(r"[^a-z0-9]+", "_", tag)
    return tag.strip("_") or UNSPECIFIED_TAG_VALUE


def today_tag() -> str:
    """Return the UTC date tag used on auto-ingested Discord notes."""
    return datetime.now(timezone.utc).strftime(TAG_DATE_FORMAT)


def build_tags(pos_label: str, user_id: int, guild_id: int | None) -> list[str]:
    """Return standard Discord ingestion tags for a generated note."""
    tags = list(TAG_BASE)
    tags.append(f"{TAG_POS_PREFIX}{slugify_tag(pos_label or UNSPECIFIED_TAG_VALUE)}")
    tags.append(f"{TAG_DISCORD_USER_PREFIX}{user_id}")
    if guild_id is not None:
        tags.append(f"{TAG_DISCORD_GUILD_PREFIX}{guild_id}")
    tags.append(today_tag())
    return tags


def prepare_media_assets(
    audio_path: str,
    sentence_audio_path: str,
    image_path: str,
) -> list[MediaAsset]:
    """Return media assets for existing generated audio and image paths."""
    assets: list[MediaAsset] = []
    for raw_path in (audio_path, sentence_audio_path, image_path):
        if not raw_path:
            continue
        path = Path(raw_path)
        if path.exists():
            assets.append(MediaAsset(filename=path.name, path=path))
    return assets


def split_alt_forms(value: str) -> list[str]:
    """Return non-empty alternate forms from an Anki AltForms field value."""
    return [form for form in value.split(ALT_FORMS_SEPARATOR) if form]


def join_alt_forms(forms: list[str]) -> str:
    """Return an Anki AltForms field value from alternate form strings."""
    return ALT_FORMS_SEPARATOR.join(forms)


def merge_unique_forms(existing: list[str], new_forms: list[str]) -> list[str]:
    """Return existing forms plus unseen new forms while preserving order."""
    return existing + [form for form in new_forms if form not in existing]
