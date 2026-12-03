"""Chinese manual editor lookup, separate from measured automatic retrieval."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from itertools import zip_longest

from anki_builder_app.content.examples.beginner_forms import BeginnerFormContext, BeginnerFormPolicy
from anki_builder_app.content.learning_corpora.models import SOURCES, SOURCE_BY_ID
from anki_builder_app.content.learning_corpora.selection import LearningExampleSelection
from anki_builder_app.content.examples.readability import ChineseReadabilityRanker

from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleLookupProvider,
    CorpusExampleQuery,
    CorpusExampleSourceRegistry,
    CorpusSourceOption,
)
from anki_builder_app.content.examples import ExampleProvider as ContentExampleProvider
from anki_builder_app.content.examples.metadata import anki_example_field_metadata
from anki_builder_app.content.llm.sense_fallback.ports import (
    SenseFallbackEnrichmentProvider,
)
from anki_builder_app.languages import LanguagePack

from anki_builder_app.deck_content.workflows.edit_examples import (
    EditExampleCandidate, EXAMPLE_SOURCE_ALL, EXAMPLE_SOURCE_TATOEBA, EXAMPLE_SOURCE_LLM,
    EditExampleProvider,
)

LOGGER = logging.getLogger(__name__)
MAX_EDIT_EXAMPLES = 7


@dataclass(frozen=True)
class LearningEditExampleProvider:
    """Offer validated learning corpora alongside the existing editor sources."""

    corpus_provider: CorpusExampleLookupProvider
    corpus_source_registry: CorpusExampleSourceRegistry
    tatoeba_provider: ContentExampleProvider
    learning: LearningExampleSelection
    forms: BeginnerFormPolicy
    language_pack_id: str
    fallback_examples: EditExampleProvider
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
            *(CorpusSourceOption(source.source_id, source.label) for source in SOURCES
              if self.language_pack_id == "chinese" and source.source_id in self.learning.index.source_ids),
            CorpusSourceOption(EXAMPLE_SOURCE_TATOEBA, "Tatoeba"),
            CorpusSourceOption(EXAMPLE_SOURCE_LLM, "LLM"),
        )

    def source_label(self, source_filter: str) -> str:
        """Return a display label for an example source filter."""

        if self.language_pack_id == "chinese" and source_filter in SOURCE_BY_ID:
            return SOURCE_BY_ID[source_filter].label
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
        terms = example_terms or language_pack.example_lookup_terms(primary, secondary, primary)
        deadline = time.monotonic() + self.corpus_timeout_seconds
        learning_results = self._learning_choices(
            terms=terms, primary=primary, secondary=secondary,
            pos=part_of_speech, source_filter=source_filter, deadline=deadline,
        )
        if source_filter in SOURCE_BY_ID:
            return learning_results[:MAX_EDIT_EXAMPLES]
        self._corpus_choices(
            terms, part_of_speech, results, seen, source_filter,
            deadline=deadline, limit=20 if self.difficulty == "beginner" else MAX_EDIT_EXAMPLES,
        )
        if self.difficulty != "beginner" and len(results) >= MAX_EDIT_EXAMPLES:
            return _interleave_learning_choices(results, learning_results)
        # Gather optional sources without throwing away usable corpus choices.
        # Explicit Tatoeba-only searches retain the full picker limit.
        separate_tatoeba = self.difficulty == "beginner" and source_filter == EXAMPLE_SOURCE_ALL
        tatoeba_results: list[EditExampleCandidate] = [] if separate_tatoeba else results
        tatoeba_limit = 2 if separate_tatoeba else MAX_EDIT_EXAMPLES
        self._tatoeba_choices(
            terms, part_of_speech, tatoeba_results, seen, source_filter, limit=tatoeba_limit,
        )
        if separate_tatoeba:
            results.extend(tatoeba_results)
        for candidate in learning_results:
            _append_candidate(results, seen, candidate)
        if not results and source_filter in {EXAMPLE_SOURCE_ALL, EXAMPLE_SOURCE_LLM}:
            results.extend(self.fallback_examples.fetch(
                primary=primary, secondary=secondary, part_of_speech=part_of_speech,
                pronunciation=pronunciation, definition=definition,
                definition_source=definition_source, source_filter=EXAMPLE_SOURCE_LLM,
                example_terms=terms, language_pack=language_pack,
                sense_fallback_provider=sense_fallback_provider,
            ))
        if self.difficulty == "beginner":
            if self.readability_ranker is None:
                raise RuntimeError("Chinese beginner ranking is not configured")
            order = self.readability_ranker.rank(
                [result.text for result in results],
                target_forms=(primary, secondary, *terms),
                deadline_monotonic=deadline,
            )
            results = [results[item.original_index] for item in order[:MAX_EDIT_EXAMPLES]]
        if self.difficulty != "beginner":
            return _interleave_learning_choices(
                [row for row in results if row.source_filter not in SOURCE_BY_ID],
                learning_results,
            )
        return tuple(results)

    def _corpus_choices(
        self, terms: list[str], pos: str, results: list[EditExampleCandidate],
        seen: set[str], source_filter: str, *, deadline: float, limit: int,
    ) -> None:
        sources = self.corpus_source_registry.source_ids_for_edit_filter(
            source_filter, all_filter=EXAMPLE_SOURCE_ALL,
        )
        if not sources:
            return
        try:
            candidates = self.corpus_provider.lookup(CorpusExampleQuery(
                terms=tuple(terms), pos=pos, enabled_source_ids=sources,
                max_results=limit, deadline_monotonic=deadline, log_prefix="edit",
                log_missing_indexes=True,
            )).candidates
            for row in candidates:
                if not row.text.strip():
                    continue
                example_source, flag = row.example_source, row.example_flag
                if not example_source:
                    example_source, flag = anki_example_field_metadata(source=row.source, flag=flag)
                _append_candidate(results, seen, EditExampleCandidate(
                    row.text, row.translation, row.source, row.source_id,
                    example_source, flag,
                ))
                if len(results) >= limit:
                    break
        except Exception as exc:
            LOGGER.warning("Editor corpus unavailable failure=%s", type(exc).__name__)

    def _tatoeba_choices(
        self, terms: list[str], pos: str, results: list[EditExampleCandidate],
        seen: set[str], source_filter: str, *, limit: int,
    ) -> None:
        if source_filter not in {EXAMPLE_SOURCE_ALL, EXAMPLE_SOURCE_TATOEBA}:
            return
        for requested_pos in (pos, ""):
            for term in terms:
                if len(results) >= limit:
                    return
                try:
                    row = self.tatoeba_provider.find(
                        term=term, primary=term, secondary="", pos=requested_pos,
                    )
                    if row is None or not row.text.strip():
                        continue
                    source = (row.source or "tatoeba") if requested_pos else "tatoeba (unfiltered)"
                    example_source, flag = anki_example_field_metadata(source=source, flag="")
                    _append_candidate(results, seen, EditExampleCandidate(
                        row.text, row.translation, source, EXAMPLE_SOURCE_TATOEBA,
                        example_source, flag,
                    ))
                except Exception as exc:
                    LOGGER.warning("Editor Tatoeba unavailable failure=%s", type(exc).__name__)

    def _learning_choices(
        self, *, terms: list[str], primary: str, secondary: str, pos: str,
        source_filter: str, deadline: float,
    ) -> tuple[EditExampleCandidate, ...]:
        if self.language_pack_id != "chinese" or (
            source_filter != EXAMPLE_SOURCE_ALL and source_filter not in SOURCE_BY_ID
        ):
            return ()
        # Both scripts come from the saved note. They establish spelling evidence,
        # not a semantic association inferred from an English definition.
        learning_deadline = min(deadline, time.monotonic() + 2.0)
        if time.monotonic() >= learning_deadline:
            return ()
        try:
            families = self.forms.families(terms)
        except Exception as exc:
            LOGGER.warning("Editor learning forms unavailable failure=%s", type(exc).__name__)
            return ()
        context = BeginnerFormContext(
            families, frozenset(form for form in (primary, secondary) if form),
        )
        choices = self.learning.merge(
            (), terms=tuple(terms), pos=pos, context=context, prefix="edit",
            beginner=self.difficulty == "beginner",
            deadline_monotonic=learning_deadline,
            limit=20 if self.difficulty == "beginner" else MAX_EDIT_EXAMPLES,
            source_ids=None if source_filter == EXAMPLE_SOURCE_ALL else frozenset({source_filter}),
        )
        return tuple(EditExampleCandidate(
            row.text, row.translation, row.source_label, row.source_filter,
            row.example_source, row.example_flag,
        ) for row in choices)


def _interleave_learning_choices(
    existing: list[EditExampleCandidate], learning: tuple[EditExampleCandidate, ...],
) -> tuple[EditExampleCandidate, ...]:
    """Give both pools room while keeping each pool's existing relative order."""
    result: list[EditExampleCandidate] = []
    seen: set[str] = set()
    existing_texts = {row.text for row in existing}
    fresh_learning = tuple(row for row in learning if row.text not in existing_texts)
    for pair in zip_longest(existing, fresh_learning):
        for row in pair:
            if row is not None:
                _append_candidate(result, seen, row)
                if len(result) == MAX_EDIT_EXAMPLES:
                    return tuple(result)
    return tuple(result)


def _append_candidate(
    results: list[EditExampleCandidate], seen: set[str], candidate: EditExampleCandidate,
) -> None:
    if candidate.text not in seen:
        seen.add(candidate.text)
        results.append(candidate)
