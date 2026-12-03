"""Example retrieval and explicit LLM review for selective card creation."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleLookupProvider,
    CorpusExampleQuery,
    CorpusExampleSourceRegistry,
)
from anki_builder_app.content.examples import ExampleProvider as ContentExampleProvider
from anki_builder_app.content.examples.beginner import (
    BEGINNER_POOL_LIMIT,
    ChineseBeginnerExampleRanker,
)
from anki_builder_app.content.examples.beginner_tatoeba import (
    BeginnerExampleCandidateProvider,
)
from anki_builder_app.content.examples.metadata import anki_example_field_metadata
from anki_builder_app.content.examples.beginner_forms import BeginnerFormPolicy, beginner_choices
from anki_builder_app.content.examples.readability import chinese_beginner_fit
from anki_builder_app.content.llm.sense_fallback.models import (
    LLM_GENERATED_EXAMPLE_FLAG,
    LLM_GENERATED_EXAMPLE_SOURCE,
    LlmExampleTask,
)
from anki_builder_app.content.llm.sense_fallback.ports import (
    SenseFallbackEnrichmentProvider,
)
from anki_builder_app.deck_content.workflows.add_card_examples import (
    example_lookup_terms,
)
from anki_builder_app.deck_content.workflows.add_card_sources import (
    SOURCE_LLM,
    SOURCE_TATOEBA,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    MAX_EXAMPLES_PER_SENSE,
    SelectiveAddPreview,
    SelectiveExampleCandidate,
)
from anki_builder_app.languages import LanguagePack
from anki_builder_app.languages.chinese.script import to_simplified

from .selective_add_examples import MAX_BEGINNER_TATOEBA_CHOICES
from .unsplit_examples import UnsplitExampleTarget, unsplit_example_targets


@dataclass(frozen=True)
class _WholeEntryExample:
    text: str
    translation: str
    source_label: str
    source_filter: str
    example_source: str
    example_flag: str
    ref: str = ""


def _deduplicate(
    candidates: list[_WholeEntryExample],
    *,
    prefer_translation: bool,
    normalize_scripts: bool,
) -> list[_WholeEntryExample]:
    # Keep normalization local to this manual owner. Parity tests protect the
    # existing source policy without coupling to an attested owner's internals.
    indexes: dict[str, int] = {}
    unique: list[_WholeEntryExample] = []
    for candidate in candidates:
        text = candidate.text.strip()
        if not text:
            continue
        key = to_simplified(text) if normalize_scripts else text
        if key not in indexes:
            indexes[key] = len(unique)
            unique.append(candidate)
        elif (
            prefer_translation
            and candidate.translation.strip()
            and not unique[indexes[key]].translation.strip()
        ):
            unique[indexes[key]] = candidate
    return unique


def _choices_for_target(
    target_id: str,
    candidates: list[_WholeEntryExample],
    *,
    difficulty: str,
) -> list[SelectiveExampleCandidate]:
    return [
        SelectiveExampleCandidate(
            option_id=f"{target_id}:c{index}",
            text=candidate.text,
            translation=candidate.translation,
            source_label=candidate.source_label,
            source_filter=candidate.source_filter,
            example_source=candidate.example_source,
            example_flag=candidate.example_flag,
            difficulty_note=(
                "Best available — this example may be harder than Beginner."
                if difficulty == "beginner" and not chinese_beginner_fit(candidate.text)
                else ""
            ),
        )
        for index, candidate in enumerate(candidates)
    ]


@dataclass(frozen=True)
class UnsplitExampleLookup:
    """Whole-entry retrieval using the same providers and ranker as manual splitting.

    The attested sense workflow remains unchanged. Keep source policy parity
    covered by the lookup owner tests until a future attested refactor.
    """

    language_pack: LanguagePack
    corpus_provider: CorpusExampleLookupProvider
    corpus_source_registry: CorpusExampleSourceRegistry
    tatoeba_provider: ContentExampleProvider
    sense_fallback_provider: SenseFallbackEnrichmentProvider
    beginner_tatoeba_provider: BeginnerExampleCandidateProvider
    example_lookup_timeout_seconds: float
    difficulty: str
    beginner_ranker: ChineseBeginnerExampleRanker
    beginner_forms: BeginnerFormPolicy = field(kw_only=True)

    @property
    def effective_difficulty(self) -> str:
        return (
            self.difficulty if self.language_pack.pack_id == "chinese" else "advanced"
        )

    def fetch(
        self, preview: SelectiveAddPreview
    ) -> dict[str, tuple[SelectiveExampleCandidate, ...]]:
        terms = tuple(
            example_lookup_terms(
                preview.primary, preview.secondary, preview.term, self.language_pack
            )
        )
        source_ids = self.corpus_source_registry.source_ids_for_edit_filter("all")
        targets = unsplit_example_targets(preview)
        families = (
            self.beginner_forms.families(terms)
            if targets and self.effective_difficulty == "beginner" else ()
        )
        cache: dict[str, list[_WholeEntryExample]] = {}
        result = {}
        for target in targets:
            if target.pos_label not in cache:
                cache[target.pos_label] = self._fetch_candidates(
                    target, terms=terms, source_ids=source_ids, preserve_scripts=bool(families)
                )
            reusable = cache[target.pos_label]
            if self.effective_difficulty == "beginner":
                bundle = (preview.bundles[target.bundle_index]
                          if target.bundle_index < len(preview.bundles) else None)
                context = self.beginner_forms.context(
                    bundle, target.definitions, families,
                )
                reusable = beginner_choices(reusable, context, limit=MAX_EXAMPLES_PER_SENSE,
                                            tatoeba_limit=MAX_BEGINNER_TATOEBA_CHOICES)
            result[target.note_key] = tuple(
                _choices_for_target(
                    f"whole:{target.bundle_index}",
                    reusable,
                    difficulty=self.effective_difficulty,
                )[:MAX_EXAMPLES_PER_SENSE]
            )
        return result

    def generate(
        self,
        preview: SelectiveAddPreview,
        target: UnsplitExampleTarget,
        pronunciation: str,
    ) -> tuple[SelectiveExampleCandidate, ...]:
        if target not in unsplit_example_targets(preview):
            raise ValueError("This card has changed. Choose its examples again.")
        task = LlmExampleTask(
            term=preview.primary or preview.term,
            primary=preview.primary,
            secondary=preview.secondary,
            part_of_speech=target.pos_label,
            sense_index=0,
            definition="; ".join(target.definitions),
            pronunciation=pronunciation,
            current_example="",
            current_example_source="",
            notes="Example for a card keeping its meanings together. User must explicitly choose the result.",
        )
        generation = self.sense_fallback_provider.generate_examples(task)
        if generation.status != "ok" or not generation.candidates:
            return ()
        judgement = self.sense_fallback_provider.judge_examples(task, generation)
        if judgement.status != "ok":
            return ()
        return tuple(
            SelectiveExampleCandidate(
                option_id=f"whole:{target.bundle_index}:llm{index}",
                text=candidate.zh,
                translation="",
                source_label=LLM_GENERATED_EXAMPLE_SOURCE,
                source_filter=SOURCE_LLM,
                example_source=LLM_GENERATED_EXAMPLE_SOURCE,
                example_flag=LLM_GENERATED_EXAMPLE_FLAG,
            )
            for index, candidate in enumerate(
                judgement.review_candidates[:MAX_EXAMPLES_PER_SENSE]
            )
        )

    def _fetch_candidates(
        self,
        option: UnsplitExampleTarget,
        *,
        terms: tuple[str, ...],
        source_ids: frozenset[str],
        preserve_scripts: bool,
    ) -> list[_WholeEntryExample]:
        deadline = time.monotonic() + max(0.1, self.example_lookup_timeout_seconds)
        result = self.corpus_provider.lookup(
            CorpusExampleQuery(
                terms=terms,
                pos=option.pos_label,
                enabled_source_ids=source_ids,
                max_results=BEGINNER_POOL_LIMIT
                if self.effective_difficulty == "beginner"
                else MAX_EXAMPLES_PER_SENSE,
                selection_policy="chinese_beginner_v1"
                if self.effective_difficulty == "beginner"
                else "standard",
                preserve_script_distinctions=preserve_scripts,
                deadline_monotonic=deadline,
                log_prefix="selective-add",
                log_missing_indexes=True,
            )
        )
        candidates = [
            _WholeEntryExample(
                text=example.text,
                translation=example.translation,
                source_label=example.source or example.source_id,
                source_filter=example.source_id,
                example_source=example.example_source,
                example_flag=example.example_flag,
                ref=example.ref,
            )
            for example in result.candidates
        ]
        overall_deadline = deadline + 3.0
        candidates.extend(self._tatoeba_reusable_candidates(
            option, terms=terms, preserve_scripts=preserve_scripts,
            deadline_monotonic=min(overall_deadline - 1.0, time.monotonic() + 2.0),
        ))
        unique = _deduplicate(
            candidates,
            prefer_translation=self.effective_difficulty == "beginner",
            normalize_scripts=self.effective_difficulty == "beginner" and not preserve_scripts,
        )
        if self.effective_difficulty == "beginner":
            if self.beginner_ranker is None:
                raise RuntimeError("Chinese beginner ranking is not configured")
            order = self.beginner_ranker.rank(
                unique,
                target_forms=terms,
                deadline_monotonic=min(overall_deadline, time.monotonic() + 1.0),
            )
            unique = [unique[item.original_index] for item in order]
        return unique

    def _tatoeba_reusable_candidates(
        self,
        option: UnsplitExampleTarget,
        *,
        terms: tuple[str, ...],
        preserve_scripts: bool,
        deadline_monotonic: float,
    ) -> list[_WholeEntryExample]:
        candidates: list[_WholeEntryExample] = []
        for term in terms:
            if self.effective_difficulty == "beginner":
                if time.monotonic() >= deadline_monotonic:
                    break
                batch = self.beginner_tatoeba_provider.find_candidates(
                    term=term, pos=option.pos_label, preserve_script_distinctions=preserve_scripts, deadline_monotonic=deadline_monotonic
                )
                results = batch.candidates
                if not results and batch.status != "complete":
                    break
            else:
                result = self.tatoeba_provider.find(
                    term=term, primary=term, secondary="", pos=option.pos_label
                )
                results = (result,) if result is not None else ()
            if not results:
                continue
            for result in results:
                example_source, example_flag = anki_example_field_metadata(
                    source=result.source or SOURCE_TATOEBA, flag=result.flag
                )
                candidates.append(
                    _WholeEntryExample(
                        text=result.text,
                        translation=result.translation,
                        source_label=result.source or SOURCE_TATOEBA,
                        source_filter=SOURCE_TATOEBA,
                        example_source=example_source,
                        example_flag=example_flag,
                        ref=f"{SOURCE_TATOEBA}:provider",
                    )
                )
            break
        return candidates
