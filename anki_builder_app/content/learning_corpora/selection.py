"""Manual-only quality-first integration; no model generation or Auto-Split lookup."""

from __future__ import annotations

from dataclasses import dataclass, replace
from collections import Counter
from itertools import zip_longest
import logging
import time
from typing import Protocol

from anki_builder_app.content.examples.beginner import ChineseBeginnerExampleRanker
from anki_builder_app.content.examples.beginner_forms import BeginnerFormContext
from anki_builder_app.content.examples.readability import chinese_beginner_fit
from anki_builder_app.deck_content.workflows.selective_add_models import SelectiveExampleCandidate
from anki_builder_app.languages.chinese.script import to_simplified
from anki_builder_app.observability.provider_events import ProviderEventContext, ProviderEventSink

from .index import LearningCorpusIndex, sentence_identity
from .eligibility import target_pos_matches
from .duplicates import group_learning_sentences
from .frequencies import CachedManualFrequencies
from .models import SOURCE_BY_ID

LOGGER = logging.getLogger(__name__)
LEARNING_EVENT_CONTEXT = ProviderEventContext("", "chinese", "", "manual_learning_corpora")


class SentenceTagger(Protocol):
    def pos_tag_sentence(self, sentence: str, *, deadline_monotonic: float | None = None) -> list[tuple[str, str]]: ...


@dataclass(frozen=True)
class _Rankable:
    text: str
    translation: str
    ref: str = ""


@dataclass(frozen=True)
class LearningExampleSelection:
    index: LearningCorpusIndex
    tagger: SentenceTagger
    ranker: ChineseBeginnerExampleRanker
    events: ProviderEventSink
    cached_frequencies: CachedManualFrequencies

    def merge(
        self, existing: tuple[SelectiveExampleCandidate, ...], *, terms: tuple[str, ...],
        pos: str, context: BeginnerFormContext, prefix: str, beginner: bool,
        deadline_monotonic: float, limit: int, source_ids: frozenset[str] | None = None,
    ) -> tuple[SelectiveExampleCandidate, ...]:
        """Keep originals and IDs; source preference cannot bridge a >.025 quality gap.

        POS and dictionary spelling are evidence, not semantic sense verification.
        The user still reviews the sentence; no new source is auto-applied here.
        """
        started = time.monotonic()
        retrieved: Counter[str] = Counter()
        eligible: Counter[str] = Counter()
        reasons: Counter[str] = Counter()
        duplicate_records = 0
        enriched_existing = 0
        analyzed = 0
        result = existing
        try:
            if time.monotonic() >= deadline_monotonic:
                reasons["deadline_exhausted"] += 1
                return existing
            if not beginner and len(existing) >= limit:
                reasons["existing_list_full"] += 1
                return existing
            pool = self.index.lookup(
                terms, deadline_monotonic=deadline_monotonic,
                prefer_low_levels=beginner, source_ids=source_ids,
            )
            retrieved.update(row.source_id for row in pool)
            if not pool:
                reasons["deadline_exhausted" if time.monotonic() >= deadline_monotonic else "no_candidates"] += 1
            admissible = tuple(row for row in pool if context.evidence(row.text) != 2)
            if len(admissible) != len(pool):
                reasons["conflicting_form"] += len(pool) - len(admissible)
            groups = group_learning_sentences(admissible, context)
            duplicate_records = len(admissible) - len(groups)
            combined = list(existing)
            existing_keys = {to_simplified(row.text.strip()): i for i, row in enumerate(existing)}
            boosts: dict[int, float] = {}
            fresh = []
            for group in groups:
                index = existing_keys.get(group.key)
                if index is None:
                    fresh.append(group)
                    continue
                duplicate_records += 1
                label = group.source_label(prefix=combined[index].source_label)
                enriched_existing += int(label != combined[index].source_label)
                combined[index] = replace(combined[index], source_label=label)
                boosts[index] = group.beginner_preference
            # Fair bounded interleave: an abundant source cannot consume every tag attempt.
            sources = sorted((source for source in self.index.source_ids
                              if source_ids is None or source in source_ids), key=lambda source: (
                {"hsk19": 0, "hsk-annotated": 1}.get(source, 2) if beginner else 0, source,
            ))
            queues = [[group for group in fresh if group.representative.source_id == source] for source in sources]
            interleaved = (group for batch in zip_longest(*queues) for group in batch if group is not None)
            normalized_terms = tuple(dict.fromkeys(to_simplified(term) for term in terms if term))
            for group in interleaved:
                if analyzed >= 20:
                    break
                if time.monotonic() >= deadline_monotonic:
                    reasons["deadline_exhausted"] += 1
                    break
                row = group.representative
                analyzed += 1
                tagged = self.tagger.pos_tag_sentence(group.key, deadline_monotonic=deadline_monotonic)
                if time.monotonic() >= deadline_monotonic:
                    reasons["deadline_exhausted"] += 1
                    break
                if not target_pos_matches(tagged, group.key, normalized_terms, pos):
                    reasons["analysis_unavailable" if not tagged else "token_pos_rejected"] += 1
                    continue
                source = SOURCE_BY_ID[row.source_id]
                boosts[len(combined)] = group.beginner_preference
                combined.append(SelectiveExampleCandidate(
                    option_id=f"{prefix}:learning:{sentence_identity(row)}", text=row.text,
                    translation=row.translation, source_label=group.source_label(), source_filter=row.source_id,
                    example_source="corpus",
                    # The flag is visible on Anki cards. Keep attribution compact;
                    # exact input location, original text and preparation stay in the index.
                    example_flag=f"{source.label} · {source.attribution.partition(';')[0]} · excerpt · {source.url}",
                    difficulty_note=("Best available — this example may be harder than Beginner."
                                     if beginner and not chinese_beginner_fit(row.text) else ""),
                ))
                eligible[row.source_id] += 1
            if not beginner or (len(combined) == len(existing) and not any(boosts.values())):
                result = tuple(combined[:limit])
                return result
            ranker = (replace(self.ranker, frequencies=self.cached_frequencies)
                      if len(combined) == len(existing) else self.ranker)
            ranked = ranker.rank(
                [_Rankable(row.text, row.translation) for row in combined],
                target_forms=terms, deadline_monotonic=deadline_monotonic,
            )
            # A source preference operates within form-evidence and defect tiers.
            scores = {item.original_index: item for item in ranked}
            ordered = sorted(range(len(combined)), key=lambda i: (
                context.evidence(combined[i].text), scores[i].clear_defect,
                -(scores[i].score + boosts.get(i, 0.0)), i,
            ))
            result = tuple(combined[i] for i in ordered[:limit])
            return result
        except Exception as exc:
            reasons["provider_failure"] += 1
            LOGGER.warning("Manual learning corpus unavailable failure=%s", type(exc).__name__)
            return existing
        finally:
            returned = Counter(row.source_filter for row in result if ":learning:" in row.option_id)
            details = {
                "retrieved": dict(retrieved), "eligible": dict(eligible),
                "returned": dict(returned), "reasons": dict(reasons),
                "duplicate_records": duplicate_records, "enriched_existing": enriched_existing,
                "analyzed_sentences": analyzed,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            }
            try:
                self.events.record("learning_corpora.lookup", context=LEARNING_EVENT_CONTEXT, details=details)
            except Exception as exc:
                LOGGER.warning("Manual learning diagnostic unavailable failure=%s", type(exc).__name__)
