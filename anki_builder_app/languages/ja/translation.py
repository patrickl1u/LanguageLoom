"""Japanese dictionary evidence for translation direction detection."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.languages.ja.sources.entry_access import entry_word, entry_pronunciation_options
from anki_builder_app.languages.ja.sources.jmdict import JapaneseJmDictSource


@dataclass(frozen=True)
class JmDictJapaneseTextEvidence:
    """Resolve ambiguous Han-only text against exact JMdict forms."""

    source: JapaneseJmDictSource

    def has_exact_entry(self, text: str) -> bool:
        """Return whether JMdict resolves the complete normalized text."""

        cleaned = text.strip()
        if not cleaned:
            return False
        entries = self.source.lookup_entries(cleaned, query=cleaned)
        return any(entry_word(entry) == cleaned for entry in entries)

    def exact_readings(self, text: str) -> tuple[str, ...]:
        """Retain current dictionary readings for this exact spelling."""
        entries = self.source.lookup_entries(text, query=text)
        return tuple(dict.fromkeys(
            option.value
            for entry in entries if entry_word(entry) == text
            for option in entry_pronunciation_options(entry)
            if not any(tag.key == "info:out-dated or obsolete kana usage" for tag in option.provenance)
        ))
