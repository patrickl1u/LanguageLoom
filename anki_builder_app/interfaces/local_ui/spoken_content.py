"""Word readings and contextual example sentences for the starter course."""

from functools import lru_cache
import json

from .curriculum_content import DATA_DIRECTORY, Lexeme, load_catalog


@lru_cache(maxsize=1)
def _supplement() -> dict[str, dict[str, str | int]]:
    return json.loads((DATA_DIRECTORY / "spoken_examples.json").read_text(encoding="utf-8"))


def spoken_content(target: Lexeme) -> tuple[str, str, str]:
    row = _supplement().get(target.lexical_id, {})
    reading = target.reading or str(row.get("reading", ""))
    sentence = str(row.get("example", target.text))
    return reading, sentence, str(row.get("example_reading", ""))


@lru_cache(maxsize=1)
def _sample_targets() -> dict[tuple[str, str, str], tuple[Lexeme, ...]]:
    return {
        (entry.legacy.sample, entry.legacy.entry_id, record.language): record.lexemes
        for chapter in load_catalog().chapters for lesson in chapter.lessons
        for entry in lesson.entries if entry.legacy for record in entry.languages
    }


def sample_spoken_content(sample: str, entry_id: str, code: str, form: str) -> tuple[str, str, str]:
    for target in _sample_targets().get((sample, entry_id, code), ()):
        if target.form == form:
            return spoken_content(target)
    return "", "", ""


@lru_cache(maxsize=1)
def starter_targets() -> dict[str, Lexeme]:
    return {
        target.lexical_id: target
        for chapter in load_catalog().chapters for lesson in chapter.lessons
        for entry in lesson.entries for record in entry.languages for target in record.lexemes
    }
