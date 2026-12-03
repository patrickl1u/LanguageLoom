"""Shared web presentation for editable Anki note fields and media."""

from __future__ import annotations

import re

from anki_builder_app.deck_content.templates import CardTemplate

from .media_tokens import WebMediaTokenRepository

_SOUND_TAG_RE = re.compile(r"\[sound:([^\]\r\n]+)\]")


def audio_previews(
    fields: dict[str, str],
    template: CardTemplate,
    profile_id: str,
    media_tokens: WebMediaTokenRepository,
) -> list[dict[str, str]]:
    """Build playable word and sentence audio rows for a rendered note."""

    previews: list[dict[str, str]] = []
    for label, field_name in (
        ("Word", template.word_audio_field),
        ("Sentence", template.sentence_audio_field),
    ):
        if not field_name:
            continue
        filename = first_sound_filename(fields.get(field_name, ""))
        if not filename:
            continue
        token = media_tokens.register_anki(profile_id, filename)
        previews.append(
            {
                "label": label,
                "field_name": field_name,
                "filename": filename,
                "url": f"/anki-media/{token}",
            }
        )
    return previews


def first_sound_filename(value: str) -> str:
    """Return the first filename referenced by an Anki sound tag."""

    match = _SOUND_TAG_RE.search(value)
    if not match:
        return ""
    return match.group(1).strip()
