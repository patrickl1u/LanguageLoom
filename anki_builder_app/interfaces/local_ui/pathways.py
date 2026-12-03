"""Aligned starter chapters/lessons projected from native Anki identities."""

from functools import lru_cache
from typing import Any

from anki.collection import Collection

from . import course_notes, multilingual, recorded_course
from .browser import plain_text
from .curriculum_content import audit_coverage, load_catalog, load_frequency_sources
from .recorded_course import shanghainese_lessons
from .spoken_content import spoken_content


@lru_cache(maxsize=1)
def _content() -> tuple[Any, tuple[Any, ...], tuple[Any, ...]]:
    catalog = load_catalog()
    sources = load_frequency_sources()
    return catalog, sources, audit_coverage(catalog, sources)


def _find(lesson_id: str) -> tuple[Any, Any]:
    catalog, _sources, _coverage = _content()
    aliases = {item.module_id: next(lesson.lesson_id for chapter in catalog.chapters
                                  for lesson in chapter.lessons if chapter.chapter_id == (item.module_id if item.module_id in {c.chapter_id for c in catalog.chapters} else item.chapter_ids[0]))
               for item in catalog.legacy_modules}
    lesson_id = aliases.get(lesson_id, lesson_id)
    for chapter in catalog.chapters:
        for lesson in chapter.lessons:
            if lesson.lesson_id == lesson_id:
                return chapter, lesson
    raise ValueError("Choose an available starter lesson.")


def overview(col: Collection) -> dict[str, Any]:
    catalog, sources, coverage = _content()
    saved = course_notes.index(col)
    modules: list[dict[str, Any]] = []
    recording_path = shanghainese_lessons()
    recording_notes = recorded_course.index(col)
    for chapter in catalog.chapters:
        for lesson in chapter.lessons:
            languages = {}
            for code in multilingual.LANGUAGES:
                cards = [card for entry in lesson.entries for card in course_notes.cards_for(col, entry, code, saved)]
                targets = [target for entry in lesson.entries for record in entry.languages
                           if record.language == code for target in record.lexemes]
                words: list[str] = []
                terms = []
                for entry in lesson.entries:
                    record = next(record for record in entry.languages if record.language == code)
                    existing = course_notes.cards_for(col, entry, code, saved)
                    for i, target in enumerate(record.lexemes):
                        words.append(plain_text(existing[i].note()[multilingual.LANGUAGES[code]])
                                     if i < len(existing) else target.form)
                        reading, example, example_reading = spoken_content(target)
                        terms.append({"form": target.form, "reading": reading,
                                      "meaning": entry.meaning, "example": example,
                                      "example_reading": example_reading})
                practiced = sum(card.reps > 0 for card in cards)
                state = "new" if not cards else "ready" if not practiced else "practiced" if practiced == len(targets) else "practicing"
                languages[code] = {"language": code, "card_ids": [str(card.id) for card in cards],
                                   "cards": len(cards), "expected": len(targets), "practiced": practiced,
                                   "reviews": sum(card.reps for card in cards), "state": state,
                                   "words": words, "terms": terms,
                                   "examples": [term["example"] for term in terms],
                                   "language_note": dict(lesson.language_notes)[code],
                                   "needs_update": False}
            recorded = recording_path[lesson.lesson_id]
            cards = recorded_course.cards_for(recorded, recording_notes)
            practiced = sum(card.reps > 0 for card in cards)
            state = "new" if not cards else "ready" if not practiced else "practiced" if practiced == len(recorded) else "practicing"
            languages["wuu"] = {
                "language": "wuu", "card_ids": [str(card.id) for card in cards],
                "cards": len(cards), "expected": len(recorded), "practiced": practiced,
                "reviews": sum(card.reps for card in cards), "state": state,
                "words": [row["form"] for row in recorded],
                "terms": [{**{key: row[key] for key in ("form", "meaning", "mandarin", "reading", "example",
                                                       "example_reading", "example_meaning", "example_mandarin")},
                           "references": recorded_course.references(row)} for row in recorded],
                "language_note": recorded_course.ATTRIBUTION, "source_url": recorded_course.SOURCE_URL,
            }
            if lesson.lesson_id == "numbers-time.counting":
                languages["wuu"]["title"] = "Numbers and quantities"
                languages["wuu"]["subtitle"] = "Ask how many and listen for numbers in shopping phrases."
            modules.append({"id": lesson.lesson_id, "depth": len(modules), "title": lesson.title,
                            "subtitle": lesson.objective, "stage": chapter.title,
                            "chapter_id": chapter.chapter_id, "chapter_order": chapter.order,
                            "lesson_order": lesson.order, "notes": len(lesson.entries), "lessons": languages})
    language_options = [{"id": code, "name": name} for code, name in multilingual.LANGUAGES.items()]
    language_options.append({"id": "wuu", "name": "Shanghainese"})
    return {"languages": language_options,
            "chapters": [{"id": c.chapter_id, "title": c.title, "order": c.order,
                          "lessons": [lesson.lesson_id for lesson in c.lessons]} for c in catalog.chapters],
            "modules": modules, "status": "Starter draft", "limitations": list(catalog.limitations),
            "coverage": [{"language": r.language, "covered": r.covered, "total": r.total, "percent": r.percent} for r in coverage],
            "sources": [{"language": s.language, "url": s.url, "license": s.license, "attribution": s.attribution} for s in sources]}


def _scope(lesson_id: str, cumulative: bool) -> list[Any]:
    _chapter, selected = _find(lesson_id)
    if not cumulative:
        return [selected]
    catalog, _sources, _coverage = _content()
    result = []
    for chapter in catalog.chapters:
        for lesson in chapter.lessons:
            result.append(lesson)
            if lesson.lesson_id == selected.lesson_id:
                return result
    raise ValueError("Choose an available starter lesson.")


def prepare(col: Collection, lesson_id: str, code: str, cumulative: bool = True) -> dict[str, str]:
    if code != "wuu" and code not in multilingual.LANGUAGES:
        raise ValueError("Choose a supported language.")
    lessons = _scope(lesson_id, cumulative)
    with course_notes.operation(col, "Prepare cumulative practice" if cumulative else "Prepare lesson"):
        if code == "wuu":
            catalog = shanghainese_lessons()
            recorded_course.prepare(col, [row for lesson in lessons for row in catalog[lesson.lesson_id]])
        else:
            course_notes.prepare(col, lessons, code)
    return {"id": lessons[-1].lesson_id, "message": "Practice prepared. Existing card IDs and reviews retained."}


def study(col: Collection, lesson_id: str, code: str, cumulative: bool = True) -> dict[str, str]:
    ids = cards(col, lesson_id, code, cumulative)
    saved = course_notes.registry(col)
    if ids and code == "wuu" and recorded_course.needs_upgrade(col):
        with course_notes.operation(col, "Add Shanghainese translations"):
            recorded_course.upgrade(col)
    elif ids and code != "wuu" and saved.get("model_id") and not saved.get("sentence_readings"):
        with course_notes.operation(col, "Update starter card examples"):
            course_notes.upgrade_spoken(col, saved)
    key = f"{lesson_id}/{code}/{int(cumulative)}"
    return {"deck_id": course_notes.study(col, ids, key), "lesson_key": key}


def cards(col: Collection, lesson_id: str, code: str, cumulative: bool = True) -> list[str]:
    if code != "wuu" and code not in multilingual.LANGUAGES:
        raise ValueError("Choose a supported language.")
    lessons = _scope(lesson_id, cumulative)
    if code == "wuu":
        catalog = shanghainese_lessons()
        notes = recorded_course.index(col)
        return [str(card.id) for lesson in lessons for card in recorded_course.cards_for(catalog[lesson.lesson_id], notes)]
    saved = course_notes.index(col)
    return list(dict.fromkeys(str(card.id) for lesson in lessons for entry in lesson.entries
                              for card in course_notes.cards_for(col, entry, code, saved)))


def scoped_card_ids(col: Collection, key: str) -> list[str]:
    lesson_id, separator, scope = key.partition("/")
    language, _, cumulative = scope.partition("/")
    if not separator or cumulative not in {"0", "1"}:
        raise ValueError("Choose a valid lesson scope.")
    return cards(col, lesson_id, language, cumulative == "1")
