"""Japanese ruby/furigana HTML rendering."""

from __future__ import annotations

import html
import re

from anki_builder_app.languages.ja.analysis import morphology

_KANA_RE = re.compile(r"^[\u3040-\u309f\u30a0-\u30ffー]+$")


def render_ruby_text(text: str) -> str:
    """Return escaped Japanese text with ruby readings over kanji runs."""
    if not text:
        return ""
    try:
        tokens = morphology.tokenize(text)
    except Exception:
        return html.escape(text)
    return "".join(_render_token(token.surface, token.reading) for token in tokens)


def _render_token(surface: str, reading: str) -> str:
    if not surface:
        return ""
    if not reading or reading == surface or not any(_is_kanji(char) for char in surface):
        return html.escape(surface)

    segments = _kanji_segments(surface)
    reading_pos = 0
    output: list[str] = []
    for index, (is_kanji, segment) in enumerate(segments):
        if is_kanji:
            next_kana = _next_kana_segment(segments[index + 1:])
            if next_kana:
                next_index = reading.find(next_kana, reading_pos)
                segment_reading = reading[reading_pos:next_index] if next_index >= reading_pos else ""
                if next_index >= reading_pos:
                    reading_pos = next_index
            else:
                segment_reading = reading[reading_pos:]
                reading_pos = len(reading)
            output.append(_ruby(segment, segment_reading))
            continue

        output.append(html.escape(segment))
        kana_segment = _kana_reading(segment)
        if kana_segment and reading.startswith(kana_segment, reading_pos):
            reading_pos += len(kana_segment)
    return "".join(output)


def _ruby(surface: str, reading: str) -> str:
    if not reading or reading == surface:
        return html.escape(surface)
    return f"<ruby>{html.escape(surface)}<rt>{html.escape(reading)}</rt></ruby>"


def _kanji_segments(surface: str) -> list[tuple[bool, str]]:
    segments: list[tuple[bool, str]] = []
    current = ""
    current_is_kanji: bool | None = None
    for char in surface:
        char_is_kanji = _is_kanji(char)
        if current and char_is_kanji != current_is_kanji:
            segments.append((bool(current_is_kanji), current))
            current = ""
        current += char
        current_is_kanji = char_is_kanji
    if current:
        segments.append((bool(current_is_kanji), current))
    return segments


def _next_kana_segment(segments: list[tuple[bool, str]]) -> str:
    for is_kanji, segment in segments:
        if is_kanji:
            continue
        kana = _kana_reading(segment)
        if kana:
            return kana
    return ""


def _kana_reading(segment: str) -> str:
    if not _KANA_RE.match(segment):
        return ""
    return morphology.katakana_to_hiragana(segment)


def _is_kanji(char: str) -> bool:
    codepoint = ord(char)
    return (
        char in {"々", "〆"}
        or 0x3400 <= codepoint <= 0x4DBF
        or 0x4E00 <= codepoint <= 0x9FFF
        or 0xF900 <= codepoint <= 0xFAFF
        or 0x20000 <= codepoint <= 0x2A6DF
        or 0x2A700 <= codepoint <= 0x2B73F
        or 0x2B740 <= codepoint <= 0x2B81F
        or 0x2B820 <= codepoint <= 0x2CEAF
    )
