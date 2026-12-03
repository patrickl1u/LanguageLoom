"""Bounded occurrence analysis, only for the Chinese Beginner selector.

Inputs and offsets use normalized analysis text; original examples are never
rewritten. Separated forms are proposals until the source validates their POS.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

_SEPARABLE = frozenset({"刷牙", "搬家"})
_NUMBER = r"(?:[1-9][0-9]?|[一二两三四五六七八九]|十[一二三四五六七八九]?|[二三四五六七八九]十[一二三四五六七八九]?)"
_INSERTION = rf"(?:[了过](?:{_NUMBER}次)?|{_NUMBER}次)"


@dataclass(frozen=True)
class BeginnerOccurrence:
    spans: tuple[tuple[int, int], ...]

    @property
    def separated(self) -> bool:
        return len(self.spans) == 2


def beginner_occurrences(text: str, forms: Sequence[str]) -> tuple[BeginnerOccurrence, ...]:
    """Find exact occurrences and the two supported, closed insertion patterns."""
    matches: list[BeginnerOccurrence] = []
    occupied: set[int] = set()
    for form in sorted({x for x in forms if x}, key=lambda x: (-len(x), x)):
        pattern = re.escape(form)
        if form in _SEPARABLE:
            pattern += rf"|{re.escape(form[0])}{_INSERTION}{re.escape(form[1])}"
        for match in re.finditer(pattern, text):
            start, end = match.span()
            if occupied.intersection(range(start, end)):
                continue
            spans = ((start, end),) if end - start == len(form) else ((start, start + 1), (end - 1, end))
            matches.append(BeginnerOccurrence(spans))
            occupied.update(range(start, end))
    return tuple(sorted(matches, key=lambda x: x.spans))


def mask_beginner_occurrences(text: str, occurrences: Sequence[BeginnerOccurrence]) -> str:
    """Keep aspect/quantity insertions when removing target characters."""
    chars = list(text)
    for occurrence in occurrences:
        for start, end in occurrence.spans:
            chars[start:end] = " " * (end - start)
    return "".join(chars)


def valid_separated_occurrence(
    text: str, occurrences: Sequence[BeginnerOccurrence], tagged: Sequence[tuple[str, str]],
) -> bool:
    """Require exact aligned verb and noun tokens, never a compound substring."""
    tokens: dict[tuple[int, int], str] = {}
    cursor = 0
    for token, tag in tagged:
        if not token:
            return False
        while cursor < len(text) and text[cursor].isspace() and not token[0].isspace():
            cursor += 1
        if not text.startswith(token, cursor):
            return False
        end = cursor + len(token)
        tokens[cursor, end] = tag
        cursor = end
    return any(
        occurrence.separated
        and tokens.get(occurrence.spans[0]) == "VV"
        and tokens.get(occurrence.spans[1]) == "NN"
        for occurrence in occurrences
    )
