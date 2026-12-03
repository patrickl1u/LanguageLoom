"""Ordered example-source strategies for add-card construction."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Protocol

from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleLookupProvider,
    CorpusExampleQuery,
    CorpusExampleSourceRegistry,
)
from anki_builder_app.content.examples import (
    ExampleProvider as ContentExampleProvider,
)
from anki_builder_app.content.examples.readability import (
    ChineseReadabilityRanker, chinese_beginner_fit,
)
from anki_builder_app.languages import LanguageExample, LanguagePack

from .add_card_sources import SOURCE_TATOEBA


class AddCardExampleProvider(Protocol):
    """Provider interface for add-card example sentence lookup."""

    def find(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        pos_label: str,
        definitions: tuple[str, ...],
        language_pack: LanguagePack,
    ) -> LanguageExample | None:
        """Return one language-neutral example result when available."""
        ...


class AddCardExampleSourceProvider(Protocol):
    """Single source in the add-card example lookup chain."""

    def find(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        pos_label: str,
        definitions: tuple[str, ...],
        language_pack: LanguagePack,
    ) -> LanguageExample | None:
        """Return one example result if this source matches."""
        ...


@dataclass(frozen=True)
class LanguagePackAddCardExampleProvider:
    """Find add-card examples exposed by the active language pack."""

    def find(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        pos_label: str,
        definitions: tuple[str, ...],
        language_pack: LanguagePack,
    ) -> LanguageExample | None:
        result = language_pack.add_card_example(
            term=term,
            primary=primary,
            secondary=secondary,
            pos_label=pos_label,
            definitions=definitions,
        )
        if result is None or not result.text:
            return None
        return result


@dataclass(frozen=True)
class IndexedCorpusAddCardExampleProvider:
    """Find add-card examples from configured indexed corpora."""

    provider: CorpusExampleLookupProvider
    source_registry: CorpusExampleSourceRegistry
    timeout_seconds: float = 3.0
    difficulty: str = "advanced"
    readability_ranker: ChineseReadabilityRanker | None = None

    def find(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        pos_label: str,
        definitions: tuple[str, ...],
        language_pack: LanguagePack,
    ) -> LanguageExample | None:
        del definitions
        enabled_sources = self.source_registry.source_ids_for_add_card_auto()
        if not enabled_sources:
            return None
        deadline = time.monotonic() + self.timeout_seconds
        result = self.provider.lookup(
            CorpusExampleQuery(
                terms=tuple(
                    example_lookup_terms(primary, secondary, term, language_pack)
                ),
                pos=pos_label,
                enabled_source_ids=enabled_sources,
                max_results=20 if self.difficulty == "beginner" else 1,
                deadline_monotonic=deadline,
                log_prefix="examples",
                log_missing_indexes=False,
            )
        )
        if not result.candidates:
            return None
        example = result.candidates[0]
        if self.difficulty == "beginner":
            if self.readability_ranker is None:
                raise RuntimeError("Chinese beginner ranking is not configured")
            order = self.readability_ranker.rank(
                [candidate.text for candidate in result.candidates],
                target_forms=(primary, secondary, term),
                deadline_monotonic=deadline,
            )
            example = result.candidates[order[0].original_index]
        return LanguageExample(
            text=example.text,
            source=example.example_source,
            flag=example.example_flag,
            translation=example.translation,
        )


@dataclass(frozen=True)
class TatoebaAddCardExampleProvider:
    """Find add-card examples from the reusable Tatoeba provider."""

    provider: ContentExampleProvider

    def find(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        pos_label: str,
        definitions: tuple[str, ...],
        language_pack: LanguagePack,
    ) -> LanguageExample | None:
        del definitions, language_pack
        result = self.provider.find(
            term=term,
            primary=primary,
            secondary=secondary,
            pos=pos_label,
        )
        if result is None:
            return None
        return LanguageExample(
            text=result.text,
            source=result.source or SOURCE_TATOEBA,
            flag=result.flag,
            translation=result.translation,
        )


@dataclass(frozen=True)
class AddCardExampleSourceRegistry:
    """Ordered add-card example sources."""

    providers: tuple[AddCardExampleSourceProvider, ...]
    difficulty: str = "advanced"

    def find(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        pos_label: str,
        definitions: tuple[str, ...],
        language_pack: LanguagePack,
    ) -> LanguageExample | None:
        """Return the first matching example across configured sources."""
        harder_fallback: LanguageExample | None = None
        for provider in self.providers:
            result = provider.find(
                term=term,
                primary=primary,
                secondary=secondary,
                pos_label=pos_label,
                definitions=definitions,
                language_pack=language_pack,
            )
            if result is not None and result.text:
                if self.difficulty != "beginner" or chinese_beginner_fit(result.text):
                    return result
                if harder_fallback is None:
                    harder_fallback = result
        return harder_fallback


def example_lookup_terms(
    primary: str,
    secondary: str,
    term: str,
    language_pack: LanguagePack,
) -> list[str]:
    return language_pack.example_lookup_terms(primary, secondary, term)
