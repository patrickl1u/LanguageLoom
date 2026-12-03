"""Pure, deterministic ranking of corpus candidates across senses."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from .identity import normalize_identity_text, normalize_sentence
from .models import AutoSplitCorpusCandidate, AutoSplitSenseInput


_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'-]*")
_PAREN_LABEL_RE = re.compile(r"\(([^)]{1,80})\)")
_FALSE_AFFINITY_PATTERNS = {
    "advance": (re.compile(r"\bin\s+advance\b", re.IGNORECASE),),
}
_AFFINITY_LABEL_MARKERS = {
    "archaic",
    "cantonese",
    "chiefly",
    "classifier",
    "classical",
    "colloquial",
    "dialect",
    "dialectal",
    "ergative",
    "figurative",
    "grammar",
    "historical",
    "hong kong",
    "hokkien",
    "intransitive",
    "law",
    "literary",
    "mainland china",
    "malaysia",
    "neologism",
    "obsolete",
    "penang",
    "singapore",
    "slang",
    "southern min",
    "taiwanese",
    "transitive",
}
_AFFINITY_STOP_WORDS = {
    "a",
    "an",
    "and",
    "as",
    "be",
    "by",
    "certain",
    "chiefly",
    "etc",
    "for",
    "from",
    "in",
    "is",
    "it",
    "kind",
    "mainly",
    "not",
    "of",
    "on",
    "or",
    "one",
    "ones",
    "out",
    "over",
    "particular",
    "specifically",
    "than",
    "that",
    "their",
    "there",
    "these",
    "this",
    "those",
    "someone",
    "something",
    "the",
    "to",
    "type",
    "use",
    "used",
    "usually",
    "with",
    "what",
    "when",
    "where",
    "which",
    "who",
    "whom",
    "whose",
    "without",
}


@dataclass(frozen=True, slots=True)
class RankedAutoSplitCandidate:
    sense_id: str
    candidate: AutoSplitCorpusCandidate
    rank_score: float
    affinity_score: float


def rank_candidates_for_sense(
    sense: AutoSplitSenseInput,
    candidates: Sequence[AutoSplitCorpusCandidate],
    *,
    source_order: Sequence[str],
    definition_affinity_weight: float,
) -> tuple[RankedAutoSplitCandidate, ...]:
    """Rank candidates with optional, bounded definition/translation affinity."""

    source_positions = {source_id: index for index, source_id in enumerate(source_order)}
    ranked = []
    for candidate in candidates:
        affinity_score = _definition_affinity(
            sense.definition,
            candidate.translation,
        )
        ranked.append(
            RankedAutoSplitCandidate(
                sense_id=sense.sense_id,
                candidate=candidate,
                rank_score=(
                    float(candidate.score)
                    + affinity_score * definition_affinity_weight
                ),
                affinity_score=affinity_score,
            )
        )
    ranked.sort(
        key=lambda value: (
            -value.rank_score,
            source_positions.get(value.candidate.source_id, len(source_positions)),
            normalize_sentence(value.candidate.sentence),
            value.candidate.source_ref,
        )
    )
    return tuple(ranked)


def choose_candidates_for_senses(
    senses: Sequence[AutoSplitSenseInput],
    candidates: Sequence[AutoSplitCorpusCandidate],
    *,
    source_order: Sequence[str],
    definition_affinity_weight: float,
) -> tuple[RankedAutoSplitCandidate, ...]:
    """Choose one stable, sibling-unique candidate for each sense when possible."""

    selected: list[RankedAutoSplitCandidate] = []
    used_sentences: set[str] = set()
    for sense in sorted(senses, key=lambda value: value.preview_order):
        for ranked in rank_candidates_for_sense(
            sense,
            candidates,
            source_order=source_order,
            definition_affinity_weight=definition_affinity_weight,
        ):
            key = normalize_sentence(ranked.candidate.sentence)
            if key not in used_sentences:
                selected.append(ranked)
                used_sentences.add(key)
                break
    return tuple(selected)


def _definition_affinity(
    definition: str,
    translation: str,
) -> float:
    """Port the frozen confirmed-preview English affinity without making it a gate."""

    definition_terms = _affinity_terms(_definition_text_for_affinity(definition))
    if not definition_terms:
        return 0.0
    translation_terms = _affinity_terms(translation)
    overlap = tuple(
        word
        for word in sorted(definition_terms & translation_terms)
        if not _is_false_affinity_word(word, translation)
    )
    return min(len(overlap) * 3.0, 12.0)


def _definition_text_for_affinity(definition: str) -> str:
    def replace(match: re.Match[str]) -> str:
        parenthetical = " ".join(match.group(1).split())
        normalized = parenthetical.casefold()
        if normalized.startswith("classifier:"):
            return " "
        if any(
            re.search(rf"\b{re.escape(marker)}\b", normalized)
            for marker in _AFFINITY_LABEL_MARKERS
        ):
            return " "
        return match.group(0)

    return _PAREN_LABEL_RE.sub(replace, definition)


def _affinity_terms(value: str) -> set[str]:
    return {
        normalized
        for word in _WORD_RE.findall(value)
        if len(normalized := _normalize_english_word(word)) >= 3
        and normalized not in _AFFINITY_STOP_WORDS
    }


def _normalize_english_word(word: str) -> str:
    normalized = normalize_identity_text(word).strip("'")
    if normalized.endswith("'s"):
        normalized = normalized[:-2]
    if len(normalized) > 5 and normalized.endswith("ing"):
        root = normalized[:-3]
        if len(root) >= 2 and root[-1] == root[-2]:
            root = root[:-1]
        return root
    if len(normalized) > 4 and normalized.endswith("ied"):
        return normalized[:-3] + "y"
    if normalized.endswith("eed"):
        return normalized
    if len(normalized) > 4 and normalized.endswith("ed"):
        root = normalized[:-2]
        if len(root) >= 2 and root[-1] == root[-2]:
            root = root[:-1]
        return root
    if len(normalized) > 4 and normalized.endswith("ies"):
        return normalized[:-3] + "y"
    if len(normalized) > 4 and normalized.endswith("es"):
        return normalized[:-2]
    return normalized


def _is_false_affinity_word(word: str, translation: str) -> bool:
    return any(
        pattern.search(translation)
        for pattern in _FALSE_AFFINITY_PATTERNS.get(word, ())
    )
