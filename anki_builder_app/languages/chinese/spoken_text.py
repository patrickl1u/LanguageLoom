"""Validate literal spoken-text edits without applying IndexTTS controls."""

import re
import unicodedata

from py_pinyin_split import PinyinTokenizer


_TOKENS = re.compile(r"[A-Za-z\u00c0-\u024f0-9:]+")
_CONTROLS = re.compile(r"\|[a-z]{2}:[^|]*\||<[^>]+>", re.IGNORECASE)
_TONE_MARKS = frozenset("\u0304\u0301\u030c\u0300")
_SYLLABLES = frozenset(PinyinTokenizer.STANDARD_SYLLABLES) - {"r"}
_MAX_SYLLABLE = max(map(len, _SYLLABLES))


def _pinyin_control(token: str) -> bool:
    # Ambiguous codes are literal text. Never scan a substring of a product code.
    if re.fullmatch(r"[a-z][0-9]", token):
        return False
    decomposed = unicodedata.normalize("NFD", token)
    if not any(char in _TONE_MARKS or char in "012345" for char in decomposed):
        return False
    plain = unicodedata.normalize(
        "NFC", "".join(char for char in decomposed if char not in _TONE_MARKS),
    ).replace("u:", "ü").replace("v", "ü")
    # Numbered syllables fix boundaries; marked concatenations can be any length.
    # Reachability avoids the search parser's ambiguity ranking and 4-syllable cap.
    for part in filter(None, re.split(r"(?<=[0-5])", plain)):
        letters = part[:-1] if part[-1] in "012345" else part
        reachable = [True] + [False] * len(letters)
        for end in range(1, len(letters) + 1):
            reachable[end] = any(
                reachable[start] and letters[start:end] in _SYLLABLES
                for start in range(max(0, end - _MAX_SYLLABLE), end)
            )
        if not letters or not reachable[-1]:
            return False
    return True


def validate_spoken_text(value: str) -> str:
    """Reject recognizable phonetic/SSML controls, retaining literal text."""
    text = value.strip()
    if not text:
        raise ValueError("Spoken text cannot be empty.")
    unsupported = bool(_CONTROLS.search(text))
    normalized = unicodedata.normalize("NFC", text).lower()
    unsupported |= any(_pinyin_control(match.group()) for match in _TOKENS.finditer(normalized))
    if unsupported:
        raise ValueError(
            "Edge reads plain spoken text, not pinyin, language tags or SSML. "
            "Chinese, English and codes such as A4 are allowed. "
            "Use Chinese characters for a desired sound, then listen before saving."
        )
    return text
