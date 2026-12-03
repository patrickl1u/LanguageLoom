"""Edit-card example source provider chain."""

from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass
from anki_builder_app.content.examples.readability import ChineseReadabilityRanker
from typing import Protocol

from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleLookupProvider,
    CorpusExampleQuery,
    CorpusExampleSourceRegistry,
    CorpusSourceOption,
)
from anki_builder_app.content.examples import ExampleProvider as ContentExampleProvider
from anki_builder_app.content.examples.metadata import anki_example_field_metadata
from anki_builder_app.content.llm.sense_fallback.models import (
    LLM_GENERATED_EXAMPLE_FLAG,
    LLM_GENERATED_EXAMPLE_SOURCE,
    LlmExampleTask,
)
from anki_builder_app.content.llm.sense_fallback.ports import (
    SenseFallbackEnrichmentProvider,
)
from anki_builder_app.languages import LanguagePack

SOURCE_TATOEBA = "tatoeba"
_MAX_EXAMPLE_RESULTS = 7
EXAMPLE_SOURCE_ALL = "all"
EXAMPLE_SOURCE_TATOEBA = "tatoeba"
EXAMPLE_SOURCE_LLM = "llm"


@dataclass(frozen=True)
class EditExampleCandidate:
    """One typed example candidate ready for edit-card selection."""

    text: str
    translation: str
    source: str
    source_filter: str
    example_source: str
    example_flag: str

    def __post_init__(self) -> None:
        text = self.text.strip()
        if not text:
            raise ValueError("edit example candidate text cannot be empty")
        source_filter = self.source_filter.strip()
        if not source_filter:
            raise ValueError("edit example candidate source filter cannot be empty")
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "source_filter", source_filter)


@dataclass(frozen=True)
class EditExampleSourceResult:
    """Cached candidates for one picker source filter."""

    source_filter: str
    candidates: tuple[EditExampleCandidate, ...]

    def __post_init__(self) -> None:
        source_filter = self.source_filter.strip()
        if not source_filter:
            raise ValueError("edit example source filter cannot be empty")
        object.__setattr__(self, "source_filter", source_filter)
        object.__setattr__(self, "candidates", tuple(self.candidates))


@dataclass(frozen=True)
class EditExamplePicker:
    """Immutable source selection and cached results for one edit picker."""

    selected_source: str
    source_results: tuple[EditExampleSourceResult, ...]

    def __post_init__(self) -> None:
        selected_source = self.selected_source.strip()
        if not selected_source:
            raise ValueError("selected example source cannot be empty")
        source_results = tuple(self.source_results)
        source_filters = [result.source_filter for result in source_results]
        if len(source_filters) != len(set(source_filters)):
            raise ValueError("edit example source results must be unique")
        if selected_source not in source_filters:
            raise ValueError("selected example source must have a cached result")
        object.__setattr__(self, "selected_source", selected_source)
        object.__setattr__(self, "source_results", source_results)

    @property
    def candidates(self) -> tuple[EditExampleCandidate, ...]:
        cached = self.cached_candidates(self.selected_source)
        if cached is None:
            raise ValueError("selected example source has no cached result")
        return cached

    def cached_candidates(
        self,
        source_filter: str,
    ) -> tuple[EditExampleCandidate, ...] | None:
        """Return exact or derivable cached candidates for one source filter."""

        source_filter = source_filter.strip()
        if not source_filter:
            raise ValueError("edit example source filter cannot be empty")
        for result in self.source_results:
            if result.source_filter == source_filter:
                return result.candidates
        if source_filter == EXAMPLE_SOURCE_ALL:
            return None
        all_candidates = next(
            (
                result.candidates
                for result in self.source_results
                if result.source_filter == EXAMPLE_SOURCE_ALL
            ),
            None,
        )
        if all_candidates is None:
            return None
        filtered = tuple(
            candidate
            for candidate in all_candidates
            if candidate.source_filter == source_filter
        )
        return filtered or None

    def with_source(
        self,
        source_filter: str,
        candidates: tuple[EditExampleCandidate, ...],
    ) -> EditExamplePicker:
        """Select one source and replace or append its cached result."""

        source_filter = source_filter.strip()
        result = EditExampleSourceResult(source_filter, tuple(candidates))
        source_results = tuple(
            result if existing.source_filter == source_filter else existing
            for existing in self.source_results
        )
        if all(existing.source_filter != source_filter for existing in self.source_results):
            source_results = (*source_results, result)
        return EditExamplePicker(source_filter, source_results)

    def candidate_at(self, index: int) -> EditExampleCandidate:
        """Return one visible candidate by its rendered select-menu index."""

        if index < 0:
            raise ValueError("edit example candidate index is out of range")
        try:
            return self.candidates[index]
        except IndexError as exc:
            raise ValueError("edit example candidate index is out of range") from exc


@dataclass(frozen=True)
class EditExamplePickerLoad:
    """Result of selecting one example source, including cache provenance."""

    picker: EditExamplePicker
    cache_hit: bool


class EditExampleProvider(Protocol):
    """Fetch edit-card example candidates from the configured provider chain."""

    def source_options(self) -> tuple[CorpusSourceOption, ...]:
        """Return selectable example source filters."""
        ...

    def source_label(self, source_filter: str) -> str:
        """Return a display label for an example source filter."""
        ...

    def fetch(
        self,
        *,
        primary: str,
        secondary: str,
        part_of_speech: str,
        pronunciation: str,
        definition: str,
        definition_source: str,
        source_filter: str,
        example_terms: list[str],
        language_pack: LanguagePack,
        sense_fallback_provider: SenseFallbackEnrichmentProvider,
    ) -> tuple[EditExampleCandidate, ...]:
        """Return example candidates for an edit-card picker."""


@dataclass(frozen=True)
class DefaultEditExampleProvider:
    """Current edit-card example provider backed by corpora, Tatoeba, and local LLM fallback."""

    corpus_provider: CorpusExampleLookupProvider
    corpus_source_registry: CorpusExampleSourceRegistry
    tatoeba_provider: ContentExampleProvider
    corpus_timeout_seconds: float = 10.0
    difficulty: str = "advanced"
    readability_ranker: ChineseReadabilityRanker | None = None

    def source_options(self) -> tuple[CorpusSourceOption, ...]:
        """Return selectable example source filters."""

        return (
            *self.corpus_source_registry.edit_source_options(
                include_all=True,
                all_filter=EXAMPLE_SOURCE_ALL,
            ),
            CorpusSourceOption(EXAMPLE_SOURCE_TATOEBA, "Tatoeba"),
            CorpusSourceOption(EXAMPLE_SOURCE_LLM, "LLM"),
        )

    def source_label(self, source_filter: str) -> str:
        """Return a display label for an example source filter."""

        if source_filter == EXAMPLE_SOURCE_TATOEBA:
            return "Tatoeba"
        if source_filter == EXAMPLE_SOURCE_LLM:
            return "LLM"
        return self.corpus_source_registry.source_label(
            source_filter,
            all_filter=EXAMPLE_SOURCE_ALL,
        )

    def fetch(
        self,
        *,
        primary: str,
        secondary: str,
        part_of_speech: str,
        pronunciation: str,
        definition: str,
        definition_source: str,
        source_filter: str,
        example_terms: list[str],
        language_pack: LanguagePack,
        sense_fallback_provider: SenseFallbackEnrichmentProvider,
    ) -> tuple[EditExampleCandidate, ...]:
        results: list[EditExampleCandidate] = []
        seen: set[str] = set()
        terms = example_terms or _example_terms(primary, secondary, primary, language_pack)
        deadline = time.monotonic() + self.corpus_timeout_seconds
        _fetch_indexed_corpus_examples(
            terms,
            part_of_speech,
            results,
            seen,
            source_filter,
            corpus_provider=self.corpus_provider,
            source_registry=self.corpus_source_registry,
            deadline_monotonic=deadline,
            max_results=20 if self.difficulty == "beginner" else _MAX_EXAMPLE_RESULTS,
        )
        if self.difficulty != "beginner" and len(results) >= _MAX_EXAMPLE_RESULTS:
            return tuple(results)
        # Gather optional sources without throwing away usable corpus choices.
        # Explicit Tatoeba-only searches retain the full picker limit.
        separate_tatoeba = self.difficulty == "beginner" and source_filter == EXAMPLE_SOURCE_ALL
        tatoeba_results: list[EditExampleCandidate] = [] if separate_tatoeba else results
        tatoeba_limit = 2 if separate_tatoeba else _MAX_EXAMPLE_RESULTS
        _fetch_tatoeba_examples(
            terms,
            part_of_speech,
            tatoeba_results,
            seen,
            source_filter,
            provider=self.tatoeba_provider,
            max_results=tatoeba_limit,
        )
        _fetch_unfiltered_tatoeba_examples(
            terms,
            tatoeba_results,
            seen,
            source_filter,
            provider=self.tatoeba_provider,
            max_results=tatoeba_limit,
        )
        if separate_tatoeba:
            results.extend(tatoeba_results)
        _fetch_llm_generated_examples(
            primary,
            secondary,
            part_of_speech,
            pronunciation,
            definition,
            definition_source,
            results,
            seen,
            sense_fallback_provider=sense_fallback_provider,
            source_filter=source_filter,
        )
        if self.difficulty == "beginner":
            if self.readability_ranker is None:
                raise RuntimeError("Chinese beginner ranking is not configured")
            order = self.readability_ranker.rank(
                [result.text for result in results],
                target_forms=(primary, secondary, *terms),
                deadline_monotonic=deadline,
            )
            results = [results[item.original_index] for item in order[:_MAX_EXAMPLE_RESULTS]]
        return tuple(results)

def _add_example_result(
    results: list[EditExampleCandidate],
    seen: set[str],
    text: str,
    translation: str,
    source: str,
    source_filter: str,
    example_source: str = "",
    example_flag: str = "",
) -> None:
    text = text.strip()
    if text and text not in seen:
        seen.add(text)
        if not example_source:
            example_source, example_flag = anki_example_field_metadata(
                source=source,
                flag=example_flag,
            )
        results.append(
            EditExampleCandidate(
                text=text,
                translation=translation,
                source=source,
                source_filter=source_filter,
                example_source=example_source,
                example_flag=example_flag,
            )
        )


def _example_terms(
    primary: str,
    secondary: str,
    term: str,
    language_pack: LanguagePack,
) -> list[str]:
    return language_pack.example_lookup_terms(primary, secondary, term or primary)


def _fetch_indexed_corpus_examples(
    terms: list[str],
    pos: str,
    results: list[EditExampleCandidate],
    seen: set[str],
    source_filter: str,
    *,
    corpus_provider: CorpusExampleLookupProvider,
    source_registry: CorpusExampleSourceRegistry,
    deadline_monotonic: float,
    max_results: int = _MAX_EXAMPLE_RESULTS,
) -> None:
    remaining = max_results - len(results)
    enabled_sources = source_registry.source_ids_for_edit_filter(source_filter, all_filter=EXAMPLE_SOURCE_ALL)
    if remaining <= 0 or not enabled_sources:
        return
    try:
        examples = corpus_provider.lookup(
            CorpusExampleQuery(
                terms=tuple(terms),
                pos=pos,
                enabled_source_ids=enabled_sources,
                max_results=remaining,
                deadline_monotonic=deadline_monotonic,
                log_prefix="edit",
                log_missing_indexes=True,
            )
        ).candidates
        for example in examples:
            _add_example_result(
                results,
                seen,
                example.text,
                example.translation,
                example.source,
                example.source_id,
                getattr(example, "example_source", ""),
                getattr(example, "example_flag", ""),
            )
            if len(results) >= max_results:
                return
    except ImportError:
        print("  [edit] corpora_retrieval not available - skipping corpus search")
    except Exception as exc:
        print(f"  [edit] corpus search failed: {exc}")


def _fetch_tatoeba_examples(
    terms: list[str],
    pos: str,
    results: list[EditExampleCandidate],
    seen: set[str],
    source_filter: str = EXAMPLE_SOURCE_ALL,
    *,
    provider: ContentExampleProvider,
    max_results: int = _MAX_EXAMPLE_RESULTS,
) -> None:
    if source_filter not in {EXAMPLE_SOURCE_ALL, EXAMPLE_SOURCE_TATOEBA}:
        return
    for term in terms:
        try:
            result = provider.find(term=term, primary=term, secondary="", pos=pos)
            if result:
                _add_example_result(
                    results,
                    seen,
                    result.text,
                    result.translation,
                    result.source or SOURCE_TATOEBA,
                    EXAMPLE_SOURCE_TATOEBA,
                )
        except Exception as exc:
            print(f"  [edit] Tatoeba example lookup failed for {term!r}: {exc}")
        if len(results) >= max_results:
            return


def _fetch_unfiltered_tatoeba_examples(
    terms: list[str],
    results: list[EditExampleCandidate],
    seen: set[str],
    source_filter: str = EXAMPLE_SOURCE_ALL,
    *,
    provider: ContentExampleProvider,
    max_results: int = _MAX_EXAMPLE_RESULTS,
) -> None:
    if source_filter not in {EXAMPLE_SOURCE_ALL, EXAMPLE_SOURCE_TATOEBA}:
        return
    if len(results) >= max_results:
        return
    try:
        for term in terms:
            try:
                result = provider.find(term=term, primary=term, secondary="", pos="")
                if result:
                    _add_example_result(
                        results,
                        seen,
                        result.text,
                        result.translation,
                        "tatoeba (unfiltered)",
                        EXAMPLE_SOURCE_TATOEBA,
                    )
            except Exception as exc:
                print(f"  [edit] unfiltered Tatoeba lookup failed for {term!r}: {exc}")
            if len(results) >= max_results:
                return
    except Exception as e:
        print(f"  [edit] tatoeba unfiltered failed: {e}")


def _fetch_llm_generated_examples(
    primary: str,
    secondary: str,
    part_of_speech: str,
    pronunciation: str,
    definition: str,
    definition_source: str,
    results: list[EditExampleCandidate],
    seen: set[str],
    sense_fallback_provider: SenseFallbackEnrichmentProvider,
    source_filter: str = EXAMPLE_SOURCE_ALL,
) -> None:
    if source_filter not in {EXAMPLE_SOURCE_ALL, EXAMPLE_SOURCE_LLM}:
        return
    if results:
        return
    try:
        definition_plain = re.sub(r"<[^>]+>", "", html.unescape(definition)).strip()
        task = LlmExampleTask(
            term=primary,
            primary=primary,
            secondary=secondary,
            part_of_speech=part_of_speech,
            sense_index=1,
            definition=definition_plain,
            pronunciation=pronunciation,
            current_example="",
            current_example_source="",
            notes=(
                "Discord edit example picker for the current card. "
                f"Definition source: {definition_source or 'missing'}."
            ),
        )
        generation = sense_fallback_provider.generate_examples(task)
        if generation.status != "ok" or not generation.candidates:
            return
        judgement = sense_fallback_provider.judge_examples(task, generation)
        if judgement.status != "ok":
            return
        for candidate in judgement.review_candidates:
            _add_example_result(
                results,
                seen,
                candidate.zh,
                "",
                LLM_GENERATED_EXAMPLE_SOURCE,
                EXAMPLE_SOURCE_LLM,
                example_source=LLM_GENERATED_EXAMPLE_SOURCE,
                example_flag=LLM_GENERATED_EXAMPLE_FLAG,
            )
    except Exception as e:
        print(f"  [edit] LLM generated example fallback failed: {e}")
