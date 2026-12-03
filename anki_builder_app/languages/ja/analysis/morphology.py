"""Japanese morphology helpers backed by SudachiPy."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

from anki_builder_app.languages.ja.analysis.text import is_kana, unique


CONTENT_POS = {"名詞", "動詞", "形容詞", "形状詞", "副詞", "連体詞", "感動詞"}
INFLECTABLE_CONTENT_POS = {"動詞", "形容詞", "形状詞"}
PUNCTUATION_POS = {"補助記号", "空白"}


class _SudachiMorpheme(Protocol):
    """Sudachi token data consumed by the morphology adapter."""

    def surface(self) -> object:
        ...

    def dictionary_form(self) -> object:
        ...

    def normalized_form(self) -> object:
        ...

    def reading_form(self) -> object:
        ...

    def part_of_speech(self) -> Iterable[object]:
        ...


class _SudachiTokenizer(Protocol):
    """Sudachi tokenizer operation consumed by this module."""

    def tokenize(self, text: str, mode: object) -> Iterable[_SudachiMorpheme]:
        ...


@dataclass(frozen=True)
class JapaneseToken:
    """Normalized Japanese token details used by card lookup and display."""

    surface: str
    dictionary_form: str
    normalized_form: str
    reading: str
    pos: tuple[str, ...]

    @property
    def main_pos(self) -> str:
        return self.pos[0] if self.pos else ""

    @property
    def is_content(self) -> bool:
        return self.main_pos in CONTENT_POS

    @property
    def is_punctuation(self) -> bool:
        return self.main_pos in PUNCTUATION_POS


@lru_cache(maxsize=1)
def _tokenizer() -> _SudachiTokenizer:
    from sudachipy import dictionary

    return dictionary.Dictionary(dict="core").create()


def tokenize(text: str) -> list[JapaneseToken]:
    """Return Sudachi tokens with hiragana readings."""
    from sudachipy import tokenizer as sudachi_tokenizer

    tokenizer_obj = _tokenizer()
    mode = sudachi_tokenizer.Tokenizer.SplitMode.C
    tokens: list[JapaneseToken] = []
    for morpheme in tokenizer_obj.tokenize(text, mode):
        reading = katakana_to_hiragana(str(morpheme.reading_form() or ""))
        tokens.append(
            JapaneseToken(
                surface=str(morpheme.surface() or ""),
                dictionary_form=str(morpheme.dictionary_form() or ""),
                normalized_form=str(morpheme.normalized_form() or ""),
                reading=reading,
                pos=tuple(str(value) for value in morpheme.part_of_speech()),
            )
        )
    return tokens


def dictionary_lookup_candidates(text: str) -> list[str]:
    """Return likely dictionary lookup terms for raw or inflected Japanese text."""
    cleaned = text.strip()
    values: list[str] = [cleaned]
    if not cleaned:
        return []

    try:
        tokens = tokenize(cleaned)
    except Exception:
        return values

    identity_token = _dictionary_identity_token(tokens)
    if identity_token is not None:
        token = identity_token
        values.extend([token.dictionary_form, token.normalized_form])

    return unique(value for value in values if value and value != "*")


def _dictionary_identity_token(
    tokens: list[JapaneseToken],
) -> JapaneseToken | None:
    if len(tokens) == 1:
        return tokens[0]
    content_indexes = [
        index for index, token in enumerate(tokens) if token.is_content
    ]
    if len(content_indexes) != 1:
        return None
    content_index = content_indexes[0]
    content_token = tokens[content_index]
    grammatical_tokens = [
        (index, token)
        for index, token in enumerate(tokens)
        if index != content_index and not token.is_punctuation
    ]
    if not grammatical_tokens:
        return content_token
    if content_token.main_pos not in INFLECTABLE_CONTENT_POS:
        return None
    if all(
        index > content_index and _is_inflectional_suffix(token)
        for index, token in grammatical_tokens
    ):
        return content_token
    return None


def _is_inflectional_suffix(token: JapaneseToken) -> bool:
    if token.is_punctuation or token.main_pos == "助動詞":
        return True
    return (
        token.main_pos == "助詞"
        and len(token.pos) > 1
        and token.pos[1] == "接続助詞"
    )


def reading_for_text(text: str) -> str:
    """Return a best-effort hiragana reading for a term."""
    cleaned = text.strip()
    if not cleaned:
        return ""
    if is_kana(cleaned):
        return cleaned
    try:
        tokens = tokenize(cleaned)
    except Exception:
        return ""
    readings = [token.reading for token in tokens if token.reading and not token.is_punctuation]
    return "".join(readings)


def pos_label_for_text(text: str) -> str:
    """Return a user-facing POS label for a term when no dictionary entry exists."""
    try:
        tokens = tokenize(text.strip())
    except Exception:
        return ""
    token = _dictionary_identity_token(tokens)
    if token is not None and token.is_content:
        return display_sudachi_pos(token.pos)
    if any(item.is_content for item in tokens):
        return "Expression"
    return ""


def display_sudachi_pos(pos: tuple[str, ...]) -> str:
    """Map Sudachi's Japanese POS tags to compact English labels."""
    main = pos[0] if pos else ""
    sub = pos[2] if len(pos) > 2 else ""
    conjugation = pos[4] if len(pos) > 4 else ""
    if main == "名詞":
        if sub == "サ変可能":
            return "Noun / Suru Verb"
        return "Noun"
    if main == "動詞":
        if "サ行変格" in conjugation:
            return "Suru Verb"
        return "Verb"
    if main == "形容詞":
        return "I-adjective"
    if main == "形状詞":
        return "Na-adjective"
    if main == "副詞":
        return "Adverb"
    if main == "連体詞":
        return "Pre-noun Adjectival"
    if main == "感動詞":
        return "Interjection"
    if main == "助詞":
        return "Particle"
    if main == "助動詞":
        return "Auxiliary"
    if main == "接頭辞":
        return "Prefix"
    if main == "接尾辞":
        return "Suffix"
    return main or ""


def katakana_to_hiragana(value: str) -> str:
    """Convert katakana readings to hiragana."""
    import jaconv

    return jaconv.kata2hira(value.strip())
