"""POS bundle construction and definition rendering for generated cards."""

from __future__ import annotations

import html
import re

from anki_builder_app.content.dictionaries import entries
from anki_builder_app.content.dictionaries.kaikki import kaikki_html_url
from anki_builder_app.languages.packs import (
    DictionaryBundle,
    DictionarySenseData,
)


def build_bundles(
    entry_rows: list[dict],
    term: str,
    trad: str,
    simp: str,
    matched_term: str,
) -> list[DictionaryBundle]:
    """Return grouped POS/etymology bundles for dictionary entries."""
    variants = list(
        dict.fromkeys(
            value
            for value in (term, trad, simp, matched_term)
            if value
        )
    )
    grouped: dict[tuple[str, int], dict] = {}
    for entry in entries.sort_entries(entry_rows):
        if entries.entry_is_redirectish(entry):
            continue
        pos_key = entries.normalize_pos_key(entry.get("pos"))
        etym_num = coerce_etymology_number(entry.get("etymology_number", 0))
        bundle_key = (pos_key, etym_num)
        bucket = grouped.setdefault(
            bundle_key,
            {
                "pos_key": pos_key,
                "pos": entries.display_pos(entry.get("pos")),
                "etym_num": etym_num,
                "entries": [],
            },
        )
        bucket["entries"].append(entry)

    bundles: list[DictionaryBundle] = []
    for bucket in grouped.values():
        bucket_entries = bucket["entries"]
        etym_num = bucket["etym_num"]
        sense_by_definition: dict[str, DictionarySenseData] = {}
        for entry in bucket_entries:
            for sense in entries.extract_sense_data(entry):
                key = sense.definition.casefold()
                existing = sense_by_definition.get(key)
                sense_by_definition[key] = DictionarySenseData(
                    definition=existing.definition if existing else sense.definition,
                    pronunciation_options=entries.merge_mandarin_pronunciation_options(
                        existing.pronunciation_options if existing else (),
                        sense.pronunciation_options,
                    ),
                )

        example = ""
        for entry in bucket_entries:
            texts = entries.example_texts_from_entry(entry)
            if texts:
                example = crop_example(texts[0], variants)
                break

        pinyins: list[str] = []
        seen_pinyins: set[str] = set()
        for entry in bucket_entries:
            if not entries.entry_has_mandarin_relevant_sense(entry):
                continue
            for value in entries.entry_pinyins(entry):
                if value not in seen_pinyins:
                    seen_pinyins.add(value)
                    pinyins.append(value)
        if pinyins:
            pinyin_index = max(0, etym_num - 1)
            pinyin = pinyins[pinyin_index] if pinyin_index < len(pinyins) else pinyins[0]
        else:
            pinyin = extract_bundle_pinyin(bucket_entries, trad or term)

        senses = tuple(sense_by_definition.values())
        pronunciation_options = entries.merge_mandarin_pronunciation_options(
            *(sense.pronunciation_options for sense in senses)
        )
        default_option = next(
            (option for option in pronunciation_options if option.value.casefold() == pinyin.casefold()),
            entries.mandarin_pronunciation_option(pinyin) if pinyin else None,
        )
        if not pronunciation_options and default_option is not None:
            pronunciation_options = (default_option,)
        if default_option is not None:
            senses = tuple(
                sense
                if sense.pronunciation_options
                else DictionarySenseData(sense.definition, (default_option,))
                for sense in senses
            )
        definitions = tuple(sense.definition for sense in senses)

        bundles.append(
            DictionaryBundle(
                part_of_speech_key=bucket["pos_key"],
                part_of_speech_label=bucket["pos"],
                definitions=definitions,
                example_text=example,
                pronunciation=pinyin,
                source_url=kaikki_html_url(matched_term),
                senses=senses,
                pronunciation_options=pronunciation_options,
                entries=tuple(bucket_entries),
                etymology_number=etym_num,
            )
        )
    bundles.sort(
        key=lambda bundle: (
            not bundle.definitions,
            not bundle.example_text,
            bundle.part_of_speech_label or "",
        )
    )
    return bundles


def extract_bundle_pinyin(entry_rows: list[dict], trad: str) -> str:
    """Return the first Mandarin pinyin in a bundle, or generated pinyin."""
    for entry in entry_rows:
        value = entries.entry_pinyin(entry)
        if value:
            return value
    from anki_builder_app.languages.chinese import pinyin as chinese_pinyin

    return chinese_pinyin.joined_lazy_tone_pinyin(trad)


def crop_example(text: str, variants: list[str], radius: int = 12) -> str:
    """Return a short example fragment centered around the term when possible."""
    for variant in variants:
        if not variant:
            continue
        index = text.find(variant)
        if index != -1:
            start = max(0, index - radius)
            end = min(len(text), index + len(variant) + radius)
            return ("..." if start > 0 else "") + text[start:end] + ("..." if end < len(text) else "")
    return text[:36] + ("..." if len(text) > 36 else "")


def coerce_etymology_number(value: object) -> int:
    """Return a safe integer etymology number from Kaikki metadata."""
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, str):
        match = re.search(r"\d+", value)
        if match:
            return int(match.group(0))
    return 0


def render_definitions(definitions: list[str]) -> str:
    """Return numbered HTML definitions for an Anki field."""
    if not definitions:
        return ""
    return "<br>".join(f"{index}. {html.escape(definition)}" for index, definition in enumerate(definitions, start=1))
