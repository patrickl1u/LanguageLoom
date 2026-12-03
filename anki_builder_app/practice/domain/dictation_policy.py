"""Pure dictation grading policy for practice audio drills."""

from __future__ import annotations

import re

_DICTATION_NORMALIZE_RE = re.compile(r"[\s，。！？、,.!?;；:：\"'“”‘’（）()]")


def grade_dictation_answer(expected_sentence: str, answer: str) -> bool:
    """Return whether a dictation answer matches after punctuation/space cleanup."""

    return _normalize_dictation(expected_sentence) == _normalize_dictation(answer)


def _normalize_dictation(value: str) -> str:
    return _DICTATION_NORMALIZE_RE.sub("", value).strip()
