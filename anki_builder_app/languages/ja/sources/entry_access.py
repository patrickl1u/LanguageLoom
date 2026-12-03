"""Japanese dictionary-entry normalization helpers."""

from __future__ import annotations

import urllib.parse
from typing import Any

from anki_builder_app.languages import DictionarySenseData, PronunciationOption
from anki_builder_app.languages.ja.sources.labels import (
    SOURCE_JMDICT,
    SOURCE_KAIKKI,
    SOURCE_LEXICON,
)
from anki_builder_app.languages.ja.analysis.text import (
    clean_form,
    clean_gloss,
    clean_kana,
    display_pos,
    is_kana,
    slug,
    unique,
)


def entry_with_source(entry: dict[str, Any], source: str) -> dict[str, Any]:
    copied = dict(entry)
    copied["_source"] = source
    return copied


def content_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    content = [
        entry
        for entry in entries
        if str(entry.get("pos") or "").casefold() not in {"character", "soft-redirect"}
    ]
    return content or entries


def entry_source(entry: dict[str, Any]) -> str:
    return str(entry.get("_source") or (SOURCE_KAIKKI if entry.get("lang_code") == "ja" else SOURCE_LEXICON))


def entry_word(entry: dict[str, Any]) -> str:
    return str(entry.get("_display_word") or entry.get("expression") or entry.get("word") or "").strip()


def entry_kana(entry: dict[str, Any]) -> str:
    direct = str(entry.get("kana") or "").strip()
    if is_kana(direct):
        return direct
    word = str(entry.get("word") or "").strip()
    if is_kana(word):
        return word
    for template in entry.get("head_templates") or []:
        args = template.get("args") if isinstance(template, dict) else {}
        if not isinstance(args, dict):
            continue
        for key in ("1", "kana", "hira", "hhira"):
            candidate = clean_kana(str(args.get(key) or ""))
            if is_kana(candidate):
                return candidate
    for form in entry.get("forms") or []:
        if not isinstance(form, dict):
            continue
        tags = {str(tag) for tag in form.get("tags") or []}
        if "canonical" not in tags:
            continue
        candidate = ruby_reading(form.get("ruby"))
        if candidate:
            return candidate
    for sound in entry.get("sounds") or []:
        if not isinstance(sound, dict):
            continue
        candidate = clean_kana(str(sound.get("other") or ""))
        if is_kana(candidate):
            return candidate
    return ""


def entry_pronunciation_options(
    entry: dict[str, Any],
) -> tuple[PronunciationOption, ...]:
    """Return normalized reading choices retained by the source adapter."""

    options = tuple(
        option
        for option in entry.get("_pronunciation_options") or ()
        if isinstance(option, PronunciationOption)
    )
    if options:
        return options
    kana = entry_kana(entry)
    return (PronunciationOption(kana),) if kana else ()


def entry_sense_data(entry: dict[str, Any]) -> tuple[DictionarySenseData, ...]:
    """Return source-owned definition-to-reading associations."""

    return tuple(
        sense
        for sense in entry.get("_sense_data") or ()
        if isinstance(sense, DictionarySenseData)
    )


def entry_alt_forms(entry: dict[str, Any], primary: str, secondary: str) -> list[str]:
    values: list[str] = [secondary]
    values.extend(str(value) for value in entry.get("alt_forms", []) if value)
    if is_suru_verb(entry) and primary:
        values.append(f"{primary}する")
        if secondary:
            values.append(f"{secondary}する")
    for form in entry.get("forms") or []:
        if not isinstance(form, dict):
            continue
        tags = {str(tag) for tag in form.get("tags") or []}
        if "romanization" in tags or form.get("source") == "conjugation":
            continue
        if not ({"alternative", "kanji", "hiragana"} & tags):
            continue
        value = clean_form(str(form.get("form") or ""))
        if value:
            values.append(value)
    return unique(value for value in values if value and value != primary)[:8]


def entry_pos_label(entry: dict[str, Any]) -> str:
    raw = str(entry.get("pos") or entry.get("pos_key") or "")
    if entry_source(entry) == SOURCE_JMDICT:
        return raw or "Unspecified"
    return display_pos(raw)


def entry_pos_key(entry: dict[str, Any]) -> str:
    pos_key = str(entry.get("pos_key") or "").strip()
    if pos_key:
        return pos_key
    base = slug(str(entry.get("pos") or ""))
    etymology = str(entry.get("etymology_number") or "").strip()
    if etymology:
        return f"{base}_{slug(etymology)}"
    return base


def entry_definitions(entry: dict[str, Any]) -> list[str]:
    direct = [str(value).strip() for value in entry.get("definitions", []) if str(value).strip()]
    if direct:
        return unique(direct)
    definitions: list[str] = []
    for sense in entry.get("senses") or []:
        if not isinstance(sense, dict):
            continue
        for gloss in sense.get("glosses") or sense.get("raw_glosses") or []:
            cleaned = clean_gloss(str(gloss))
            if cleaned:
                definitions.append(cleaned)
    return unique(definitions)[:8]


def entry_example(entry: dict[str, Any]) -> tuple[str, str]:
    direct = str(entry.get("example") or "").strip()
    if direct:
        return direct, str(entry.get("translation") or "")
    for sense in entry.get("senses") or []:
        if not isinstance(sense, dict):
            continue
        for example in sense.get("examples") or []:
            if not isinstance(example, dict):
                continue
            if str(example.get("type") or "") == "quotation":
                continue
            text = str(example.get("text") or "").strip()
            if not text:
                continue
            translation = str(example.get("translation") or example.get("english") or "").strip()
            return text, translation
    return "", ""


def entry_definition_source(entry: dict[str, Any]) -> str:
    source = entry_source(entry)
    if source in {SOURCE_JMDICT, SOURCE_KAIKKI}:
        return source
    return SOURCE_LEXICON


def entry_example_source(entry: dict[str, Any]) -> str:
    source = entry_source(entry)
    if source in {SOURCE_JMDICT, SOURCE_KAIKKI}:
        return source
    return SOURCE_LEXICON


def entry_source_url(entry: dict[str, Any], term: str) -> str:
    if entry_source(entry) == SOURCE_JMDICT:
        return str(entry.get("source_url") or "")
    if entry_source(entry) != SOURCE_KAIKKI:
        return ""
    return _kaikki_html_url(term or entry_word(entry))


def ruby_reading(value: Any) -> str:
    if not isinstance(value, list):
        return ""
    pieces = []
    for item in value:
        if isinstance(item, list) and len(item) >= 2:
            pieces.append(str(item[1]))
    candidate = clean_kana("".join(pieces))
    return candidate if is_kana(candidate) else ""


def is_suru_verb(entry: dict[str, Any]) -> bool:
    pos = str(entry.get("pos") or "").casefold()
    if "suru verb" in pos:
        return True
    if pos != "verb":
        return False
    for sense in entry.get("senses") or []:
        if isinstance(sense, dict) and "suru" in {str(tag) for tag in sense.get("tags") or []}:
            return True
    for template in entry.get("head_templates") or []:
        if isinstance(template, dict) and "suru" in str(template.get("name") or ""):
            return True
    return False


def _kaikki_html_url(term: str) -> str:
    query = urllib.parse.quote(term, safe="")
    first = urllib.parse.quote(term[:1], safe="")
    first_two = urllib.parse.quote(term[:2] if len(term) >= 2 else term[:1], safe="")
    return f"https://kaikki.org/dictionary/Japanese/meaning/{first}/{first_two}/{query}.html"
