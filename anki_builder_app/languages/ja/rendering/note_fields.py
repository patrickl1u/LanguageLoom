"""Japanese note-field rendering helpers."""

from __future__ import annotations

import html
import re

from anki_builder_app.languages.ja.analysis.text import unique
from anki_builder_app.languages.ja.analysis import morphology
from anki_builder_app.languages.ja.rendering.ruby import render_ruby_text

_RT_RE = re.compile(r"<rt\b[^>]*>.*?</rt>", re.IGNORECASE | re.DOTALL)
_RP_RE = re.compile(r"<rp\b[^>]*>.*?</rp>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")


def raw_sentence_for_audio(rendered_sentence: str) -> str:
    without_readings = _RP_RE.sub("", _RT_RE.sub("", rendered_sentence))
    return _strip_html(without_readings)


def char_breakdown(primary: str, secondary: str) -> str:
    try:
        tokens = morphology.tokenize(primary)
    except Exception:
        tokens = []
    breakdown = [
        f"{html.escape(token.surface)}: {html.escape(token.reading)}"
        for token in tokens
        if token.surface
        and token.reading
        and not token.is_punctuation
        and token.surface != token.reading
    ]
    if breakdown:
        return "<br>".join(breakdown)
    if secondary and secondary != primary:
        return f"Kana: {html.escape(secondary)}"
    return ""


def bold_term_in_example(example: str, primary: str, secondary: str) -> str:
    plain_example = html.unescape(example)
    terms = unique(html.unescape(term) for term in [primary, secondary])
    match = next(((term, plain_example.find(term)) for term in terms if term and term in plain_example), None)
    if match is None:
        return render_ruby_text(plain_example)

    term, start = match
    end = start + len(term)
    return "".join(
        [
            render_ruby_text(plain_example[:start]),
            f'<b><span style="color: #e8a0a0;">'
            f"{html.escape(plain_example[start:end])}</span></b>",
            render_ruby_text(plain_example[end:]),
        ]
    )


def _strip_html(value: str) -> str:
    return _TAG_RE.sub("", html.unescape(value)).strip()
