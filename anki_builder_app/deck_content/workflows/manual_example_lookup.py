"""Complete manual Chinese choices independently of shared Auto-Split retrieval."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleCandidate,
    CorpusExampleLookupProvider,
    CorpusExampleQuery,
    CorpusExampleSourceRegistry,
)
from anki_builder_app.content.examples.beginner import ChineseBeginnerExampleRanker
from anki_builder_app.content.examples.beginner_forms import (
    BeginnerFormPolicy,
    beginner_choices,
)
from anki_builder_app.content.examples.readability import chinese_beginner_fit
from anki_builder_app.content.learning_corpora.selection import LearningExampleSelection
from anki_builder_app.languages import LanguagePack
from anki_builder_app.languages.chinese.script import to_simplified

from .selective_add_examples import (
    MAX_BEGINNER_TATOEBA_CHOICES,
    SelectiveSenseExampleWorkflow,
)
from .selective_add_models import (
    MAX_EXAMPLES_PER_SENSE,
    SelectiveAddPreview,
    SelectiveExampleCandidate,
)
from .unsplit_example_lookup import UnsplitExampleLookup
from .unsplit_examples import unsplit_example_targets

LOGGER = logging.getLogger(__name__)
_SUPPLEMENT_LIMIT = 20
_SUPPLEMENT_SECONDS = 3.0


@dataclass(frozen=True)
class _Target:
    key: str
    option_prefix: str
    bundle_index: int
    pos: str
    definitions: tuple[str, ...]


@dataclass(frozen=True)
class ManualExampleLookup:
    """Own manual lookup completion; Auto-Split keeps its existing providers.

    Standard supplementation fills missing Beginner slots. Prepared learning
    sources can improve Beginner ordering, while Advanced keeps existing choices.
    """

    sense_lookup: SelectiveSenseExampleWorkflow
    whole_lookup: UnsplitExampleLookup
    language_pack: LanguagePack
    corpus_provider: CorpusExampleLookupProvider
    source_registry: CorpusExampleSourceRegistry
    ranker: ChineseBeginnerExampleRanker
    forms: BeginnerFormPolicy
    timeout_seconds: float
    learning: LearningExampleSelection

    def fetch_examples(
        self,
        preview: SelectiveAddPreview,
        selected_option_ids: tuple[str, ...],
    ) -> dict[str, tuple[SelectiveExampleCandidate, ...]]:
        groups = self.sense_lookup.fetch_examples(preview, selected_option_ids)
        targets = tuple(
            _Target(
                option.option_id,
                option.option_id,
                option.bundle_index,
                option.pos_label,
                (option.definition,),
            )
            for option in (preview.option_by_id(key) for key in selected_option_ids)
        )
        beginner = self.sense_lookup.effective_difficulty == "beginner"
        if beginner:
            groups = self._supplement(preview, groups, targets)
        return self._learning_choices(preview, groups, targets, beginner=beginner)

    def fetch_unsplit(
        self,
        preview: SelectiveAddPreview,
    ) -> dict[str, tuple[SelectiveExampleCandidate, ...]]:
        groups = self.whole_lookup.fetch(preview)
        targets = tuple(
            _Target(
                target.note_key,
                f"whole:{target.bundle_index}",
                target.bundle_index,
                target.pos_label,
                target.definitions,
            )
            for target in unsplit_example_targets(preview)
        )
        beginner = self.whole_lookup.effective_difficulty == "beginner"
        if beginner:
            groups = self._supplement(preview, groups, targets)
        return self._learning_choices(preview, groups, targets, beginner=beginner)

    def _learning_choices(
        self, preview: SelectiveAddPreview,
        groups: dict[str, tuple[SelectiveExampleCandidate, ...]],
        targets: tuple[_Target, ...], *, beginner: bool,
    ) -> dict[str, tuple[SelectiveExampleCandidate, ...]]:
        if self.language_pack.pack_id != "chinese" or self.timeout_seconds <= 0:
            return groups
        terms = tuple(self.language_pack.example_lookup_terms(preview.primary, preview.secondary, preview.term))
        families = self.forms.families(terms)
        deadline = time.monotonic() + min(2.0, self.timeout_seconds)
        completed = dict(groups)
        for target in sorted(targets, key=lambda item: bool(groups[item.key])):
            context = self.forms.context(
                preview.bundles[target.bundle_index] if target.bundle_index < len(preview.bundles) else None,
                target.definitions, families,
            )
            completed[target.key] = self.learning.merge(
                groups[target.key], terms=terms, pos=target.pos, context=context,
                prefix=target.option_prefix, beginner=beginner,
                deadline_monotonic=deadline, limit=MAX_EXAMPLES_PER_SENSE,
            )
        return completed

    def _supplement(
        self,
        preview: SelectiveAddPreview,
        groups: dict[str, tuple[SelectiveExampleCandidate, ...]],
        targets: tuple[_Target, ...],
    ) -> dict[str, tuple[SelectiveExampleCandidate, ...]]:
        sparse = [
            target
            for target in targets
            if len(groups[target.key]) < MAX_EXAMPLES_PER_SENSE
        ]
        source_ids = (
            self.source_registry.source_ids_for_add_card_auto()
            & self.source_registry.source_ids_for_edit_filter("all")
        )
        if not sparse or not source_ids or self.timeout_seconds <= 0:
            return groups
        terms = tuple(
            self.language_pack.example_lookup_terms(
                preview.primary,
                preview.secondary,
                preview.term,
            )
        )
        if not terms:
            return groups
        deadline = time.monotonic() + min(_SUPPLEMENT_SECONDS, self.timeout_seconds)
        families = self.forms.families(terms)
        # Terms and source set are shared by this request. Cache even misses;
        # multiple senses/entries of one POS must not repeat the same search.
        pools: dict[str, tuple[CorpusExampleCandidate, ...]] = {}
        completed = dict(groups)
        for target in sorted(sparse, key=lambda item: bool(groups[item.key])):
            if target.pos not in pools:
                if time.monotonic() >= deadline:
                    continue
                pools[target.pos] = self._standard_pool(
                    terms, target.pos, source_ids, deadline
                )
            context = self.forms.context(
                preview.bundles[target.bundle_index]
                if target.bundle_index < len(preview.bundles)
                else None,
                target.definitions,
                families,
            )
            additions = [
                SelectiveExampleCandidate(
                    option_id=f"{target.option_prefix}:fallback{index}",
                    text=candidate.text,
                    translation=candidate.translation,
                    source_label=candidate.source or candidate.source_id,
                    source_filter=candidate.source_id,
                    example_source=candidate.example_source,
                    example_flag=candidate.example_flag,
                    difficulty_note=(
                        "Best available — this example may be harder than Beginner."
                        if not chinese_beginner_fit(candidate.text)
                        else ""
                    ),
                )
                for index, candidate in enumerate(pools[target.pos])
            ]
            seen = {to_simplified(row.text.strip()) for row in groups[target.key]}
            additions = [
                row for row in additions if to_simplified(row.text.strip()) not in seen
            ]
            eligible = beginner_choices(
                additions,
                context,
                limit=MAX_EXAMPLES_PER_SENSE - len(groups[target.key]),
                tatoeba_limit=MAX_BEGINNER_TATOEBA_CHOICES,
            )
            completed[target.key] = (*groups[target.key], *eligible)
        LOGGER.info(
            "Beginner example supplement searches=%d added=%d",
            len(pools),
            sum(len(completed[key]) - len(rows) for key, rows in groups.items()),
        )
        return completed

    def _standard_pool(
        self,
        terms: tuple[str, ...],
        pos: str,
        source_ids: frozenset[str],
        deadline: float,
    ) -> tuple[CorpusExampleCandidate, ...]:
        try:
            result = self.corpus_provider.lookup(
                CorpusExampleQuery(
                    terms=terms,
                    pos=pos,
                    enabled_source_ids=source_ids,
                    max_results=_SUPPLEMENT_LIMIT,
                    deadline_monotonic=deadline,
                    selection_policy="standard",
                    validation_mode="standard",
                    log_prefix="beginner-supplement",
                )
            )
            candidates = tuple(
                row
                for row in result.candidates[:_SUPPLEMENT_LIMIT]
                if row.text.strip()
                and row.source_id in source_ids
                and not row.requires_review_before_auto_apply
            )
            order = self.ranker.rank(
                candidates, target_forms=terms, deadline_monotonic=deadline
            )
            return tuple(candidates[item.original_index] for item in order)
        except Exception as exc:
            # Supplementation must never turn an otherwise usable chooser into
            # a failed operation. Existing provider events retain failure detail.
            LOGGER.warning(
                "Beginner example supplement unavailable failure=%s", type(exc).__name__
            )
            return ()
