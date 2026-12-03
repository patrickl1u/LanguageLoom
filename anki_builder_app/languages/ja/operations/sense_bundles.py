"""Japanese POS/sense bundle construction."""

from __future__ import annotations

from typing import Any

from anki_builder_app.languages.ja.analysis import morphology
from anki_builder_app.languages.ja.analysis.text import slug
from anki_builder_app.languages.ja.sources.entry_access import (
    content_entries,
    entry_definitions,
    entry_example,
    entry_kana,
    entry_pos_key,
    entry_pos_label,
    entry_pronunciation_options,
    entry_sense_data,
    entry_source_url,
    entry_word,
)
from anki_builder_app.languages.packs import DictionaryBundle


def build_sense_bundles(
    entries: list[dict[str, Any]],
    term: str,
    primary: str,
    secondary: str,
    matched_term: str,
) -> list[DictionaryBundle]:
    """Return current-branch dictionary bundles for Japanese entries."""

    del term
    bundles: list[DictionaryBundle] = []
    for entry in content_entries(entries):
        expression = entry_word(entry) or primary
        if not expression:
            continue
        # A generated bundle inherits the workflow's canonical headword.
        # English-gloss searches may also return unrelated Japanese synonyms.
        if primary and expression != primary:
            continue
        example, translation = entry_example(entry)
        pronunciation_options = entry_pronunciation_options(entry)
        senses = entry_sense_data(entry)
        bundles.append(
            DictionaryBundle(
                part_of_speech_key=entry_pos_key(entry),
                part_of_speech_label=entry_pos_label(entry),
                definitions=(
                    tuple(sense.definition for sense in senses)
                    if senses
                    else tuple(entry_definitions(entry))
                ),
                example_text=example,
                pronunciation=entry_kana(entry) or secondary or "",
                source_url=entry_source_url(entry, matched_term or primary),
                entries=(entry,),
                senses=senses,
                pronunciation_options=pronunciation_options,
                example_translation=translation,
            )
        )
    return bundles


def fallback_definitions(primary: str, secondary: str, term: str) -> tuple[list[str], str]:
    """Return fallback definitions and reading."""

    del secondary
    return [], morphology.reading_for_text(primary or term)


def fallback_bundle(
    definitions: list[str],
    reading: str,
    primary: str,
    term: str,
    pos: str = "",
) -> DictionaryBundle:
    """Return one fallback dictionary bundle."""

    part_of_speech_label = pos or morphology.pos_label_for_text(primary or term)
    return DictionaryBundle(
        part_of_speech_key=slug(part_of_speech_label),
        part_of_speech_label=part_of_speech_label,
        definitions=tuple(definitions),
        example_text="",
        pronunciation=normalize_reading(reading, primary or term),
        source_url="",
        entries=(),
    )


def normalize_reading(reading: str, primary: str) -> str:
    """Return the display reading for a Japanese term."""

    return reading.strip() or morphology.reading_for_text(primary)
