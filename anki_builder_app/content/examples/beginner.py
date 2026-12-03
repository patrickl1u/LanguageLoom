"""Fast Chinese Beginner preferences, never semantic validity or card mutations."""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

import jieba

from .readability import ChineseFrequencyLookup
from .beginner_occurrences import beginner_occurrences, mask_beginner_occurrences

BEGINNER_SELECTION_POLICY = "chinese_beginner_v1"
BEGINNER_POOL_LIMIT = 100
_HAN = re.compile(r"[\u3400-\u9fff]")
_ENGLISH_WORD = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)?")
_ENDING = re.compile(r"[。！？.!?][”’\"」』）)]*$")
_ATTRIBUTION = re.compile(
    r"^(?:第[一二三四五六七八九十百\d]+[章节章節]|(?:原文|译者|譯者|字幕|作者|来源|來源)\s*[:：])"
)


class BeginnerCandidate(Protocol):
    @property
    def text(self) -> str: ...
    @property
    def translation(self) -> str: ...
    @property
    def ref(self) -> str: ...


@dataclass(frozen=True)
class BeginnerExamplePolicy:
    """Versioned coefficients; neutral defaults are explicitly uncalibrated."""

    version: str = "chinese-beginner-v3-occurrence-prototype"
    sentence_weights: tuple[float, float, float] = (2.0, 1.0, 1.0)
    corpus_weight: float = 0.05
    corpus_priors: tuple[tuple[str, float], ...] = ()
    frequency_log_scale: float = math.log1p(10_000)

    def __post_init__(self) -> None:
        if not self.version.strip():
            raise ValueError("Beginner policy version is required")
        if len(self.sentence_weights) != 3 or any(
            not math.isfinite(x) or x <= 0 for x in self.sentence_weights
        ):
            raise ValueError("three positive finite sentence weights are required")
        if not math.isfinite(self.corpus_weight) or not 0 <= self.corpus_weight <= 0.1:
            raise ValueError("corpus contribution must be between zero and 10 percent")
        if not math.isfinite(self.frequency_log_scale) or self.frequency_log_scale <= 0:
            raise ValueError("frequency normalization must be positive and finite")
        keys = [key for key, _ in self.corpus_priors]
        if len(keys) != len(set(keys)) or any(
            not key or key != key.casefold() for key in keys
        ):
            raise ValueError("corpus keys must be unique, nonempty and lowercase")
        if any(not math.isfinite(x) or not 0 <= x <= 1 for _, x in self.corpus_priors):
            raise ValueError("corpus priors must be finite scores between zero and one")

    def prior(self, ref: str) -> float:
        key, separator, _ = ref.partition(":")
        return dict(self.corpus_priors).get(key.casefold(), 0.5) if separator else 0.5


INITIAL_BEGINNER_POLICY = BeginnerExamplePolicy()


@dataclass(frozen=True)
class SentenceSignals:
    clear_defect: bool
    structure: float
    standalone: float
    reasons: tuple[str, ...]


def sentence_signals(text: str, translation: str) -> SentenceSignals:
    """Conservative Chinese signals; ordinary pronouns/dialogue remain eligible."""
    value = text.strip()
    reasons: list[str] = []
    broken_quotes = (
        any(
            value.count(left) != value.count(right)
            for left, right in (
                ("“", "”"),
                ("‘", "’"),
                ("「", "」"),
                ("『", "』"),
                ("（", "）"),
                ("(", ")"),
            )
        )
        or value.count('"') % 2 != 0
    )
    attribution = bool(_ATTRIBUTION.search(value))
    truncated = value.endswith(("…", "...", "，", ",", "：", ":"))
    if broken_quotes:
        reasons.append("unbalanced quotation or parenthesis")
    if attribution:
        reasons.append("heading or attribution")
    if truncated:
        reasons.append("possible truncation")
    ended = bool(_ENDING.search(value))
    if not ended:
        reasons.append("sentence ending uncertain")
    if not translation.strip():
        reasons.append("translation unavailable")
    latin = len(re.findall(r"[A-Za-z]", value))
    foreign_heavy = latin >= 12 and latin / max(1, len(value)) > 0.2
    if foreign_heavy:
        reasons.append("heavy foreign text")
    han = len(_HAN.findall(value))
    english_words = len(_ENGLISH_WORD.findall(translation))
    # A conservative screening clue, not a semantic alignment verdict. Keep
    # flagged examples eligible: valid paraphrases can differ greatly in length.
    length_imbalance = english_words > max(15, 2.5 * han) or (
        english_words > 0 and han > max(30, 5 * english_words)
    )
    if length_imbalance:
        reasons.append("large bilingual length imbalance")
    commas = sum(value.count(mark) for mark in "，,")
    semicolons = sum(value.count(mark) for mark in "；;")
    # A broad plateau avoids rewarding the shortest fragment over a useful sentence.
    length = max(0.0, 1 - max(0, han - 20) / 24)
    structure = max(0.0, length - 0.15 * max(0, commas - 1) - 0.2 * semicolons)
    standalone = max(
        0.0,
        1
        - 0.25 * (not ended)
        - 0.15 * (not translation.strip())
        - 0.35 * foreign_heavy
        - 0.35 * length_imbalance
        - 0.25 * (han <= 2),
    )
    return SentenceSignals(
        broken_quotes or attribution or truncated, structure, standalone, tuple(reasons)
    )


def preliminary_score(
    text: str, translation: str, ref: str, policy: BeginnerExamplePolicy
) -> tuple[bool, float]:
    signals = sentence_signals(text, translation)
    _, structural_weight, context_weight = policy.sentence_weights
    quality = (
        signals.structure * structural_weight + signals.standalone * context_weight
    ) / (structural_weight + context_weight)
    score = (1 - policy.corpus_weight) * quality + policy.corpus_weight * policy.prior(
        ref
    )
    return signals.clear_defect, score


@dataclass(frozen=True)
class BeginnerAssessment:
    original_index: int
    score: float
    clear_defect: bool
    missing_words: int | None
    lower_familiarity: float | None
    mean_familiarity: float | None
    reasons: tuple[str, ...]



@dataclass(frozen=True)
class ChineseBeginnerExampleRanker:
    frequencies: ChineseFrequencyLookup
    normalize_text: Callable[[str], str]
    policy: BeginnerExamplePolicy

    def rank(
        self,
        candidates: Sequence[BeginnerCandidate],
        *,
        target_forms: Sequence[str],
        deadline_monotonic: float,
    ) -> tuple[BeginnerAssessment, ...]:
        forms = sorted(
            {self.normalize_text(x.strip()) for x in target_forms if x.strip()},
            key=lambda x: (-len(x), x),
        )
        token_rows: list[tuple[str, ...]] = []
        occurrence_counts: list[int] = []
        for candidate in candidates:
            text = self.normalize_text(candidate.text)
            matches = beginner_occurrences(text, forms)
            occurrence_counts.append(len(matches))
            text = mask_beginner_occurrences(text, matches)
            token_rows.append(
                tuple(x for x in jieba.cut(text, HMM=False) if _HAN.search(x))
            )
        terms = sorted({x for row in token_rows for x in row})
        counts: dict[str, int] | None = None
        now = time.monotonic()
        if terms and now < deadline_monotonic:
            result = self.frequencies.frequencies(
                terms, deadline_monotonic=min(deadline_monotonic, now + 1)
            )
            if not result.unavailable_reason:
                counts = result.counts
        assessments = []
        for index, (candidate, tokens) in enumerate(
            zip(candidates, token_rows, strict=True)
        ):
            signals = sentence_signals(candidate.text, candidate.translation)
            context = signals.standalone
            reasons = list(signals.reasons)
            occurrences = occurrence_counts[index]
            if occurrences > 1:
                context = max(0.0, context - 0.2 * (occurrences - 1))
                reasons.append("repeated target")
            if not tokens:
                context *= 0.5
                reasons.append("little surrounding context")
            missing = lower = mean = None
            lexical: float | None = None
            if counts is not None and tokens:
                logs = sorted(math.log1p(max(0, counts.get(x, 0))) for x in tokens)
                missing = sum(counts.get(x, 0) <= 0 for x in tokens)
                lower = logs[(len(logs) - 1) // 4]
                mean = sum(logs) / len(logs)
                # Smooth saturation retains distinctions above the provisional
                # scale; clipping made common corpus words all equally easy.
                scale = self.policy.frequency_log_scale
                lexical = (
                    0.4 * lower / (lower + scale)
                    + 0.3 * mean / (mean + scale)
                    + 0.3 / (1 + missing)
                )
            features = (lexical, signals.structure, context)
            weighted = [
                (x, w)
                for x, w in zip(features, self.policy.sentence_weights, strict=True)
                if x is not None
            ]
            quality = sum(x * w for x, w in weighted) / sum(w for _, w in weighted)
            score = (
                1 - self.policy.corpus_weight
            ) * quality + self.policy.corpus_weight * self.policy.prior(candidate.ref)
            assessments.append(
                BeginnerAssessment(
                    index,
                    score,
                    signals.clear_defect,
                    missing,
                    lower,
                    mean,
                    tuple(reasons),
                )
            )
        assessments.sort(key=lambda x: (x.clear_defect, -x.score, x.original_index))
        return tuple(assessments)
