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
from anki_builder_app.content.examples.beginner_tatoeba import BeginnerExampleCandidateProvider
from anki_builder_app.content.examples.metadata import anki_example_field_metadata
from anki_builder_app.content.examples.beginner import (
    ChineseBeginnerExampleRanker, BEGINNER_POOL_LIMIT,
)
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
    SelectiveSenseOption,
    validated_option_pronunciation,
)
from anki_builder_app.languages import LanguagePack
from anki_builder_app.languages.chinese.script import to_simplified

MAX_BEGINNER_TATOEBA_CHOICES = 3


@dataclass(frozen=True)
class _ReusableSelectiveExampleCandidate:
    text: str
    translation: str
    source_label: str
    source_filter: str
    example_source: str
    example_flag: str
    ref: str = ""


def _deadline_from_now(timeout_seconds: float) -> float:
    return time.monotonic() + max(0.1, timeout_seconds)


def _dedupe_reusable_examples(
    candidates: list[_ReusableSelectiveExampleCandidate],
    *,
    prefer_translation: bool,
    normalize_scripts: bool = False,
) -> list[_ReusableSelectiveExampleCandidate]:
    seen: dict[str, int] = {}
    deduped: list[_ReusableSelectiveExampleCandidate] = []
    for candidate in candidates:
        text = candidate.text.strip()
        if not text:
            continue
        if normalize_scripts:
            text = to_simplified(text)
        if text in seen:
            previous = seen[text]
            if (
                prefer_translation
                and not deduped[previous].translation.strip()
                and candidate.translation.strip()
            ):
                deduped[previous] = candidate
            continue
        seen[text] = len(deduped)
        deduped.append(candidate)
    return deduped


def _examples_for_option(
    option_id: str,
    reusable: tuple[_ReusableSelectiveExampleCandidate, ...]
    | list[_ReusableSelectiveExampleCandidate],
    *,
    difficulty: str = "advanced",
) -> list[SelectiveExampleCandidate]:
    return [
        SelectiveExampleCandidate(
            option_id=f"{option_id}:c{index}",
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
        for index, candidate in enumerate(reusable)
    ]


@dataclass(frozen=True)
class SelectiveSenseExampleWorkflow:
    """Retrieve reviewed corpus and generated examples for selected senses."""

    language_pack: LanguagePack
    corpus_provider: CorpusExampleLookupProvider
    corpus_source_registry: CorpusExampleSourceRegistry
    tatoeba_provider: ContentExampleProvider
    sense_fallback_provider: SenseFallbackEnrichmentProvider
    beginner_tatoeba_provider: BeginnerExampleCandidateProvider
    example_lookup_timeout_seconds: float = 10.0
    difficulty: str = "advanced"
    beginner_ranker: ChineseBeginnerExampleRanker | None = None
    beginner_forms: BeginnerFormPolicy = field(kw_only=True)

    @property
    def effective_difficulty(self) -> str:
        return self.difficulty if self.language_pack.pack_id == "chinese" else "advanced"

    def fetch_examples(
        self,
        preview: SelectiveAddPreview,
        selected_option_ids: tuple[str, ...],
    ) -> dict[str, tuple[SelectiveExampleCandidate, ...]]:
        """Return selectable examples for each selected sense."""

        examples: dict[str, tuple[SelectiveExampleCandidate, ...]] = {}
        terms = tuple(
            example_lookup_terms(
                preview.primary, preview.secondary, preview.term, self.language_pack
            )
        )
        source_ids = self.corpus_source_registry.source_ids_for_edit_filter("all")
        lookup_cache: dict[
            tuple[tuple[str, ...], str, frozenset[str]],
            tuple[_ReusableSelectiveExampleCandidate, ...],
        ] = {}
        for option_id in selected_option_ids:
            option = preview.option_by_id(option_id)
            cache_key = (terms, option.pos_label, source_ids)
            if cache_key not in lookup_cache:
                lookup_cache[cache_key] = tuple(
                    self._fetch_reusable_examples_for_option(
                        option,
                        terms=terms,
                        source_ids=source_ids,
                    )
                )
            reusable = list(lookup_cache[cache_key])
            if self.effective_difficulty == "beginner":
                context = self.beginner_forms.context(
                    preview.bundles[option.bundle_index], (option.definition,),
                    self.beginner_forms.families(terms),
                )
                reusable = beginner_choices(reusable, context, limit=MAX_EXAMPLES_PER_SENSE,
                                            tatoeba_limit=MAX_BEGINNER_TATOEBA_CHOICES)
            candidates = _examples_for_option(
                option.option_id, reusable, difficulty=self.effective_difficulty
            )
            examples[option_id] = tuple(candidates[:MAX_EXAMPLES_PER_SENSE])
        return examples

    def generate_llm_examples(
        self,
        preview: SelectiveAddPreview,
        option_id: str,
        *,
        pronunciation: str | None = None,
    ) -> tuple[SelectiveExampleCandidate, ...]:
        """Return LLM-generated review candidates after explicit user request."""

        option = preview.option_by_id(option_id)
        selected_pronunciation = validated_option_pronunciation(option, pronunciation)
        return tuple(
            self._generated_example_candidates(
                preview,
                option,
                pronunciation=selected_pronunciation,
            )[:MAX_EXAMPLES_PER_SENSE]
        )

    def _fetch_reusable_examples_for_option(
        self,
        option: SelectiveSenseOption,
        *,
        terms: tuple[str, ...],
        source_ids: frozenset[str],
    ) -> list[_ReusableSelectiveExampleCandidate]:
        preserve_scripts = self.effective_difficulty == "beginner" and bool(self.beginner_forms.families(terms))
        deadline = _deadline_from_now(self.example_lookup_timeout_seconds)
        result = self.corpus_provider.lookup(
            CorpusExampleQuery(
                terms=terms,
                pos=option.pos_label,
                enabled_source_ids=source_ids,
                max_results=BEGINNER_POOL_LIMIT if self.effective_difficulty == "beginner" else MAX_EXAMPLES_PER_SENSE,
                selection_policy="chinese_beginner_v1" if self.effective_difficulty == "beginner" else "standard",
                preserve_script_distinctions=preserve_scripts,
                deadline_monotonic=deadline,
                log_prefix="selective-add",
                log_missing_indexes=True,
            )
        )
        candidates = [
            _ReusableSelectiveExampleCandidate(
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
        unique = _dedupe_reusable_examples(
            candidates, prefer_translation=self.effective_difficulty == "beginner",
            normalize_scripts=self.effective_difficulty == "beginner" and not preserve_scripts,
        )
        if self.effective_difficulty == "beginner":
            if self.beginner_ranker is None:
                raise RuntimeError("Chinese beginner ranking is not configured")
            order = self.beginner_ranker.rank(
                unique, target_forms=terms,
                deadline_monotonic=min(overall_deadline, time.monotonic() + 1.0),
            )
            unique = [unique[item.original_index] for item in order]
        return unique

    def _tatoeba_reusable_candidates(
        self,
        option: SelectiveSenseOption,
        *,
        terms: tuple[str, ...],
        preserve_scripts: bool,
        deadline_monotonic: float,
    ) -> list[_ReusableSelectiveExampleCandidate]:
        candidates: list[_ReusableSelectiveExampleCandidate] = []
        for term in terms:
            if self.effective_difficulty == "beginner":
                if time.monotonic() >= deadline_monotonic:
                    break
                batch = self.beginner_tatoeba_provider.find_candidates(term=term, pos=option.pos_label, preserve_script_distinctions=preserve_scripts, deadline_monotonic=deadline_monotonic)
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
                    _ReusableSelectiveExampleCandidate(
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

    def _generated_example_candidates(
        self,
        preview: SelectiveAddPreview,
        option: SelectiveSenseOption,
        *,
        pronunciation: str,
    ) -> list[SelectiveExampleCandidate]:
        task = LlmExampleTask(
            term=preview.primary or preview.term,
            primary=preview.primary,
            secondary=preview.secondary,
            part_of_speech=option.pos_label,
            sense_index=option.sense_index,
            definition=option.definition,
            pronunciation=pronunciation,
            current_example="",
            current_example_source="",
            notes="Selective split add-card example fallback. User must explicitly choose the result.",
        )
        try:
            generation = self.sense_fallback_provider.generate_examples(task)
            if generation.status != "ok" or not generation.candidates:
                return []
            judgement = self.sense_fallback_provider.judge_examples(task, generation)
            if judgement.status != "ok":
                return []
        except Exception:
            return []
        return [
            SelectiveExampleCandidate(
                option_id=f"{option.option_id}:llm{index}",
                text=candidate.zh,
                translation="",
                source_label=LLM_GENERATED_EXAMPLE_SOURCE,
                source_filter=SOURCE_LLM,
                example_source=LLM_GENERATED_EXAMPLE_SOURCE,
                example_flag=LLM_GENERATED_EXAMPLE_FLAG,
            )
            for index, candidate in enumerate(judgement.review_candidates)
        ]
