"""Lossless translation embeds shared by public and private Discord entry points."""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Protocol

from anki_builder_app.content.translation import TranslationResult
from anki_builder_app.content.translation.models import ReadingAnnotation

from .budget import MAX_EMBED_DESCRIPTION
from .models import DiscordEmbedSpec, DiscordMessagePayload


class TranslationDisplay(Protocol):
    def text(self, value: str) -> str: ...


def _text_units(text: str) -> list[str]:
    # Keep links and their destinations together whenever they fit on a page.
    pieces = re.findall(r"\[[^\]\n]*\]\([^\)\n]*\)|https?://[^\s]+|[\s\S]", text)
    return [unit for piece in pieces for unit in ([piece] if len(piece) <= MAX_EMBED_DESCRIPTION else list(piece))]


def _reading_units(annotations: tuple[ReadingAnnotation, ...]) -> list[str]:
    units: list[str] = []
    for part in annotations:
        if not part.reading:
            units.extend(_text_units(part.text))
            continue
        annotated = f"{part.text}（{part.reading}）"
        units.extend([annotated] if len(annotated) <= MAX_EMBED_DESCRIPTION else _text_units(part.text + "\nReading: " + part.reading))
    return units


def _pages(units: Iterable[str]) -> list[str]:
    pages: list[str] = []
    current = ""
    for unit in units:
        if len(current) + len(unit) > MAX_EMBED_DESCRIPTION:
            pages.append(current)
            current = ""
        current += unit
    if current:
        pages.append(current)
    return pages


def translation_payloads(
    result: TranslationResult,
    display: TranslationDisplay,
    *,
    corrected: bool = False,
) -> tuple[DiscordMessagePayload, ...]:
    """Format before budgeting; pagination preserves every displayed character."""
    reading = result.reading
    units: list[str] = []
    if not reading.annotations:
        displayed, translated = display.text(reading.display), display.text(result.translated_text)
        if displayed.strip() and "".join(displayed.split()) != "".join(translated.split()):
            units.extend(_text_units(displayed + "\n\n"))
        units.extend(_text_units(translated))
    else:
        units.extend(_reading_units(reading.annotations))
        if reading.romanization:
            units.extend(_text_units(f"\n{reading.romanization_label}: " + reading.romanization))
        if result.source_language.code == result.study_language.code:
            units.extend(_text_units("\n\n" + result.translated_text))
    suggestion = reading.suggestion
    if suggestion is not None:
        units.extend(_text_units(f"\n\n{suggestion.label}: **{suggestion.corrected_form}**\n"))
        units.extend(_reading_units(suggestion.annotations))
        if suggestion.romanization:
            units.extend(_text_units(f"\n{reading.romanization_label}: " + suggestion.romanization))
        units.extend(_text_units(
            f"\n\nChoose **Use {suggestion.corrected_form}** for a private corrected translation. "
            "This does not add a card."
        ))
    elif reading.notice:
        units.extend(_text_units("\n\n" + reading.notice))
    descriptions = _pages(units)
    footer = f"{result.study_language.name} · {result.source_language.name} → {result.target_language.name}"
    if corrected:
        footer += " · Confirmed spelling"
    return tuple(
        DiscordMessagePayload(embeds=(DiscordEmbedSpec(
            description=description, color=0x5865F2,
            footer=footer + (f" · {index + 1}/{len(descriptions)}" if len(descriptions) > 1 else ""),
        ),))
        for index, description in enumerate(descriptions)
    )
