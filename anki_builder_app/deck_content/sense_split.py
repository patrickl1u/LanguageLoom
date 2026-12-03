"""Pure helpers for previewing and building one card per definition sense."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, replace
from typing import Iterable, Literal, Protocol, Sequence

from anki_builder_app.deck_content.schema import parse_note_key, build_note_key, note_key_etymology


NOTE_KEY_SEPARATOR = "\u241f"
SENSE_SPLIT_PREVIEW_TAG = "sense-split-preview"
SENSE_SPLIT_WILL_SPLIT_TAG = "sense-split-will-split"
SENSE_SPLIT_SKIPPED_POS_TAG = "sense-split-skipped-pos"
SENSE_SPLIT_SINGLE_TAG = "sense-split-single"
SENSE_NOTE_KEY_PREFIX = "s"

PREVIEW_TAG = SENSE_SPLIT_PREVIEW_TAG
WILL_SPLIT_TAG = SENSE_SPLIT_WILL_SPLIT_TAG
SINGLE_SENSE_TAG = SENSE_SPLIT_SINGLE_TAG

_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_NUMBERED_RE = re.compile(r"(?:^|\n)\s*(\d+)[.)]\s+")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'-]*")
_PAREN_LABEL_RE = re.compile(r"\(([^)]{1,80})\)")
_LEADING_LABEL_RE = re.compile(
    r"^\s*(archaic|obsolete|classical(?: chinese)?|dialectal)\b",
    re.IGNORECASE,
)
_TRANSCRIPTION_RE = re.compile(r"\bused in transcription\b", re.IGNORECASE)
_SURNAME_RE = re.compile(r"^(?:a\s+)?surname\b|\ba surname\b", re.IGNORECASE)
_FALSE_AFFINITY_PATTERNS = {
    "advance": (
        re.compile(r"\bin\s+advance\b", re.IGNORECASE),
    ),
}

_LOW_VALUE_LABELS = (
    "archaic",
    "obsolete",
    "classical chinese",
    "classical",
    "xiang",
    "hokkien",
    "cantonese",
    "min nan",
    "teochew",
    "wu",
    "gan",
    "hakka",
    "taiwanese",
)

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

SenseDecisionName = Literal["keep", "review", "drop"]


class ScoredExample(Protocol):
    """Minimal scored-example shape accepted by sense selection."""

    score: float
    reasons: tuple[str, ...]
    zh: str
    en: str
    source: str


@dataclass(frozen=True)
class DefinitionSense:
    """One deterministic definition sense."""

    sense_index: int
    definition: str


@dataclass(frozen=True)
class SenseCardCandidate:
    """One proposed note identity for a split sense."""

    sense_index: int
    definition: str
    current_note_key: str
    note_key: str
    preview_tags: tuple[str, ...]
    split_disabled_reason: str = ""


@dataclass(frozen=True)
class SenseExampleCandidate:
    """One scored example sentence candidate."""

    zh: str
    en: str = ""
    source: str = ""
    score: float = 0.0
    scorer_reasons: tuple[str, ...] = ()
    ref: str = ""
    lookup_term: str = ""
    corpus_group: str = ""
    kind: str = "strict"
    tag: str = ""
    reason: str = ""
    affinity_score: float = 0.0
    affinity_reason: str = ""
    has_definition_affinity: bool = False
    rank_score: float = 0.0


@dataclass(frozen=True)
class SenseExampleChoice:
    """Chosen and displayed examples for one sense."""

    sense_index: int
    chosen: SenseExampleCandidate | ScoredExample | None
    candidates: tuple[SenseExampleCandidate, ...] = ()
    reused: bool = False
    score: float | None = None
    affinity_score: float = 0.0
    reason: str = ""


@dataclass(frozen=True)
class SenseDecision:
    """Preview-only keep/review/drop decision for one split definition sense."""

    sense: DefinitionSense
    decision: SenseDecisionName
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class NearbyPosEvidence:
    """Preview evidence that examples exist but fail the current card POS."""

    raw_scored_candidates: int
    rejected_pos_tags: dict[str, int]
    related_pos_labels: tuple[str, ...] = ()


def split_definition_senses(definitions: str | Iterable[str]) -> tuple[DefinitionSense, ...]:
    """Return stable candidate senses from a definition list or rendered field."""

    if isinstance(definitions, str):
        raw_items = _split_definition_text(definitions)
    else:
        raw_items = []
        for value in definitions:
            raw_items.extend(_split_definition_text(str(value)))

    senses: list[DefinitionSense] = []
    seen: set[str] = set()
    for raw in raw_items:
        text = _clean_definition(raw)
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        signature = _definition_signature(text)
        if signature and any(_definition_signatures_equivalent(signature, existing) for existing in seen):
            continue
        seen.add(key)
        if signature:
            seen.add(signature)
        senses.append(DefinitionSense(sense_index=len(senses) + 1, definition=text))
    return tuple(senses)


def build_sense_card_candidates(
    *,
    current_note_key: str,
    traditional: str,
    pos_key: str,
    pinyin: str,
    simplified: str = "",
    senses: Sequence[DefinitionSense] | None = None,
    definitions: Sequence[str] | str | None = None,
) -> tuple[SenseCardCandidate, ...]:
    """Return proposed note keys for split senses."""

    base_key = build_base_note_key(
        trad=traditional, simp=simplified, pos_key=pos_key, pinyin=pinyin,
        etymology_number=note_key_etymology(current_note_key),
    )
    if not current_note_key:
        current_note_key = base_key

    split_disabled_reason = sense_split_disabled_reason(pos_key)
    if split_disabled_reason:
        definition_text = combined_definition_text(definitions or [sense.definition for sense in senses or ()])
        return (
            SenseCardCandidate(
                sense_index=1,
                definition=definition_text,
                current_note_key=current_note_key,
                note_key=base_key,
                preview_tags=(SENSE_SPLIT_PREVIEW_TAG, SENSE_SPLIT_SKIPPED_POS_TAG),
                split_disabled_reason=split_disabled_reason,
            ),
        )

    split_senses = tuple(senses or split_definition_senses(definitions or ()))
    multi_sense = len(split_senses) > 1
    preview_tags = (SENSE_SPLIT_PREVIEW_TAG, SENSE_SPLIT_WILL_SPLIT_TAG) if multi_sense else (
        SENSE_SPLIT_PREVIEW_TAG,
        SENSE_SPLIT_SINGLE_TAG,
    )

    candidates: list[SenseCardCandidate] = []
    for sense in split_senses:
        note_key = build_sense_note_key(base_key, sense.sense_index) if multi_sense else base_key
        candidates.append(
            SenseCardCandidate(
                sense_index=sense.sense_index,
                definition=sense.definition,
                current_note_key=current_note_key,
                note_key=note_key,
                preview_tags=preview_tags,
            )
        )
    return tuple(candidates)


def sense_split_disabled_reason(pos_key: str) -> str:
    """Return a reason when a POS should stay as the existing unsplit card."""

    if normalize_pos_key(pos_key) == "character":
        return "sense splitting disabled for Character POS"
    return ""


def combined_definition_text(definitions: Sequence[str] | str) -> str:
    """Return one readable definition field for POS entries that should not split."""

    if isinstance(definitions, str):
        senses = split_definition_senses(definitions)
        if senses:
            return " | ".join(sense.definition for sense in senses)
        return _clean_definition(definitions)
    return " | ".join(
        cleaned
        for definition in definitions
        if (cleaned := _clean_definition(definition))
    )


def choose_examples_for_senses(
    senses: Sequence[DefinitionSense],
    candidates: Sequence[ScoredExample],
    *,
    show_candidates: int = 5,
    definition_affinity_weight: float = 0.0,
    max_diversity_loss: float = 8.0,
    candidate_group_order: Sequence[str] = ("general", "literary", "zhwiki", "tatoeba"),
    prefer_candidate_group_order: bool = False,
    require_affinity_for_multi_sense: bool = False,
) -> tuple[SenseExampleChoice, ...]:
    """Choose high-quality, mostly distinct examples for each sense."""

    used_zh: set[str] = set()
    choices: list[SenseExampleChoice] = []
    for sense in senses:
        ranked = _rank_candidates(
            (
                _candidate_with_affinity(
                    candidate,
                    sense.definition,
                    definition_affinity_weight=definition_affinity_weight,
                )
                for candidate in candidates
                if str(candidate.zh).strip()
            ),
            candidate_group_order=candidate_group_order,
            prefer_candidate_group_order=prefer_candidate_group_order,
        )
        if require_affinity_for_multi_sense and len(senses) > 1:
            ranked = tuple(candidate for candidate in ranked if candidate.affinity_score > 0)

        chosen = _choose_distinct_candidate(ranked, used_zh, max_diversity_loss=max_diversity_loss)
        reused = bool(chosen and chosen.zh in used_zh)
        if chosen:
            used_zh.add(chosen.zh)
        visible = _balanced_candidates(ranked, show_candidates, candidate_group_order)
        reason = chosen.affinity_reason if chosen else "no scored examples available"
        if not chosen and candidates and require_affinity_for_multi_sense and len(senses) > 1:
            reason = "no scored examples matched this definition sense"
        choices.append(
            SenseExampleChoice(
                sense_index=sense.sense_index,
                chosen=chosen,
                candidates=visible,
                reused=reused,
                score=chosen.rank_score if chosen else None,
                affinity_score=chosen.affinity_score if chosen else 0.0,
                reason=_choice_reason(chosen, reused, reason),
            )
        )
    return tuple(choices)


def evaluate_sense_decisions(
    senses: Sequence[DefinitionSense],
    chosen_examples: Sequence[SenseExampleChoice],
    nearby_pos_evidence: NearbyPosEvidence | None = None,
    min_multi_sense_keep_affinity: float = 6.0,
) -> tuple[SenseDecision, ...]:
    """Return preview-only keep/review/drop decisions with auditable reasons."""

    examples_by_index = {item.sense_index: item for item in chosen_examples}
    is_multi_sense = len(senses) > 1
    decisions: list[SenseDecision] = []
    for sense in senses:
        explicit_drop_reasons = low_value_sense_reasons(sense.definition)
        if explicit_drop_reasons:
            decisions.append(
                SenseDecision(
                    sense=sense,
                    decision="drop",
                    reasons=tuple(explicit_drop_reasons),
                )
            )
            continue

        chosen = examples_by_index.get(sense.sense_index)
        if chosen and chosen.chosen is not None:
            if is_multi_sense and chosen.affinity_score < min_multi_sense_keep_affinity:
                decisions.append(
                    SenseDecision(
                        sense=sense,
                        decision="review",
                        reasons=(
                            "weak sense evidence: single-keyword English overlap in multi-sense entry",
                            chosen.reason,
                        ),
                    )
                )
                continue
            decisions.append(
                SenseDecision(
                    sense=sense,
                    decision="keep",
                    reasons=("matched scored corpus example",),
                )
            )
            continue

        reason = "no matched corpus example"
        if chosen and chosen.reason:
            reason = chosen.reason
        if nearby_pos_evidence and nearby_pos_evidence.raw_scored_candidates:
            reason = nearby_pos_reason(nearby_pos_evidence)
        if is_multi_sense:
            decisions.append(SenseDecision(sense=sense, decision="review", reasons=(reason,)))
        else:
            decisions.append(
                SenseDecision(
                    sense=sense,
                    decision="review",
                    reasons=(reason if nearby_pos_evidence else "single-sense entry without matched corpus example",),
                )
            )
    return tuple(decisions)


def nearby_pos_reason(evidence: NearbyPosEvidence) -> str:
    """Return a compact review reason for examples rejected only by POS filtering."""

    parts = [f"{evidence.raw_scored_candidates} scored corpus candidates rejected by POS filter"]
    if evidence.rejected_pos_tags:
        tags = ", ".join(f"{tag}:{count}" for tag, count in sorted(evidence.rejected_pos_tags.items()))
        parts.append(f"observed tags {tags}")
    if evidence.related_pos_labels:
        parts.append("related POS evidence: " + ", ".join(evidence.related_pos_labels))
    return "; ".join(parts)


def low_value_sense_reasons(definition: str) -> list[str]:
    """Return explicit label reasons that make a sense a drop candidate."""

    reasons: list[str] = []
    leading = _LEADING_LABEL_RE.search(definition)
    if leading:
        reasons.append(f"low-value label: {leading.group(1)}")
    for parenthetical in _PAREN_LABEL_RE.findall(definition):
        normalized = parenthetical.casefold()
        for label in _LOW_VALUE_LABELS:
            if re.search(rf"\b{re.escape(label)}\b", normalized, re.IGNORECASE):
                display = _display_label(label)
                reason = f"low-value label: {display}"
                if reason not in reasons:
                    reasons.append(reason)
    if _TRANSCRIPTION_RE.search(definition):
        reasons.append("transcription-only sense")
    if _SURNAME_RE.search(definition):
        reasons.append("surname-only sense")
    return reasons


def definition_affinity(definition: str, example_en: str) -> tuple[float, str]:
    """Return deterministic English definition/example overlap for sense audit metadata."""

    definition_words = _content_words(_definition_text_for_affinity(definition))
    if not definition_words:
        return 0.0, "no definition keywords"
    example_words = _content_words(example_en)
    overlap = [
        word
        for word in sorted(definition_words & example_words)
        if not _is_false_affinity_word(word, example_en)
    ]
    if not overlap:
        return 0.0, "no definition/example keyword overlap"
    capped = overlap[:4]
    return min(len(overlap) * 3.0, 12.0), "definition/example overlap: " + ", ".join(capped)


def build_base_note_key(
    *, trad: str, simp: str, pos_key: str, pinyin: str, etymology_number: int = 0,
) -> str:
    """Return the current word/POS/pinyin note-key shape."""

    return build_note_key(
        trad, simp, normalize_pos_key(pos_key), pinyin,
        etymology_number=etymology_number,
    )


def equivalent_base_note_keys(base_note_key: str) -> tuple[str, ...]:
    """Return base-key variants that represent the same word/POS/pronunciation identity."""

    value = str(base_note_key or "").strip()
    parts = parse_note_key(value)
    if parts is None or parts.sense:
        return (value,) if value else ()

    trad, simp, pos_key, pinyin = (
        parts.traditional, parts.simplified, parts.pos, parts.reading,
    )
    variants = [
        value,
        build_base_note_key(
            trad=trad,
            simp=simp,
            pos_key=pos_key,
            pinyin=pinyin,
            etymology_number=parts.etymology,
        ),
    ]
    if trad and (not simp or simp == trad):
        variants.append(replace(parts, simplified="", pos=normalize_pos_key(pos_key)).render())
        variants.append(replace(parts, simplified=trad, pos=normalize_pos_key(pos_key)).render())
    return tuple(dict.fromkeys(variants))


def build_sense_note_key(base_note_key: str, sense_index: int) -> str:
    """Append a deterministic positive sense index to a base note key."""

    if sense_index < 1:
        raise ValueError("sense_index must be positive")
    return NOTE_KEY_SEPARATOR.join([base_note_key.strip(), f"{SENSE_NOTE_KEY_PREFIX}{sense_index}"])


def equivalent_sense_note_keys(note_key: str) -> tuple[str, ...]:
    """Return strict sense-key variants for equivalent base keys."""

    sense_index = split_sense_index(note_key)
    if sense_index is None:
        return equivalent_base_note_keys(note_key)
    return tuple(
        build_sense_note_key(base_key, sense_index)
        for base_key in equivalent_base_note_keys(split_family_base_key(note_key))
    )


def canonical_note_key_identity(note_key: str) -> str:
    """Return a comparison identity for current and legacy note-key aliases."""

    value = str(note_key or "").strip()
    sense_index = split_sense_index(value)
    base_note_key = split_family_base_key(value) if sense_index is not None else value
    parts = parse_note_key(base_note_key)
    if parts is None:
        return value
    canonical_base = build_base_note_key(
        trad=parts.traditional,
        simp=parts.simplified,
        pos_key=parts.pos,
        pinyin=parts.reading,
        etymology_number=parts.etymology,
    )
    if sense_index is None:
        return canonical_base
    return build_sense_note_key(canonical_base, sense_index)


def matching_note_keys(
    existing_keys: Iterable[str],
    requested_keys: Iterable[str],
) -> tuple[str, ...]:
    """Return persisted keys sharing a canonical identity with requested keys."""

    requested_identities = {
        canonical_note_key_identity(key)
        for key in requested_keys
        if str(key or "").strip()
    }
    return tuple(
        key
        for key in existing_keys
        if canonical_note_key_identity(key) in requested_identities
    )


def split_sense_index(note_key: str) -> int | None:
    """Return the strict sense suffix from a note key, when present."""

    parts = parse_note_key(str(note_key or ""))
    return parts.sense or None if parts else None


def is_strict_sense_key(note_key: str) -> bool:
    """Return whether a note key has a strict positive sense suffix."""

    return split_sense_index(note_key) is not None


def split_family_base_key(note_key: str) -> str:
    """Return the base family key for a strict sense key, or the stripped input."""

    value = str(note_key or "").strip()
    parts = parse_note_key(value)
    return replace(parts, sense=0).render() if parts else value


def strict_sibling_keys(existing_keys: Iterable[str], base_note_key: str) -> tuple[str, ...]:
    """Return existing strict sibling keys for one base family key."""

    base_identity = canonical_note_key_identity(base_note_key)
    siblings = [
        key
        for key in existing_keys
        if is_strict_sense_key(key)
        and canonical_note_key_identity(split_family_base_key(key)) == base_identity
    ]
    return tuple(sorted(siblings, key=lambda key: split_sense_index(key) or 0))


def normalize_pos_key(pos: str) -> str:
    """Normalize POS keys the same way card builders do."""

    return re.sub(r"[\s_]+", "-", str(pos or "").strip().lower())


def _rank_candidates(
    candidates: Iterable[SenseExampleCandidate],
    *,
    candidate_group_order: Sequence[str],
    prefer_candidate_group_order: bool,
) -> tuple[SenseExampleCandidate, ...]:
    if prefer_candidate_group_order:
        return tuple(
            sorted(
                candidates,
                key=lambda item: (
                    _group_rank(item.corpus_group, candidate_group_order),
                    -item.rank_score,
                    -item.score,
                    len(item.zh),
                ),
            )
        )
    return tuple(
        sorted(
            candidates,
            key=lambda item: (-item.rank_score, -item.score, len(item.zh)),
        )
    )


def _balanced_candidates(
    ranked: Sequence[SenseExampleCandidate],
    limit: int,
    candidate_group_order: Sequence[str],
) -> tuple[SenseExampleCandidate, ...]:
    if limit <= 0 or not ranked:
        return ()
    selected: list[SenseExampleCandidate] = []
    selected_ids: set[int] = set()
    groups = [*candidate_group_order, ""]
    while len(selected) < limit:
        before = len(selected)
        for group in groups:
            for index, candidate in enumerate(ranked):
                if index in selected_ids:
                    continue
                if group and candidate.corpus_group != group:
                    continue
                if not group and candidate.corpus_group in candidate_group_order:
                    continue
                selected.append(candidate)
                selected_ids.add(index)
                break
            if len(selected) >= limit:
                break
        if len(selected) == before:
            break
    return tuple(selected)


def _group_rank(group: str, candidate_group_order: Sequence[str]) -> int:
    try:
        return list(candidate_group_order).index(group)
    except ValueError:
        return len(candidate_group_order)


def _split_definition_text(text: str) -> list[str]:
    normalized = html.unescape(_BR_RE.sub("\n", str(text or "")))
    normalized = re.sub(r"<[^>]+>", "", normalized)
    numbered_matches = list(_NUMBERED_RE.finditer(normalized))
    if numbered_matches:
        items: list[str] = []
        for index, match in enumerate(numbered_matches):
            start = match.end()
            end = numbered_matches[index + 1].start() if index + 1 < len(numbered_matches) else len(normalized)
            items.append(normalized[start:end])
        return items
    if " | " in normalized:
        return normalized.split(" | ")
    return [normalized]


def _clean_definition(text: str) -> str:
    cleaned = html.unescape(str(text))
    cleaned = re.sub(r"<[^>]+>", "", cleaned)
    cleaned = re.sub(r"^\s*\d+[.)]\s+", "", cleaned)
    return " ".join(cleaned.split()).strip(" ;")


def _definition_signature(definition: str) -> str:
    """Return a conservative signature for duplicate/superset sense detection."""

    text = re.sub(r"\([^)]*\)", " ", definition)
    text = re.sub(r"\bclassifier:\s*[^;|,]+", " ", text, flags=re.IGNORECASE)
    words = sorted(_content_words(text))
    if not words:
        return ""
    return " ".join(words)


def _definition_signatures_equivalent(left: str, right: str) -> bool:
    """Return whether two signatures are equivalent enough to avoid duplicate cards."""

    left_words = set(left.split())
    right_words = set(right.split())
    if not left_words or not right_words:
        return False
    return left_words == right_words


def _candidate_with_affinity(
    candidate: ScoredExample,
    definition: str,
    *,
    definition_affinity_weight: float,
) -> SenseExampleCandidate:
    affinity_score, affinity_reason = definition_affinity(definition, getattr(candidate, "en", ""))
    base_score = float(getattr(candidate, "score", 0.0) or 0.0)
    rank_score = base_score + affinity_score * definition_affinity_weight
    if isinstance(candidate, SenseExampleCandidate):
        return SenseExampleCandidate(
            zh=candidate.zh,
            en=candidate.en,
            source=candidate.source,
            score=base_score,
            scorer_reasons=tuple(candidate.scorer_reasons),
            ref=candidate.ref,
            lookup_term=candidate.lookup_term,
            corpus_group=candidate.corpus_group,
            kind=candidate.kind,
            tag=candidate.tag,
            reason=candidate.reason,
            affinity_score=affinity_score,
            affinity_reason=affinity_reason,
            has_definition_affinity=affinity_score > 0,
            rank_score=round(rank_score, 3),
        )
    return SenseExampleCandidate(
        zh=str(getattr(candidate, "zh", "")),
        en=str(getattr(candidate, "en", "")),
        source=str(getattr(candidate, "source", "")),
        score=base_score,
        scorer_reasons=tuple(getattr(candidate, "reasons", ()) or ()),
        affinity_score=affinity_score,
        affinity_reason=affinity_reason,
        has_definition_affinity=affinity_score > 0,
        rank_score=round(rank_score, 3),
    )


def _choose_distinct_candidate(
    ranked: Sequence[SenseExampleCandidate],
    used_zh: set[str],
    *,
    max_diversity_loss: float,
) -> SenseExampleCandidate | None:
    if not ranked:
        return None
    best = ranked[0]
    if best.zh not in used_zh:
        return best
    for candidate in ranked[1:]:
        if candidate.zh in used_zh:
            continue
        if best.rank_score - candidate.rank_score <= max_diversity_loss:
            return candidate
        break
    return best


def _choice_reason(candidate: SenseExampleCandidate | None, reused: bool, default_reason: str) -> str:
    if candidate is None:
        return default_reason
    reason_parts = [candidate.affinity_reason]
    if candidate.scorer_reasons:
        reason_parts.append("; ".join(candidate.scorer_reasons))
    if reused:
        reason_parts.append("reused best example; distinct alternatives scored too low")
    return "; ".join(part for part in reason_parts if part)


def _definition_text_for_affinity(definition: str) -> str:
    """Remove metadata labels before English overlap scoring, while preserving useful gloss text."""

    def replace(match: re.Match[str]) -> str:
        parenthetical = " ".join(match.group(1).split())
        normalized = parenthetical.casefold()
        if normalized.startswith("classifier:"):
            return " "
        if any(re.search(rf"\b{re.escape(marker)}\b", normalized) for marker in _AFFINITY_LABEL_MARKERS):
            return " "
        return match.group(0)

    return _PAREN_LABEL_RE.sub(replace, definition)


def _content_words(text: str) -> set[str]:
    stop_words = {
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
    return {
        normalized
        for word in _WORD_RE.findall(str(text or ""))
        if len(normalized := _normalize_english_word(word)) >= 3 and normalized not in stop_words
    }


def _normalize_english_word(word: str) -> str:
    normalized = word.casefold().strip("'")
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


def _is_false_affinity_word(word: str, example_en: str) -> bool:
    return any(pattern.search(example_en) for pattern in _FALSE_AFFINITY_PATTERNS.get(word, ()))


def _display_label(label: str) -> str:
    special = {
        "xiang": "Xiang",
        "hokkien": "Hokkien",
        "cantonese": "Cantonese",
        "min nan": "Min Nan",
        "teochew": "Teochew",
        "wu": "Wu",
        "gan": "Gan",
        "hakka": "Hakka",
    }
    return special.get(label, label)
