"""Deterministic, best-effort readability ordering for Chinese examples."""

from __future__ import annotations

import math
import re
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

import jieba

_HANZI = re.compile(r"[\u3400-\u9fff]")


class FrequencyResult(Protocol):
    @property
    def counts(self) -> dict[str, int]: ...

    @property
    def unavailable_reason(self) -> str: ...


class ChineseFrequencyLookup(Protocol):
    def frequencies(
        self, terms: Iterable[str], *, deadline_monotonic: float
    ) -> FrequencyResult: ...


@dataclass(frozen=True, slots=True)
class ChineseReadability:
    sentence: str
    original_index: int
    beginner_fit: bool
    familiarity: float
    clause_count: int
    hanzi_count: int


@dataclass(frozen=True)
class ChineseReadabilityRanker:
    """Rank already-eligible evidence; never decide sense validity."""

    frequencies: ChineseFrequencyLookup

    def rank(
        self, sentences: Sequence[str], *, target_forms: Sequence[str],
        deadline_monotonic: float,
    ) -> tuple[ChineseReadability, ...]:
        forms = {form.strip() for form in target_forms if form.strip()}
        token_rows = [
            tuple(
                token for token in jieba.cut(sentence, HMM=False)
                if _HANZI.search(token) and token not in forms
            )
            for sentence in sentences
        ]
        terms = sorted({token for tokens in token_rows for token in tokens})
        counts: dict[str, int] = {}
        now = time.monotonic()
        if terms and now < deadline_monotonic:
            lookup = self.frequencies.frequencies(
                terms, deadline_monotonic=min(deadline_monotonic, now + 1.0)
            )
            if not lookup.unavailable_reason:
                counts = lookup.counts
        ranked = []
        for index, (sentence, tokens) in enumerate(zip(sentences, token_rows, strict=True)):
            hanzi_count = len(_HANZI.findall(sentence))
            clause_count = sum(sentence.count(mark) for mark in "，,；;")
            beginner_fit = chinese_beginner_fit(sentence)
            familiarity = (
                sum(math.log1p(counts.get(token, 0)) for token in tokens) / len(tokens)
                if tokens else 0.0
            )
            ranked.append(
                ChineseReadability(
                    sentence, index, beginner_fit, familiarity,
                    clause_count, hanzi_count,
                )
            )
        ranked.sort(key=lambda item: (
            not item.beginner_fit,
            -item.familiarity,
            item.clause_count,
            item.hanzi_count,
            item.original_index,
        ))
        return tuple(ranked)


def chinese_beginner_fit(sentence: str) -> bool:
    """A structural preference, not a certified learner-proficiency label."""

    hanzi_count = len(_HANZI.findall(sentence))
    return (
        0 < hanzi_count <= 24
        and sum(sentence.count(mark) for mark in "，,") <= 1
        and "；" not in sentence
        and ";" not in sentence
    )
