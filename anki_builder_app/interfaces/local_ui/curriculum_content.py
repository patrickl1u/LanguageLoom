"""Opt-in, pure-data draft curriculum and reproducible wordform coverage audit.

Inventory coverage is not proficiency or review credit. Importing this module
never loads Anki, seeds notes, changes the live catalog, or schedules cards.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict, dataclass
import hashlib
import json
from itertools import pairwise
from pathlib import Path
import re
from typing import Any
import unicodedata


LANGUAGES = ("es", "en", "zh", "ja", "fr")
DATA_DIRECTORY = Path(__file__).with_name("curriculum_data")
_ID = re.compile(r"[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*\Z")


@dataclass(frozen=True)
class LegacyEntry:
    sample: str
    entry_id: str


@dataclass(frozen=True)
class Lexeme:
    lexical_id: str
    form: str
    reading: str
    text: str
    text_reading: str
    start: int
    end: int
    usage: str


@dataclass(frozen=True)
class LanguageRecord:
    language: str
    lexemes: tuple[Lexeme, ...]


@dataclass(frozen=True)
class Entry:
    entry_id: str
    meaning: str
    kind: str
    languages: tuple[LanguageRecord, ...]
    legacy: LegacyEntry | None


@dataclass(frozen=True)
class Lesson:
    lesson_id: str
    order: int
    title: str
    objective: str
    language_notes: tuple[tuple[str, str], ...]
    entries: tuple[Entry, ...]


@dataclass(frozen=True)
class Chapter:
    chapter_id: str
    order: int
    title: str
    lessons: tuple[Lesson, ...]


@dataclass(frozen=True)
class LegacyModule:
    module_id: str
    depth: int
    chapter_ids: tuple[str, ...]


@dataclass(frozen=True)
class Catalog:
    status: str
    limitations: tuple[str, ...]
    languages: tuple[str, ...]
    chapters: tuple[Chapter, ...]
    legacy_modules: tuple[LegacyModule, ...]


@dataclass(frozen=True)
class LessonItem:
    entry_id: str
    meaning: str
    kind: str
    lexemes: tuple[Lexeme, ...]
    legacy: LegacyEntry | None


@dataclass(frozen=True)
class LanguageLesson:
    chapter_id: str
    chapter_order: int
    lesson_id: str
    lesson_order: int
    language: str
    title: str
    objective: str
    language_note: str
    items: tuple[LessonItem, ...]


@dataclass(frozen=True)
class FrequencyItem:
    rank: int
    wordform: str
    count: int


@dataclass(frozen=True)
class FrequencySource:
    source_id: str
    language: str
    url: str
    revision: str
    attribution: str
    license: str
    license_url: str
    license_evidence_url: str
    corpus_url: str
    extraction: str
    ranking_policy: str
    normalization: str
    upstream_sha256: str
    snapshot_sha256: str
    selection_note: str
    items: tuple[FrequencyItem, ...]


@dataclass(frozen=True)
class CoverageReport:
    language: str
    source_id: str
    total: int
    unique_source_forms: int
    covered: int
    percent: float
    matches: tuple[tuple[str, tuple[str, ...]], ...]
    gaps: tuple[FrequencyItem, ...]
    duplicates: tuple[tuple[str, tuple[str, ...]], ...]
    source_duplicates: tuple[tuple[str, tuple[int, ...]], ...]


def normalize_wordform(text: str) -> str:
    """Compare explicit wordforms only, preserving accents and punctuation."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _array(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError("Expected a JSON array")
    return value


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Expected a string")
    return value


def _integer(value: Any) -> int:
    if type(value) is not int:
        raise ValueError("Expected an integer")
    return value


def _json(path: Path) -> dict[str, Any]:
    try:
        return _object(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read curriculum data: {path.name}") from exc


def _lexeme(raw: Any) -> Lexeme:
    data = _object(raw)
    return Lexeme(
        lexical_id=_text(data["lexical_id"]),
        form=_text(data["form"]),
        reading=_text(data["reading"]),
        text=_text(data["text"]),
        text_reading=_text(data["text_reading"]),
        start=_integer(data["start"]),
        end=_integer(data["end"]),
        usage=_text(data["usage"]),
    )


def _entry(raw: Any) -> Entry:
    data = _object(raw)
    records = _object(data["languages"])
    legacy = _object(data["legacy"]) if data.get("legacy") is not None else None
    return Entry(
        _text(data["entry_id"]),
        _text(data["meaning"]),
        _text(data["kind"]),
        tuple(
            LanguageRecord(code, tuple(_lexeme(item) for item in _array(value)))
            for code, value in records.items()
        ),
        LegacyEntry(_text(legacy["sample"]), _text(legacy["entry_id"]))
        if legacy
        else None,
    )


def load_catalog(directory: Path = DATA_DIRECTORY) -> Catalog:
    """Load and validate the opt-in catalog, independently of the existing UI."""
    data = _json(directory / "catalog.json")
    try:
        if data["schema_version"] != 1:
            raise ValueError("Unsupported curriculum schema")
        chapters = []
        for raw_chapter in _array(data["chapters"]):
            chapter = _object(raw_chapter)
            lessons = []
            for raw_lesson in _array(chapter["lessons"]):
                lesson = _object(raw_lesson)
                lessons.append(
                    Lesson(
                        _text(lesson["lesson_id"]),
                        _integer(lesson["order"]),
                        _text(lesson["title"]),
                        _text(lesson["objective"]),
                        tuple(
                            (code, _text(note))
                            for code, note in _object(lesson["language_notes"]).items()
                        ),
                        tuple(_entry(e) for e in _array(lesson["entries"])),
                    )
                )
            chapters.append(
                Chapter(
                    _text(chapter["chapter_id"]),
                    _integer(chapter["order"]),
                    _text(chapter["title"]),
                    tuple(lessons),
                )
            )
        legacy = tuple(
            LegacyModule(
                _text(m["module_id"]),
                _integer(m["depth"]),
                tuple(_text(c) for c in _array(m["chapter_ids"])),
            )
            for m in map(_object, _array(data["legacy_modules"]))
        )
        catalog = Catalog(
            _text(data["status"]),
            tuple(_text(s) for s in _array(data["limitations"])),
            tuple(_text(s) for s in _array(data["languages"])),
            tuple(chapters),
            legacy,
        )
    except KeyError as exc:
        raise ValueError(f"Missing curriculum field: {exc}") from exc
    validate_catalog(catalog)
    return catalog


def _unique_ids(ids: tuple[str, ...], label: str) -> None:
    if len(set(ids)) != len(ids) or any(not _ID.fullmatch(value) for value in ids):
        raise ValueError(f"Invalid or duplicate {label} ID")


def validate_catalog(catalog: Catalog) -> None:
    """Validate identity, pace, alignment, and exact target evidence, not fluency."""
    if (
        catalog.languages != LANGUAGES
        or catalog.status != "generated-draft"
        or not catalog.limitations
    ):
        raise ValueError(
            "Catalog must declare supported languages and draft limitations"
        )
    _unique_ids(tuple(c.chapter_id for c in catalog.chapters), "chapter")
    if not catalog.chapters or [c.order for c in catalog.chapters] != list(
        range(len(catalog.chapters))
    ):
        raise ValueError("Chapter order must be contiguous from zero")
    lesson_ids: list[str] = []
    entry_ids: list[str] = []
    lexical_ids: list[str] = []
    legacy_ids: list[tuple[str, str]] = []
    for chapter in catalog.chapters:
        if not chapter.title.strip() or not chapter.lessons:
            raise ValueError("Chapters need titles and lessons")
        if [lesson.order for lesson in chapter.lessons] != list(
            range(len(chapter.lessons))
        ):
            raise ValueError("Lesson order must be contiguous within its chapter")
        for lesson in chapter.lessons:
            lesson_ids.append(lesson.lesson_id)
            notes = dict(lesson.language_notes)
            if (
                len(lesson.language_notes) != len(LANGUAGES)
                or set(notes) != set(LANGUAGES)
                or not all(notes.values())
            ):
                raise ValueError(
                    "Every lesson needs language-specific notes for all supported languages"
                )
            if (
                not lesson.title.strip()
                or not lesson.objective.strip()
                or not 3 <= len(lesson.entries) <= 8
            ):
                raise ValueError("Lessons need objectives and 3-8 semantic entries")
            counts = dict.fromkeys(LANGUAGES, 0)
            for entry in lesson.entries:
                entry_ids.append(entry.entry_id)
                if not entry.meaning.strip() or entry.kind not in {
                    "word",
                    "phrase",
                    "construction",
                }:
                    raise ValueError(
                        "Entry needs a meaning and word/phrase/construction kind"
                    )
                if len(entry.languages) != 5 or {
                    record.language for record in entry.languages
                } != set(LANGUAGES):
                    raise ValueError(
                        "Every shared entry needs complete supported-language records"
                    )
                if entry.legacy:
                    legacy_ids.append((entry.legacy.sample, entry.legacy.entry_id))
                for record in entry.languages:
                    if not 1 <= len(record.lexemes) <= 3:
                        raise ValueError("A language record needs 1-3 lexical targets")
                    counts[record.language] += len(record.lexemes)
                    for lexeme in record.lexemes:
                        lexical_ids.append(lexeme.lexical_id)
                        if not lexeme.lexical_id.startswith(record.language + "."):
                            raise ValueError(
                                "Lexical ID must be namespaced by language"
                            )
                        if not lexeme.form.strip() or not lexeme.usage.strip():
                            raise ValueError(
                                "Lexical targets need forms and sense/context guidance"
                            )
                        if not 0 <= lexeme.start < lexeme.end <= len(lexeme.text):
                            raise ValueError("Invalid target evidence span")
                        if lexeme.text[lexeme.start : lexeme.end] != lexeme.form:
                            raise ValueError(
                                "Target form must equal its explicit evidence span"
                            )
                        if entry.kind == "construction" and lexeme.form == lexeme.text:
                            raise ValueError(
                                "Function/construction targets need a larger context"
                            )
                        if record.language in {"zh", "ja"} and (
                            not lexeme.reading.strip()
                            or not lexeme.text_reading.strip()
                        ):
                            raise ValueError(
                                "Chinese/Japanese forms and prompts need readings"
                            )
            if max(counts.values()) > 12:
                raise ValueError("Lesson exceeds 12 lexical targets per language")
    _unique_ids(tuple(lesson_ids), "lesson")
    _unique_ids(tuple(entry_ids), "entry")
    _unique_ids(tuple(lexical_ids), "lexical")
    if len(set(legacy_ids)) != len(legacy_ids):
        raise ValueError("Duplicate legacy sample/entry address")
    _unique_ids(tuple(m.module_id for m in catalog.legacy_modules), "legacy module")
    if [m.depth for m in catalog.legacy_modules] != list(
        range(len(catalog.legacy_modules))
    ):
        raise ValueError("Legacy depths must be contiguous from zero")
    chapter_ids = {c.chapter_id for c in catalog.chapters}
    for module in catalog.legacy_modules:
        if (
            not module.chapter_ids
            or len(set(module.chapter_ids)) != len(module.chapter_ids)
            or not set(module.chapter_ids) <= chapter_ids
        ):
            raise ValueError("Legacy mapping references unknown or duplicate chapters")


def lesson_for_language(
    catalog: Catalog, lesson_id: str, language: str
) -> LanguageLesson:
    """Project a shared lesson without conflating language-local targets or progress."""
    if language not in catalog.languages:
        raise ValueError("Unsupported language")
    for chapter in catalog.chapters:
        for lesson in chapter.lessons:
            if lesson.lesson_id == lesson_id:
                return LanguageLesson(
                    chapter.chapter_id,
                    chapter.order,
                    lesson.lesson_id,
                    lesson.order,
                    language,
                    lesson.title,
                    lesson.objective,
                    dict(lesson.language_notes)[language],
                    tuple(
                        LessonItem(
                            e.entry_id,
                            e.meaning,
                            e.kind,
                            next(
                                record.lexemes
                                for record in e.languages
                                if record.language == language
                            ),
                            e.legacy,
                        )
                        for e in lesson.entries
                    ),
                )
    raise ValueError("Unknown lesson ID")


def load_frequency_sources(
    directory: Path = DATA_DIRECTORY,
) -> tuple[FrequencySource, ...]:
    """Read attributed local snapshots and verify their pinned extraction checksums."""
    manifest = _json(directory / "sources.json")
    try:
        if manifest["schema_version"] != 1:
            raise ValueError("Unsupported frequency schema")
        sources = []
        for data in map(_object, _array(manifest["sources"])):
            filename = _text(data["snapshot"])
            if Path(filename).name != filename:
                raise ValueError("Frequency snapshot must be a local filename")
            path = directory / filename
            if hashlib.sha256(path.read_bytes()).hexdigest() != data["snapshot_sha256"]:
                raise ValueError(f"Frequency snapshot checksum mismatch: {filename}")
            raw = _json(path)
            if (
                raw["language"] != data["language"]
                or raw["source_id"] != data["source_id"]
            ):
                raise ValueError("Frequency snapshot identity mismatch")
            items = tuple(
                FrequencyItem(
                    _integer(i["rank"]), _text(i["wordform"]), _integer(i["count"])
                )
                for i in map(_object, _array(raw["items"]))
            )
            if len(items) != 500 or [i.rank for i in items] != list(range(1, 501)):
                raise ValueError(
                    "Frequency snapshots must contain the upstream first 500 ranks"
                )
            if any(not i.wordform.strip() or i.count < 1 for i in items) or any(
                a.count < b.count for a, b in pairwise(items)
            ):
                raise ValueError("Invalid wordform, frequency count or ranking")
            sources.append(
                FrequencySource(
                    source_id=_text(data["source_id"]),
                    language=_text(data["language"]),
                    url=_text(data["url"]),
                    revision=_text(data["revision"]),
                    attribution=_text(data["attribution"]),
                    license=_text(data["license"]),
                    license_url=_text(data["license_url"]),
                    license_evidence_url=_text(data["license_evidence_url"]),
                    corpus_url=_text(data["corpus_url"]),
                    extraction=_text(data["extraction"]),
                    ranking_policy=_text(data["ranking_policy"]),
                    normalization=_text(data["normalization"]),
                    upstream_sha256=_text(data["upstream_sha256"]),
                    snapshot_sha256=_text(data["snapshot_sha256"]),
                    selection_note=_text(data.get("selection_note", "")),
                    items=items,
                )
            )
    except (KeyError, OSError) as exc:
        raise ValueError(f"Invalid frequency source manifest: {exc}") from exc
    if len(sources) != 5 or {s.language for s in sources} != set(LANGUAGES):
        raise ValueError("Need one independent frequency source per supported language")
    for source in sources:
        if (
            not re.fullmatch(r"[a-f0-9]{40}", source.revision)
            or source.license != "CC-BY-SA-4.0"
        ):
            raise ValueError(
                "Sources need pinned revisions and explicit data licensing"
            )
    return tuple(sources)


def audit_coverage(
    catalog: Catalog, sources: tuple[FrequencySource, ...]
) -> tuple[CoverageReport, ...]:
    """Count unique, explicitly taught source wordforms; never infer token matches.

    Only Lexeme.form earns inventory coverage. Prompt/reference text, readings,
    other-language records, substrings, lemmas and synonyms earn no extra credit.
    Repeated normalized source rows neither inflate matches nor duplicate gaps;
    total retains the raw rank count and unique_source_forms makes this explicit.
    """
    targets: dict[str, dict[str, list[str]]] = {
        code: defaultdict(list) for code in LANGUAGES
    }
    for chapter in catalog.chapters:
        for lesson in chapter.lessons:
            for entry in lesson.entries:
                for record in entry.languages:
                    for lexeme in record.lexemes:
                        if lexeme.text[lexeme.start : lexeme.end] != lexeme.form:
                            raise ValueError("Invalid explicit wordform evidence")
                        targets[record.language][
                            normalize_wordform(lexeme.form)
                        ].append(lexeme.lexical_id)
    reports = []
    for source in sources:
        ranked: dict[str, list[int]] = defaultdict(list)
        for item in source.items:
            ranked[normalize_wordform(item.wordform)].append(item.rank)
        matches = tuple(
            (word, tuple(targets[source.language][word]))
            for word in ranked
            if word in targets[source.language]
        )
        gaps = tuple(
            source.items[ranks[0] - 1]
            for word, ranks in ranked.items()
            if word not in targets[source.language]
        )
        duplicates = tuple(
            (word, tuple(ids))
            for word, ids in targets[source.language].items()
            if len(ids) > 1
        )
        source_duplicates = tuple(
            (word, tuple(ranks)) for word, ranks in ranked.items() if len(ranks) > 1
        )
        reports.append(
            CoverageReport(
                source.language,
                source.source_id,
                len(source.items),
                len(ranked),
                len(matches),
                round(100 * len(matches) / len(source.items), 2),
                matches,
                gaps,
                duplicates,
                source_duplicates,
            )
        )
    return tuple(reports)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json",
        action="store_true",
        help="Include every gap and explicit lexical-ID match",
    )
    args = parser.parse_args()
    catalog = load_catalog()
    reports = audit_coverage(catalog, load_frequency_sources())
    if args.json:
        print(
            json.dumps(
                {
                    "status": catalog.status,
                    "limitations": catalog.limitations,
                    "reports": [asdict(report) for report in reports],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"{catalog.status}: inventory coverage only, not learning/review credit.")
        for report in reports:
            print(
                f"{report.language}: {report.covered}/{report.total} ({report.percent}%), "
                f"{len(report.gaps)} gaps, {len(report.duplicates)} repeated targets, "
                f"{report.unique_source_forms} unique source forms, "
                f"{len(report.source_duplicates)} duplicate source forms"
            )
            print(
                "  First gaps: " + ", ".join(item.wordform for item in report.gaps[:20])
            )
        print(
            "Use --json for all ranked gaps and lexical evidence IDs. No 90% coverage claim."
        )


if __name__ == "__main__":
    main()
