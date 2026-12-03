"""Chinese text normalization helpers."""

from __future__ import annotations

import html
import re


_HTML_TAG_RE = re.compile(r"<[^>]+>")


def strip_html_for_tts(html_text: str) -> str:
    """Strip HTML tags and unescape entities to get plain text for TTS."""
    return _HTML_TAG_RE.sub("", html.unescape(html_text)).strip()


def is_cjk(char: str) -> bool:
    """Return whether a character is in a common CJK ideograph range."""
    codepoint = ord(char)
    return (
        0x3400 <= codepoint <= 0x4DBF
        or 0x4E00 <= codepoint <= 0x9FFF
        or 0xF900 <= codepoint <= 0xFAFF
        or 0x20000 <= codepoint <= 0x2A6DF
        or 0x2A700 <= codepoint <= 0x2B73F
        or 0x2B740 <= codepoint <= 0x2B81F
        or 0x2B820 <= codepoint <= 0x2CEAF
    )


def contains_cjk(text: str) -> bool:
    """Return whether text contains at least one CJK ideograph."""
    return any(is_cjk(char) for char in text)

