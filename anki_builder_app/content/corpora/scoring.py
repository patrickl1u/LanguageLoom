from __future__ import annotations

import math
import re

from .models import Example, SearchResult
from anki_builder_app.content.examples.beginner import BeginnerExamplePolicy, preliminary_score

_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_BAD_ARTIFACT_RE = re.compile(r"https?://|www\.|<[^>]+>|&[a-z]+;|\{|\}|\[|\]")
_FALSE_POSITIVE_TERMS = {
    "回顾": ("回顾客",),
}
_LITERARY_HINTS = (
    "仿佛",
    "似乎",
    "忽然",
    "沉默",
    "目光",
    "心里",
    "心中",
    "脸上",
    "夜晚",
    "梦里",
    "影子",
    "身影",
    "声音",
    "望着",
    "看见",
    "想起",
    "记得",
    "微微",
    "慢慢",
)


def score_beginner_example(example: Example, term: str, *, policy: BeginnerExamplePolicy,
                           monolingual: bool) -> SearchResult | None:
    """Admit short Chinese without changing the standard/Auto-Split scorers."""
    text = example.zh
    if not valid_term_occurrences(text, term) or _BAD_ARTIFACT_RE.search(text):
        return None
    han = len(_CJK_RE.findall(text))
    if not 0 < han <= (90 if monolingual else 80):
        return None
    defect, score = preliminary_score(text, example.en, example.ref or "", policy)
    return SearchResult(example, 100 * score - 200 * defect, ("Chinese Beginner preference",))


def score_example(example: Example, term: str) -> SearchResult | None:
    zh = normalize_space(example.zh)
    en = normalize_space(example.en)
    reasons: list[str] = []

    valid_occurrences = valid_term_occurrences(zh, term)
    if valid_occurrences == 0:
        return None
    if _BAD_ARTIFACT_RE.search(zh):
        return None

    cjk_len = len(_CJK_RE.findall(zh))
    if cjk_len < 6 or cjk_len > 80:
        return None

    score = 50.0
    score += target_length_score(cjk_len, ideal=28, spread=24) * 18

    if valid_occurrences == 1:
        score += 8
        reasons.append("single target occurrence")
    elif valid_occurrences > 1:
        score -= min(valid_occurrences * 3, 12)

    if has_sentence_punctuation(zh):
        score += 5
        reasons.append("sentence-like Chinese punctuation")

    hints = [hint for hint in _LITERARY_HINTS if hint in zh]
    if hints:
        score += min(len(hints) * 4, 12)
        reasons.append("literary prose signals: " + ", ".join(hints[:3]))

    if looks_like_heading_or_list_item(zh, ""):
        score -= 15

    if too_name_or_number_heavy(zh):
        score -= 12

    return SearchResult(
        example=Example(
            zh=zh,
            en=en,
            source=example.source,
            ref=example.ref,
            metadata=example.metadata,
        ),
        score=round(score, 3),
        reasons=tuple(reasons),
    )


def score_chinese_only_example(example: Example, term: str) -> SearchResult | None:
    """Return a scored monolingual Chinese example, or None when unusable."""
    zh = normalize_space(example.zh)
    reasons: list[str] = []

    valid_occurrences = valid_term_occurrences(zh, term)
    if valid_occurrences == 0:
        return None
    if _BAD_ARTIFACT_RE.search(zh):
        return None

    cjk_len = len(_CJK_RE.findall(zh))
    if cjk_len < 8 or cjk_len > 90:
        return None
    if too_ascii_or_number_heavy(zh, cjk_len):
        return None
    if looks_like_heading_or_list_item(zh, ""):
        return None

    score = 55.0
    score += target_length_score(cjk_len, ideal=28, spread=22) * 25

    if valid_occurrences == 1:
        score += 10
        reasons.append("single target occurrence")
    else:
        score -= min(valid_occurrences * 4, 16)

    if has_sentence_punctuation(zh):
        score += 8
        reasons.append("sentence-like Chinese punctuation")

    hints = [hint for hint in _LITERARY_HINTS if hint in zh]
    if hints:
        score += min(len(hints) * 3, 9)
        reasons.append("literary prose signals: " + ", ".join(hints[:3]))

    if too_name_or_number_heavy(zh):
        score -= 12

    return SearchResult(
        example=Example(
            zh=zh,
            en=normalize_space(example.en),
            source=example.source,
            ref=example.ref,
            metadata=example.metadata,
        ),
        score=round(score, 3),
        reasons=tuple(reasons),
    )


def normalize_space(text: str) -> str:
    return " ".join(text.split())


def valid_term_occurrences(text: str, term: str) -> int:
    blocked = _FALSE_POSITIVE_TERMS.get(term, ())
    count = 0
    start = 0
    while True:
        index = text.find(term, start)
        if index == -1:
            return count
        if not is_blocked_occurrence(text, index, term, blocked):
            count += 1
        start = index + len(term)


def is_blocked_occurrence(
    text: str,
    index: int,
    term: str,
    blocked_patterns: tuple[str, ...],
) -> bool:
    for pattern in blocked_patterns:
        pattern_start = index - max(pattern.find(term), 0)
        pattern_end = pattern_start + len(pattern)
        if pattern_start >= 0 and text[pattern_start:pattern_end] == pattern:
            return True
    return False


def target_length_score(length: int, *, ideal: int, spread: int) -> float:
    return math.exp(-((length - ideal) ** 2) / (2 * spread**2))


def has_sentence_punctuation(text: str) -> bool:
    return any(mark in text for mark in "。！？；，")


def looks_like_heading_or_list_item(zh: str, en: str) -> bool:
    if zh.endswith("：") or en.endswith(":"):
        return True
    if re.match(r"^\s*[\d一二三四五六七八九十]+[、.)]", zh):
        return True
    return False


def too_name_or_number_heavy(zh: str) -> bool:
    cjk_len = len(_CJK_RE.findall(zh))
    digits = sum(ch.isdigit() for ch in zh)
    ascii_chars = sum(ch.isascii() and ch.isalpha() for ch in zh)
    return cjk_len > 0 and (digits + ascii_chars) / cjk_len > 0.25


def too_ascii_or_number_heavy(text: str, cjk_len: int) -> bool:
    """Return whether non-Chinese symbols dominate a Chinese-only example."""
    digits = sum(ch.isdigit() for ch in text)
    ascii_letters = sum(ch.isascii() and ch.isalpha() for ch in text)
    return cjk_len > 0 and (digits + ascii_letters) / cjk_len > 0.35
