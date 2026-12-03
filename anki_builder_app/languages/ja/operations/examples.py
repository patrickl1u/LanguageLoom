"""Japanese dictionary-backed example lookup."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from anki_builder_app.languages.ja.sources import local_lexicon
from anki_builder_app.languages.ja.sources.entry_access import (
    content_entries,
    entry_definitions,
    entry_example,
    entry_example_source,
    entry_kana,
    entry_pos_label,
    entry_word,
    entry_with_source,
)
from anki_builder_app.languages.ja.sources.labels import SOURCE_KAIKKI, SOURCE_LEXICON
from anki_builder_app.languages.ja.sources.kaikki import JapaneseKaikkiSource

EXAMPLE_SOURCE_ALL = "all"
EXAMPLE_SOURCE_GENERAL = "general"
EXAMPLE_SOURCE_TATOEBA = "tatoeba"
SOURCE_TATOEBA = "tatoeba"
_DEFINITION_STOPWORDS = {
    "a",
    "an",
    "and",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "in",
    "of",
    "on",
    "or",
    "the",
    "to",
    "with",
}


@dataclass(frozen=True)
class ExampleCandidate:
    """Japanese example sentence candidate."""

    text: str
    translation: str = ""
    source: str = ""
    flag: str = ""
    display_source: str = ""
    score: float = 0.0


def find_best_example_candidate(
    *,
    kaikki_source: JapaneseKaikkiSource,
    term: str,
    primary: str = "",
    reading: str = "",
    pos: str,
    definitions: tuple[str, ...] = (),
) -> ExampleCandidate | None:
    """Return the first Japanese example candidate."""

    candidates = find_example_candidates(
        kaikki_source=kaikki_source,
        term=term,
        primary=primary,
        reading=reading,
        pos=pos,
        definitions=definitions,
        limit=1,
    )
    return candidates[0] if candidates else None


def find_example_candidates(
    *,
    kaikki_source: JapaneseKaikkiSource,
    term: str = "",
    primary: str = "",
    pos: str,
    reading: str = "",
    definitions: tuple[str, ...] = (),
    source_filter: str = "all",
    limit: int = 7,
) -> list[ExampleCandidate]:
    """Return dictionary/local examples for Japanese terms."""

    if source_filter not in {EXAMPLE_SOURCE_ALL, EXAMPLE_SOURCE_GENERAL, EXAMPLE_SOURCE_TATOEBA}:
        return []
    if source_filter == EXAMPLE_SOURCE_TATOEBA:
        return []
    return dictionary_example_candidates(
        primary or term,
        kaikki_source=kaikki_source,
        requested_term=term,
        requested_reading=reading,
        requested_pos=pos,
        requested_definitions=definitions,
        limit=limit,
    )


def dictionary_example_candidates(
    term: str,
    *,
    kaikki_source: JapaneseKaikkiSource,
    requested_term: str,
    requested_reading: str,
    requested_pos: str,
    requested_definitions: tuple[str, ...],
    limit: int,
) -> list[ExampleCandidate]:
    """Return relevance-ranked local lexicon or Kaikki examples."""

    entry = local_lexicon.local_entry_for(term)
    local_entries = [entry_with_source(entry, SOURCE_LEXICON)] if entry else []
    entries = _accepted_entries(
        local_entries,
        primary=term,
        requested_term=requested_term,
        requested_reading=requested_reading,
        requested_pos=requested_pos,
        requested_definitions=requested_definitions,
    )
    if not entries:
        entries = _accepted_entries(
            kaikki_source.fetch_entries(term),
            primary=term,
            requested_term=requested_term,
            requested_reading=requested_reading,
            requested_pos=requested_pos,
            requested_definitions=requested_definitions,
        )
    candidates = [
        example_candidate(
            item,
            score=_entry_relevance_score(
                item,
                primary=term,
                requested_term=requested_term,
                requested_reading=requested_reading,
                requested_pos=requested_pos,
                requested_definitions=requested_definitions,
            ),
        )
        for item in content_entries(entries)
    ]
    candidates = [candidate for candidate in candidates if candidate.text]
    candidates.sort(key=lambda candidate: candidate.score, reverse=True)
    return candidates[:limit]


def _accepted_entries(
    entries: list[dict[str, Any]],
    *,
    primary: str,
    requested_term: str,
    requested_reading: str,
    requested_pos: str,
    requested_definitions: tuple[str, ...],
) -> list[dict[str, Any]]:
    return [
        entry
        for entry in content_entries(entries)
        if _entry_is_relevant(
            entry,
            primary=primary,
            requested_term=requested_term,
            requested_reading=requested_reading,
            requested_pos=requested_pos,
            requested_definitions=requested_definitions,
        )
    ]


def _entry_is_relevant(
    entry: dict[str, Any],
    *,
    primary: str,
    requested_term: str,
    requested_reading: str,
    requested_pos: str,
    requested_definitions: tuple[str, ...],
) -> bool:
    expected_forms = {value for value in (primary, requested_term) if value}
    word = entry_word(entry)
    example_text, _translation = entry_example(entry)
    if not word or word not in expected_forms:
        return False
    if not example_text or not any(form in example_text for form in expected_forms):
        return False

    reading = entry_kana(entry)
    if requested_reading and reading and reading != requested_reading:
        return False
    reading_match = bool(requested_reading and reading == requested_reading)

    entry_pos = entry_pos_label(entry)
    pos_match = bool(
        requested_pos
        and entry_pos
        and (
            _normalized_label(entry_pos) == _normalized_label(requested_pos)
            or bool(_label_terms(entry_pos) & _label_terms(requested_pos))
        )
    )
    if requested_pos and entry_pos and not pos_match:
        return False

    requested_definition_terms = _definition_terms(requested_definitions)
    definition_match = bool(
        requested_definition_terms
        & _definition_terms(entry_definitions(entry))
    )
    evidence_requested = bool(
        requested_reading or requested_pos or requested_definition_terms
    )
    return not evidence_requested or reading_match or pos_match or definition_match


def example_candidate(
    entry: dict[str, Any],
    *,
    score: float = 0.0,
) -> ExampleCandidate:
    """Return an example candidate from one dictionary entry."""

    text, translation = entry_example(entry)
    source = entry_example_source(entry)
    display_source = "Kaikki Japanese" if source == SOURCE_KAIKKI else "Japanese lexicon"
    return ExampleCandidate(
        text=text,
        translation=translation,
        source=source,
        flag="",
        display_source=display_source,
        score=score,
    )


def _entry_relevance_score(
    entry: dict[str, Any],
    *,
    primary: str,
    requested_term: str,
    requested_reading: str,
    requested_pos: str,
    requested_definitions: tuple[str, ...],
) -> float:
    score = 0.0
    word = entry_word(entry)
    if primary and word == primary:
        score += 8.0
    elif requested_term and word == requested_term:
        score += 6.0

    reading = entry_kana(entry)
    if requested_reading and reading == requested_reading:
        score += 6.0

    entry_pos = entry_pos_label(entry)
    if requested_pos and _normalized_label(entry_pos) == _normalized_label(requested_pos):
        score += 6.0
    elif requested_pos and _label_terms(entry_pos) & _label_terms(requested_pos):
        score += 3.0

    requested_definition_terms = _definition_terms(requested_definitions)
    entry_definition_terms = _definition_terms(entry_definitions(entry))
    score += min(
        8.0,
        float(len(requested_definition_terms & entry_definition_terms) * 2),
    )

    example_text, _translation = entry_example(entry)
    if primary and primary in example_text:
        score += 2.0
    elif requested_term and requested_term in example_text:
        score += 1.0
    if requested_reading and requested_reading in example_text:
        score += 1.0
    return score


def _normalized_label(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


def _label_terms(value: str) -> set[str]:
    return set(_normalized_label(value).split())


def _definition_terms(values: list[str] | tuple[str, ...]) -> set[str]:
    return {
        term
        for value in values
        for term in re.findall(r"[^\W_]+", value.casefold())
        if term not in _DEFINITION_STOPWORDS
    }
