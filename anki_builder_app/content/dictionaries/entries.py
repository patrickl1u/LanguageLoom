"""Pure helpers for Kaikki/Wiktionary entry normalization."""

from __future__ import annotations

import html
import re
import unicodedata
from typing import Literal

from anki_builder_app.languages.packs import (
    DictionaryMatchKind,
    DictionarySuggestionReason,
    DictionarySenseData,
    PronunciationOption,
    PronunciationProvenance,
    merge_pronunciation_options,
)

MandarinPronunciationRegister = Literal[
    "putonghua",
    "guoyu",
    "mainland-variant",
    "taiwan-variant",
    "standard",
]

CANONICAL_SCRIPT_TAGS = {"Traditional-Chinese", "Simplified-Chinese"}
_ALT_FORM_GLOSS_RE = re.compile(r"alternative form of", re.IGNORECASE)
_ALT_FORM_RE = re.compile(r"alternative form of\s+([^\s/（(]+)", re.IGNORECASE)
_DIALECT_LABEL_RE = re.compile(r"^\(([^)]+)\)\s+alternative form of", re.IGNORECASE)
_KEEP_DIALECTS = {"putonghua", "guoyu"}
_PRONUNCIATION_ANNOTATION_RE = re.compile(r"\s*[\(（]([^()（）]*)[\)）]\s*$")
_PRONUNCIATION_ANNOTATION_MARKER_RE = re.compile(
    r"[0-9⁰¹²³⁴⁵₀₁₂₃₄₅]|\b(?:ipa|phonetic|tone)\b",
    re.IGNORECASE,
)
_REGISTER_ORDER: tuple[MandarinPronunciationRegister, ...] = (
    "putonghua",
    "guoyu",
    "mainland-variant",
    "taiwan-variant",
    "standard",
)
_REGISTER_PROVENANCE = {
    "putonghua": PronunciationProvenance(
        "register",
        "putonghua",
        "Putonghua",
        "Putonghua (Mainland standard)",
    ),
    "guoyu": PronunciationProvenance(
        "register",
        "guoyu",
        "Guoyu",
        "Guoyu (Taiwan standard)",
    ),
    "mainland-variant": PronunciationProvenance(
        "register",
        "mainland-variant",
        "Mainland Variant",
        "Mainland variant",
    ),
    "taiwan-variant": PronunciationProvenance(
        "register",
        "taiwan-variant",
        "Taiwan Variant",
        "Taiwan variant",
    ),
    "standard": PronunciationProvenance(
        "register",
        "standard",
        "Standard",
        "Standard Mandarin",
    ),
}
_MANDARIN_SCOPE_MARKERS = (
    "mandarin",
    "standard chinese",
    "putonghua",
    "guoyu",
)
_NON_MANDARIN_SCOPE_MARKERS = (
    "cantonese",
    "eastern min",
    "gan",
    "hakka",
    "hokkien",
    "huizhou",
    "jin",
    "min bei",
    "min dong",
    "min nan",
    "puxian",
    "southern pinghua",
    "teochew",
    "waxiang",
    "wu",
    "xiang",
    "zhongshan",
)


def normalize_pos_key(pos: str | None) -> str:
    """Return a stable lowercase POS key."""
    if not pos:
        return ""
    return re.sub(r"[\s_]+", "-", str(pos).strip().lower())


def display_pos(pos: str | None) -> str:
    """Return title-cased display text for a POS label."""
    key = normalize_pos_key(pos)
    if not key:
        return ""
    words = key.replace("-", " ").split()
    return " ".join(word.upper() if len(word) <= 2 and word.isalpha() else word.capitalize() for word in words)


def sense_glosses(sense: dict) -> list[str]:
    """Return cleaned gloss strings from a Wiktionary sense."""
    glosses = sense.get("raw_glosses") or sense.get("glosses") or []
    return [str(value).strip() for value in ([glosses] if isinstance(glosses, str) else glosses) if str(value).strip()]


def normalize_pronunciation_value(value: object) -> str:
    """Return one stable display value for a dictionary pronunciation."""

    normalized = unicodedata.normalize("NFC", str(value or "")).replace("\u00a0", " ").strip()
    while normalized:
        annotation = _PRONUNCIATION_ANNOTATION_RE.search(normalized)
        if annotation is None or not _PRONUNCIATION_ANNOTATION_MARKER_RE.search(annotation.group(1)):
            break
        normalized = normalized[:annotation.start()].rstrip()
    return " ".join(normalized.split())


def _jurisdiction_status(tags: list[str], jurisdiction: str) -> str:
    try:
        start = tags.index(jurisdiction) + 1
    except ValueError:
        return ""
    for tag in tags[start:]:
        if tag in {"Mainland-China", "Taiwan"}:
            break
        if tag == "standard":
            return "standard"
        if tag == "variant":
            return "variant"
    return ""


def _pronunciation_registers(
    tags: list[str],
) -> tuple[MandarinPronunciationRegister, ...]:
    registers: list[MandarinPronunciationRegister] = []
    mainland_status = _jurisdiction_status(tags, "Mainland-China")
    taiwan_status = _jurisdiction_status(tags, "Taiwan")
    if mainland_status == "standard":
        registers.append("putonghua")
    elif mainland_status == "variant":
        registers.append("mainland-variant")
    if taiwan_status == "standard":
        registers.append("guoyu")
    elif taiwan_status == "variant":
        registers.append("taiwan-variant")
    if not registers:
        registers.append("standard")
    return tuple(registers)


def mandarin_pronunciation_option(
    value: str,
    registers: tuple[MandarinPronunciationRegister, ...] = ("standard",),
) -> PronunciationOption:
    """Return one Mandarin pronunciation with typed register provenance."""

    return PronunciationOption(
        value,
        tuple(_REGISTER_PROVENANCE[register] for register in registers),
    )


def merge_mandarin_pronunciation_options(
    *option_groups: tuple[PronunciationOption, ...] | list[PronunciationOption],
) -> tuple[PronunciationOption, ...]:
    """Return options deduplicated by value with stable unioned registers."""

    normalized: list[PronunciationOption] = []
    for options in option_groups:
        for option in options:
            value = normalize_pronunciation_value(option.value)
            if not value:
                continue
            normalized.append(
                PronunciationOption(
                    value,
                    option.provenance,
                )
            )
    merged = merge_pronunciation_options(normalized)
    ordered = tuple(
        PronunciationOption(
            option.value,
            tuple(
                next(
                    item
                    for item in option.provenance
                    if item.category == "register" and item.key == register
                )
                for register in _REGISTER_ORDER
                if any(
                    item.category == "register" and item.key == register
                    for item in option.provenance
                )
            ),
        )
        for option in merged
    )

    def preference(option: PronunciationOption) -> int:
        provenance_keys = {item.key for item in option.provenance}
        for index, register in enumerate(_REGISTER_ORDER):
            if register in provenance_keys:
                return index
        return 5

    return tuple(sorted(ordered, key=preference))


def entry_pronunciation_options(entry: dict | None) -> tuple[PronunciationOption, ...]:
    """Return canonical Standard Mandarin Pinyin options from one entry."""

    if not entry:
        return ()
    options: list[PronunciationOption] = []
    for sound in entry.get("sounds", []):
        tags = [str(tag) for tag in sound.get("tags", [])]
        tag_set = set(tags)
        if not {"Mandarin", "Pinyin"}.issubset(tag_set):
            continue
        if not ({"Standard", "Standard-Chinese"} & tag_set):
            continue
        value = normalize_pronunciation_value(sound.get("zh_pron"))
        if value:
            options.append(
                mandarin_pronunciation_option(
                    value,
                    _pronunciation_registers(tags),
                )
            )
    return merge_mandarin_pronunciation_options(options)


def sense_is_non_mandarin_only(sense: dict) -> bool:
    """Return whether Kaikki explicitly scopes a sense outside Mandarin."""

    scope_values = [str(value) for value in sense.get("tags", [])]
    scope_values.extend(str(value) for value in sense.get("categories", []))
    raw_glosses = sense.get("raw_glosses") or []
    for raw_gloss in [raw_glosses] if isinstance(raw_glosses, str) else raw_glosses:
        qualifier = re.match(r"^\s*\(([^)]+)\)", str(raw_gloss))
        if qualifier:
            scope_values.append(qualifier.group(1))
    scope_text = " ".join(scope_values).casefold().replace("_", " ").replace("-", " ")

    def contains(marker: str) -> bool:
        return re.search(rf"(?<!\w){re.escape(marker)}(?!\w)", scope_text) is not None

    if any(contains(marker) for marker in _MANDARIN_SCOPE_MARKERS):
        return False
    return any(contains(marker) for marker in _NON_MANDARIN_SCOPE_MARKERS)


def entry_has_mandarin_relevant_sense(entry: dict | None) -> bool:
    """Return whether an entry has at least one sense not scoped outside Mandarin."""

    if not entry:
        return False
    return any(
        not sense_is_non_mandarin_only(sense)
        for sense in entry.get("senses", [])
    )


def extract_sense_data(entry: dict | None) -> tuple[DictionarySenseData, ...]:
    """Return retained definitions with the canonical readings of their entry."""

    if not entry:
        return ()
    pronunciation_options = entry_pronunciation_options(entry)
    definitions: dict[str, DictionarySenseData] = {}
    for sense in entry.get("senses", []):
        if sense_is_non_mandarin_only(sense):
            continue
        glosses = sense_glosses(sense)
        if not glosses:
            continue
        definition = " ; ".join(glosses[:2])
        if not should_keep_alt_form_gloss(definition):
            continue
        key = definition.casefold()
        existing = definitions.get(key)
        definitions[key] = DictionarySenseData(
            definition=existing.definition if existing else definition,
            pronunciation_options=merge_mandarin_pronunciation_options(
                existing.pronunciation_options if existing else (),
                pronunciation_options,
            ),
        )
    return tuple(definitions.values())


def should_keep_alt_form_gloss(gloss: str) -> bool:
    """Return whether an alternative-form gloss is relevant to Mandarin cards."""
    if not _ALT_FORM_GLOSS_RE.search(gloss):
        return True
    match = _DIALECT_LABEL_RE.match(gloss)
    if not match:
        return True
    tokens = re.split(r"[\s,;/]+", match.group(1).strip().lower())
    return any(token in _KEEP_DIALECTS for token in tokens)


def extract_all_definitions(entry: dict | None) -> list[str]:
    """Return all cleaned definitions from a dictionary entry."""
    return [sense.definition for sense in extract_sense_data(entry)]


def example_texts_from_entry(entry: dict | None) -> list[str]:
    """Return unique example texts from a dictionary entry."""
    if not entry:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for sense in entry.get("senses", []):
        if sense_is_non_mandarin_only(sense):
            continue
        for example in sense.get("examples", []):
            text = (
                example
                if isinstance(example, str)
                else example.get("text") or example.get("example") or example.get("sentence") or ""
            )
            text = str(text).strip()
            if text and text not in seen:
                seen.add(text)
                out.append(text)
    return out


def entry_is_redirectish(entry: dict | None) -> bool:
    """Return whether an entry is redirect-like and non-informative."""
    if not entry:
        return True
    if entry.get("senses") and not entry_has_mandarin_relevant_sense(entry):
        return True
    if extract_all_definitions(entry) or example_texts_from_entry(entry):
        return False
    if entry.get("redirects"):
        return True
    return normalize_pos_key(entry.get("pos")) in {"soft-redirect", "unknown"}


def entry_score(entry: dict | None) -> int:
    """Return the sort score for a dictionary entry."""
    if not entry:
        return -1
    score = 0
    if not entry_is_redirectish(entry):
        score += 100
    if extract_all_definitions(entry):
        score += 10
    if example_texts_from_entry(entry):
        score += 5
    pos = normalize_pos_key(entry.get("pos"))
    if pos and pos not in {"soft-redirect", "unknown"}:
        score += 2
    if entry.get("sounds"):
        score += 1
    return score


def sort_entries(entries: list[dict]) -> list[dict]:
    """Return entries sorted by usefulness."""
    return sorted(entries, key=lambda entry: (entry_score(entry), normalize_pos_key(entry.get("pos"))), reverse=True)


def authoritative_lookup_candidates(
    term: str,
    trad: str,
    simp: str,
) -> list[tuple[str, DictionaryMatchKind]]:
    """Return exact and script-equivalent candidates safe for automatic use."""

    out: list[tuple[str, DictionaryMatchKind]] = []
    seen: set[str] = set()
    candidates: tuple[tuple[str, DictionaryMatchKind], ...] = (
        (term, "exact"),
        (trad, "script-variant"),
        (simp, "script-variant"),
    )
    for value, kind in candidates:
        if value and value not in seen:
            seen.add(value)
            out.append((value, kind))
    return out


def heuristic_lookup_candidates(
    authoritative: list[tuple[str, DictionaryMatchKind]],
) -> list[tuple[str, DictionarySuggestionReason]]:
    """Return plausible spelling variants that always require confirmation."""

    authoritative_terms = {value for value, _kind in authoritative}
    out: list[tuple[str, DictionarySuggestionReason]] = []
    seen = set(authoritative_terms)

    def add(value: str, reason: DictionarySuggestionReason) -> None:
        if value and value not in seen:
            seen.add(value)
            out.append((value, reason))

    for value, _kind in authoritative:
        add(re.sub(r"[ \u3000]+", "", value), "space-removed")
        add(value.rstrip("。！？.!?"), "terminal-punctuation-removed")
        add(value.replace("，", ","), "comma-width-changed")
        add(value.replace(",", "，"), "comma-width-changed")
        stripped = value.strip(" \u3000")
        if re.search(r"\S[ \u3000]+\S", stripped):
            add(re.sub(r"[ \u3000]+", "——", stripped), "xiehouyu-separator")
    return out


def extract_usage_notes(entries: list[dict]) -> str:
    """Return HTML-escaped usage notes embedded in entries and senses."""
    seen: set[str] = set()
    lines: list[str] = []

    def add(text: object) -> None:
        value = str(text).strip()
        key = value.casefold()
        if value and key not in seen:
            seen.add(key)
            lines.append(value)

    for entry in entries:
        for note in entry.get("notes") or []:
            add(note.get("note") or note.get("text") or "" if isinstance(note, dict) else note)
        for sense in entry.get("senses", []):
            if sense_is_non_mandarin_only(sense):
                continue
            for note in sense.get("notes") or []:
                add(note.get("note") or note.get("text") or "" if isinstance(note, dict) else note)

    return "<br>".join(html.escape(line) for line in lines)


def canonical_from_definitions(definitions: list[str] | tuple[str, ...]) -> str | None:
    """Return the canonical form if every definition is an alt-form gloss."""
    if not definitions:
        return None
    canonicals: list[str] = []
    for definition in definitions:
        if not should_keep_alt_form_gloss(definition):
            continue
        match = _ALT_FORM_RE.search(definition)
        if not match:
            return None
        canonicals.append(match.group(1).strip())
    if not canonicals:
        return None
    return max(set(canonicals), key=canonicals.count)


def extract_canonical_from_defs(entries: list[dict]) -> str | None:
    """Return the canonical form when all definitions are alt-form glosses."""
    canonicals: list[str] = []
    for entry in entries:
        for sense in entry.get("senses", []):
            if sense_is_non_mandarin_only(sense):
                continue
            for gloss in sense_glosses(sense):
                match = _ALT_FORM_RE.search(gloss)
                if not match:
                    return None
                canonicals.append(match.group(1).strip())
    if not canonicals:
        return None
    return max(set(canonicals), key=canonicals.count)


def entry_pinyin(entry: dict | None) -> str:
    """Return the preferred canonical Standard Mandarin Pinyin pronunciation."""

    options = entry_pronunciation_options(entry)
    return options[0].value if options else ""


def entry_pinyins(entry: dict | None) -> list[str]:
    """Return canonical Standard Mandarin Pinyin values from an entry."""

    return [option.value for option in entry_pronunciation_options(entry)]
