"""Small built-in Japanese lexicon and typed accessors."""

from __future__ import annotations

from typing import Any, TypedDict

from anki_builder_app.languages.ja.analysis.text import unique


class LexiconEntry(TypedDict, total=False):
    expression: str
    kana: str
    pos: str
    pos_key: str
    definitions: list[str]
    example: str
    translation: str
    alt_forms: list[str]


LEXICON: dict[str, LexiconEntry] = {
    "食べる": {
        "expression": "食べる",
        "kana": "たべる",
        "pos": "Verb",
        "pos_key": "verb",
        "definitions": ["to eat"],
        "example": "寿司を食べる。",
        "translation": "I eat sushi.",
        "alt_forms": ["たべる"],
    },
    "猫": {
        "expression": "猫",
        "kana": "ねこ",
        "pos": "Noun",
        "pos_key": "noun",
        "definitions": ["cat"],
        "example": "猫が寝ています。",
        "translation": "The cat is sleeping.",
        "alt_forms": ["ねこ"],
    },
    "勉強": {
        "expression": "勉強",
        "kana": "べんきょう",
        "pos": "Noun / Suru verb",
        "pos_key": "noun_suru_verb",
        "definitions": ["study", "studying"],
        "example": "毎日日本語を勉強します。",
        "translation": "I study Japanese every day.",
        "alt_forms": ["べんきょう", "勉強する"],
    },
    "学生": {
        "expression": "学生",
        "kana": "がくせい",
        "pos": "Noun",
        "pos_key": "noun",
        "definitions": ["student"],
        "example": "彼女は大学の学生です。",
        "translation": "She is a university student.",
        "alt_forms": ["がくせい"],
    },
    "ありがとう": {
        "expression": "ありがとう",
        "kana": "ありがとう",
        "pos": "Expression",
        "pos_key": "expression",
        "definitions": ["thank you"],
        "example": "手伝ってくれてありがとう。",
        "translation": "Thank you for helping me.",
        "alt_forms": [],
    },
}

KANA_INDEX = {entry["kana"]: key for key, entry in LEXICON.items() if entry.get("kana")}


def local_entry_for(term: str) -> dict[str, Any] | None:
    cleaned = term.strip()
    entry = LEXICON.get(cleaned)
    if entry:
        return dict(entry)
    expression = KANA_INDEX.get(cleaned)
    if expression:
        return dict(LEXICON[expression])
    return None


def useful_alt_forms(term: str, primary: str, secondary: str) -> list[str]:
    entry = local_entry_for(primary or term)
    values = [secondary, *(entry.get("alt_forms", []) if entry else [])]
    return unique(value for value in values if value and value != primary)
