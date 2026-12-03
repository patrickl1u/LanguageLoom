"""Pinyin parsing and display formatting helpers."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Protocol


class _PinyinTokenizer(Protocol):
    """Tokenizer operation used by the pinyin splitting adapter."""

    def tokenize(self, text: str) -> list[str]:
        ...

TONE_MARK_MAP = {
    "\u0101": ("a", 1),
    "\u00e1": ("a", 2),
    "\u01ce": ("a", 3),
    "\u00e0": ("a", 4),
    "\u0113": ("e", 1),
    "\u00e9": ("e", 2),
    "\u011b": ("e", 3),
    "\u00e8": ("e", 4),
    "\u012b": ("i", 1),
    "\u00ed": ("i", 2),
    "\u01d0": ("i", 3),
    "\u00ec": ("i", 4),
    "\u014d": ("o", 1),
    "\u00f3": ("o", 2),
    "\u01d2": ("o", 3),
    "\u00f2": ("o", 4),
    "\u016b": ("u", 1),
    "\u00fa": ("u", 2),
    "\u01d4": ("u", 3),
    "\u00f9": ("u", 4),
    "\u01d6": ("v", 1),
    "\u01d8": ("v", 2),
    "\u01da": ("v", 3),
    "\u01dc": ("v", 4),
    "\u00fc": ("u", 0),
}

VOWEL_MARKS = {
    ("a", 1): "ā",
    ("a", 2): "á",
    ("a", 3): "ǎ",
    ("a", 4): "à",
    ("a", 5): "a",
    ("e", 1): "ē",
    ("e", 2): "é",
    ("e", 3): "ě",
    ("e", 4): "è",
    ("e", 5): "e",
    ("i", 1): "ī",
    ("i", 2): "í",
    ("i", 3): "ǐ",
    ("i", 4): "ì",
    ("i", 5): "i",
    ("o", 1): "ō",
    ("o", 2): "ó",
    ("o", 3): "ǒ",
    ("o", 4): "ò",
    ("o", 5): "o",
    ("u", 1): "ū",
    ("u", 2): "ú",
    ("u", 3): "ǔ",
    ("u", 4): "ù",
    ("u", 5): "u",
    ("v", 1): "ǖ",
    ("v", 2): "ǘ",
    ("v", 3): "ǚ",
    ("v", 4): "ǜ",
    ("v", 5): "ü",
}


def split_pinyin(pinyin: str) -> list[str]:
    """Split unseparated tone-mark pinyin into individual syllables."""
    if " " in pinyin:
        return pinyin.strip().split()
    try:
        return _get_pinyin_tokenizer().tokenize(pinyin.lower())
    except ValueError:
        return [pinyin]


def tone_mark_to_number(syllable: str) -> str:
    """Convert one tone-mark pinyin syllable to tone-number form."""
    tone = 0
    result = syllable
    for mark, (base, num) in TONE_MARK_MAP.items():
        if mark in result:
            result = result.replace(mark, base)
            tone = num
            break
    if tone:
        return result + str(tone)
    return result


def syllables_to_uppercase_nospace(syllables: list[str]) -> str:
    """Return IndexTTS-style uppercase tone-number pinyin."""
    converted = [tone_mark_to_number(syllable) for syllable in syllables]
    return "".join(value.upper() for value in converted)


def syllable_num_to_mark(syllable: str) -> str:
    """Convert one tone-number pinyin syllable to tone-mark form."""
    if not syllable or not syllable[-1].isdigit():
        return syllable
    tone = int(syllable[-1])
    base = syllable[:-1].lower()
    for vowel in ("a", "e"):
        if vowel in base:
            return base.replace(vowel, VOWEL_MARKS.get((vowel, tone), vowel), 1)
    if "ou" in base:
        return base.replace("o", VOWEL_MARKS.get(("o", tone), "o"), 1)
    for index in range(len(base) - 1, -1, -1):
        if base[index] in "aeiouv":
            vowel = base[index]
            return base[:index] + VOWEL_MARKS.get((vowel, tone), vowel) + base[index + 1 :]
    return base


def tone_numbers_to_marks(pinyin_str: str) -> str:
    """Convert tone-number pinyin text to tone-mark pinyin text."""
    normalized = re.sub(r"(\d)([A-Za-z])", r"\1 \2", pinyin_str.strip())
    return " ".join(syllable_num_to_mark(syllable) for syllable in normalized.split())


def lazy_tone_pinyin(text: str) -> list[str]:
    """Return pypinyin tone-mark syllables for Chinese text."""
    from pypinyin import Style, lazy_pinyin

    return lazy_pinyin(text, style=Style.TONE, tone_sandhi=True, v_to_u=True)


def joined_lazy_tone_pinyin(text: str) -> str:
    """Return pypinyin tone-mark syllables joined with spaces."""
    return " ".join(lazy_tone_pinyin(text))


@lru_cache(maxsize=1)
def _get_pinyin_tokenizer() -> _PinyinTokenizer:
    """Return the pinyin tokenizer, loading the optional parser on first use."""
    try:
        from py_pinyin_split import PinyinTokenizer
    except ImportError as exc:  # pragma: no cover - exercised in minimal envs
        raise RuntimeError("py_pinyin_split is required to split unspaced pinyin") from exc
    return PinyinTokenizer()
