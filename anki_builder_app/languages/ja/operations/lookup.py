"""Japanese dictionary lookup and fallback policy."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from anki_builder_app.languages.ja.analysis import morphology
from anki_builder_app.languages.ja.sources import local_lexicon
from anki_builder_app.languages.ja.sources.entry_access import entry_with_source
from anki_builder_app.languages.ja.sources.jmdict import JapaneseJmDictSource
from anki_builder_app.languages.ja.sources.kaikki import JapaneseKaikkiSource
from anki_builder_app.languages.ja.sources.labels import SOURCE_LEXICON
from anki_builder_app.languages.packs import DictionarySuggestionReason


@dataclass(frozen=True)
class EntryResolution:
    """Japanese dictionary entries and the term that matched them."""

    entries: list[dict[str, Any]]
    matched_term: str
    suggestion_reason: DictionarySuggestionReason | None = None


def resolve_term(
    term: str,
    kaikki_source: JapaneseKaikkiSource,
    jmdict_source: JapaneseJmDictSource,
) -> EntryResolution:
    cleaned = term.strip()
    for candidate in morphology.dictionary_lookup_candidates(cleaned):
        entries = jmdict_source.lookup_entries(candidate, query=cleaned)
        if entries:
            reason: DictionarySuggestionReason | None = (
                "morphology-normalized"
                if candidate != cleaned
                else None
            )
            return EntryResolution(entries, candidate, reason)
    entry = local_lexicon.local_entry_for(cleaned)
    if entry:
        return EntryResolution([entry_with_source(entry, SOURCE_LEXICON)], str(entry.get("expression") or cleaned))
    expression = local_lexicon.KANA_INDEX.get(cleaned)
    if expression:
        return EntryResolution([entry_with_source(dict(local_lexicon.LEXICON[expression]), SOURCE_LEXICON)], expression)
    entries = kaikki_source.fetch_entries(cleaned)
    if entries:
        return EntryResolution(entries, cleaned)
    return EntryResolution([], cleaned)
