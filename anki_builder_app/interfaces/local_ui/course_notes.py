"""Starter-draft notes with independent language-local lexical targets."""

from collections.abc import Iterator
from contextlib import contextmanager
from html import escape
from typing import Any

from anki.cards import Card
from anki.collection import AddNoteRequest, Collection
from anki.decks import DeckId

from . import multilingual
from .curriculum_content import Entry, Lesson, Lexeme
from .spoken_content import spoken_content, starter_targets

CONFIG_KEY = "local_ui_starter_course_v1"


def registry(col: Collection) -> dict[str, Any]:
    return col.get_config(CONFIG_KEY, {})


@contextmanager
def operation(col: Collection, name: str) -> Iterator[None]:
    step = col.add_custom_undo_entry(name)
    try:
        yield
    except Exception:
        col.merge_undo_entries(step)
        col.undo()
        raise
    else:
        col.merge_undo_entries(step)


def _layout(code: str) -> tuple[str, str]:
    name = multilingual.LANGUAGES[code]
    front = (f'{{{{#{name}}}}}<p class="language">{name}</p><div class="word" lang="{code}">{{{{{name}}}}}</div>'
             f'{{{{/{name}}}}}')
    back = ('{{FrontSide}}' + f'{{{{#{name}Reading}}}}<p class="reading">{{{{{name}Reading}}}}</p>{{{{/{name}Reading}}}}'
            f'<section class="meaning-check">{{{{#{name}Usage}}}}<h2>{{{{{name}Usage}}}}</h2>{{{{/{name}Usage}}}}'
            '{{^' + name + 'Usage}}<h2>{{Meaning}}</h2>{{/' + name + 'Usage}}</section>'
            f'{{{{#{name}Context}}}}<section><h3>Example</h3><p class="context" lang="{code}">'
            f'{{{{{name}Context}}}}</p>{{{{#{name}ContextReading}}}}<p class="reading example-reading">'
            f'{{{{{name}ContextReading}}}}</p>{{{{/{name}ContextReading}}}}</section>{{{{/{name}Context}}}}'
            '<details class="references" open><summary>{{ReferenceLabel}}</summary><div class="translations">')
    for other, label in multilingual.LANGUAGES.items():
        if other != code:
            back += (f'{{{{#{label}References}}}}<section class="translation"><span class="language">{label}</span>'
                     f'<div lang="{other}">{{{{{label}References}}}}</div></section>{{{{/{label}References}}}}')
    return front, back + '</div></details>'


def _ensure_model(col: Collection) -> dict[str, Any]:
    saved = registry(col)
    if saved.get("model_id"):
        if col.models.get(saved["model_id"]) is None:
            raise ValueError("The starter course note type is missing. Restore it before preparing lessons.")
        return saved
    name = "Language Lab starter draft v1"
    if col.models.by_name(name):
        raise ValueError("An unmanaged starter note type already exists. Rename it before preparing this course.")
    model = col.models.new(name)
    model["css"] = multilingual.CARD_CSS + '\n.context {font-size:20px;line-height:1.5;color:#63707b;} .target{font-weight:bold;}'
    for field in ("Meaning", "EntryID", "Source", "ReferenceLabel"):
        col.models.add_field(model, col.models.new_field(field))
    decks = {}
    for code, label in multilingual.LANGUAGES.items():
        for suffix in ("", "Reading", "Context", "ContextReading", "Usage", "References", "LexicalID"):
            col.models.add_field(model, col.models.new_field(label + suffix))
        deck_id = col.decks.id("Language Lab::Starter draft::" + label)
        template = col.models.new_template(label + " comprehension")
        template["did"] = int(deck_id)
        template["qfmt"], template["afmt"] = _layout(code)
        col.models.add_template(model, template)
        decks[code] = int(deck_id)
    saved = {**saved, "model_id": col.models.add_dict(model).id, "decks": decks, "sentence_readings": True}
    col.set_config(CONFIG_KEY, saved, undoable=True)
    return saved


def index(col: Collection) -> dict[str, Any]:
    """Index existing identities without creating notes or changing their fields."""
    result: dict[str, Any] = {"legacy": {}, "course": {}}
    for group in multilingual._registry(col):
        model = col.models.get(group["model_id"])
        if model is None:
            continue
        for nid in col.models.nids(model["id"]):
            note = col.get_note(nid)
            result["legacy"].setdefault((group["sample"], note["EntryID"]), (note, group))
    saved = registry(col)
    if saved.get("model_id"):
        model = col.models.get(saved["model_id"])
        if model is None:
            raise ValueError("The starter course note type is missing. Restore it before preparing lessons.")
        for nid in col.models.nids(model["id"]):
            note = col.get_note(nid)
            key = note["EntryID"]
            if key in result["course"]:
                raise ValueError("Duplicate starter note identities need review before preparing lessons.")
            result["course"][key] = note
    return result


def cards_for(col: Collection, entry: Entry, code: str, saved: dict[str, Any]) -> list[Any]:
    if entry.legacy and not any(key.startswith(entry.entry_id + "::") for key in saved["course"]):
        match = saved["legacy"].get((entry.legacy.sample, entry.legacy.entry_id))
        if match:
            note, _group = match
            return [card for card in note.cards() if card.template()["name"] in (
                multilingual.LANGUAGES[code] + " comprehension", multilingual.LANGUAGES[code] + " prompt")]
    cards: list[Card] = []
    record = next(record for record in entry.languages if record.language == code)
    for slot, target in enumerate(record.lexemes):
        note = saved["course"].get(f"{entry.entry_id}::{slot}")
        if note and note[multilingual.LANGUAGES[code] + "LexicalID"] == target.lexical_id:
            cards.extend(card for card in note.cards() if card.template()["name"] == multilingual.LANGUAGES[code] + " comprehension")
    return cards


def _reference(target: Lexeme, code: str) -> str:
    text = f'<strong lang="{code}">' + escape(target.form) + '</strong>'
    reading, example, _example_reading = spoken_content(target)
    if reading:
        text += '<span class="reading">' + escape(reading) + '</span>'
    if example != target.form:
        text += f'<p lang="{code}">' + escape(example) + '</p>'
    return text


def _fill(note: Any, entry: Entry, slot: int, active: set[str]) -> None:
    note["EntryID"] = f"{entry.entry_id}::{slot}"
    note["Meaning"] = escape(entry.meaning)
    note["Source"] = "Generated starter draft; not independently reviewed. Exact top-500 coverage is incomplete."
    note["ReferenceLabel"] = "Related patterns" if entry.kind == "construction" else "Other languages"
    for record in entry.languages:
        label = multilingual.LANGUAGES[record.language]
        note[label + "References"] = ''.join(_reference(target, record.language) for target in record.lexemes)
        if slot >= len(record.lexemes) or record.language not in active:
            continue
        target = record.lexemes[slot]
        note[label] = escape(target.form)
        note[label + "Usage"] = escape(target.usage if entry.kind == "construction" else entry.meaning)
        note[label + "LexicalID"] = target.lexical_id
        for suffix, value in _spoken_fields(target).items():
            note[label + suffix] = value


def _spoken_fields(target: Lexeme) -> dict[str, str]:
    reading, example, example_reading = spoken_content(target)
    context = escape(example)
    if example == target.text and example != target.form:
        context = (escape(example[:target.start]) + '<span class="target">' +
                   escape(target.form) + '</span>' + escape(example[target.end:]))
    return {"Reading": escape(reading), "Context": context if example != target.form else "",
            "ContextReading": escape(example_reading) if example != target.form else ""}


def _fill_spoken_fields(note: Any, label: str, target: Lexeme) -> None:
    if note[label] == escape(target.form):
        fields = _spoken_fields(target)
        for suffix, value in fields.items():
            field = label + suffix
            if suffix == "ContextReading" and note[label + "Context"] != fields["Context"]:
                continue
            if not note[field]:
                note[field] = value


def upgrade_spoken(col: Collection, saved: dict[str, Any]) -> None:
    model = col.models.get(saved["model_id"])
    if model is None:
        raise ValueError("The starter course note type is missing. Restore it before preparing lessons.")
    codes = {label + " comprehension": code for code, label in multilingual.LANGUAGES.items()}
    if {template["name"] for template in model["tmpls"]} != codes.keys():
        raise ValueError("Restore the managed starter templates before updating lesson cards.")
    fields = {field["name"] for field in model["flds"]}
    for label in multilingual.LANGUAGES.values():
        name = label + "ContextReading"
        if name not in fields:
            col.models.add_field(model, col.models.new_field(name))
    for template in model["tmpls"]:
        template["qfmt"], template["afmt"] = _layout(codes[template["name"]])
    col.models.update_dict(model)
    updates = []
    targets = starter_targets()
    for nid in col.models.nids(model["id"]):
        note = col.get_note(nid)
        original = dict(note.items())
        for label in multilingual.LANGUAGES.values():
            target = targets.get(note[label + "LexicalID"])
            if target:
                _fill_spoken_fields(note, label, target)
        if dict(note.items()) != original:
            updates.append(note)
    if updates:
        col.update_notes(updates)
    col.set_config(CONFIG_KEY, {**saved, "sentence_readings": True}, undoable=True)


def prepare(col: Collection, lessons: list[Lesson], code: str) -> None:
    if code not in multilingual.LANGUAGES:
        raise ValueError("Choose a supported language.")
    existing = registry(col)
    if existing.get("model_id") and not existing.get("sentence_readings"):
        upgrade_spoken(col, existing)
    saved = index(col)
    active = {"es", "en", "zh", "ja", code}
    course = None
    additions = []
    updates = []
    for lesson in lessons:
        for entry in lesson.entries:
            legacy = saved["legacy"].get((entry.legacy.sample, entry.legacy.entry_id)) if entry.legacy else None
            if legacy and not any(key.startswith(entry.entry_id + "::") for key in saved["course"]):
                _note, group = legacy
                if group.get("layout_version") != multilingual.COMPREHENSION_LAYOUT_VERSION:
                    raise ValueError("Update the existing vocabulary card layout before preparing this lesson.")
                if code not in group["languages"]:
                    multilingual.add_language(col, group["id"], code)
                    saved["legacy"] = index(col)["legacy"]
                continue
            if course is None:
                course = _ensure_model(col)
            model = col.models.get(course["model_id"])
            count = max(len(record.lexemes) for record in entry.languages)
            for slot in range(count):
                key = f"{entry.entry_id}::{slot}"
                note = saved["course"].get(key)
                needed = any(record.language in active and slot < len(record.lexemes) for record in entry.languages)
                if note is None and not needed:
                    continue
                if note is None:
                    note = col.new_note(model)
                    _fill(note, entry, slot, active)
                    note.tags = ["starter-draft", "lesson::" + lesson.lesson_id]
                    additions.append(AddNoteRequest(note, DeckId(course["decks"][code])))
                    saved["course"][key] = note
                else:
                    # Only add missing language targets; never replace manual corrections.
                    missing = {record.language for record in entry.languages
                               if record.language in active and slot < len(record.lexemes) and not note[multilingual.LANGUAGES[record.language]]}
                    original = dict(note.items())
                    if missing:
                        _fill(note, entry, slot, missing)
                        for field, value in original.items():
                            if value or not any(field.startswith(multilingual.LANGUAGES[language]) for language in missing):
                                note[field] = value
                    for record in entry.languages:
                        if slot >= len(record.lexemes):
                            continue
                        label = multilingual.LANGUAGES[record.language]
                        target = record.lexemes[slot]
                        _fill_spoken_fields(note, label, target)
                    if note.id and dict(note.items()) != original:
                        updates.append(note)
    if additions:
        col.add_notes(additions)
    if updates:
        col.update_notes(updates)


def study(col: Collection, card_ids: list[str], key: str) -> str:
    if not card_ids:
        raise ValueError("No prepared cards are available for this lesson.")
    saved = registry(col)
    deck_id = saved.get("study_deck_id", 0)
    if deck_id:
        deck = col.decks.get(deck_id, default=False)
        if not deck or not deck["dyn"]:
            raise ValueError("The guided practice deck changed. Restore it before studying.")
        col.sched.empty_filtered_deck(DeckId(deck_id))
    value = col.sched.get_or_create_filtered_deck(DeckId(deck_id))
    if not deck_id and col.decks.id_for_name("Language Lab::Guided lesson") is not None:
        raise ValueError("An unmanaged guided-practice deck already exists. Rename it before studying.")
    value.name = "Language Lab::Guided lesson"
    value.allow_empty = True
    value.config.reschedule = True
    del value.config.search_terms[:]
    term = value.config.search_terms.add()
    term.search = '(' + ' or '.join('cid:' + cid for cid in card_ids) + ') (is:due or is:new)'
    term.limit = len(card_ids)
    term.order = term.DUE
    deck_id = col.sched.add_or_update_filtered_deck(value).id
    col.sched.rebuild_filtered_deck(DeckId(deck_id))
    col.set_config(CONFIG_KEY, {**registry(col), "study_deck_id": int(deck_id), "study_key": key}, undoable=True)
    return str(deck_id)


def assessment_context(col: Collection, card: Any) -> dict[str, str] | None:
    if card.note().mid != registry(col).get("model_id"):
        return None
    for code, name in multilingual.LANGUAGES.items():
        if card.template()["name"] == name + " comprehension":
            return {"language": code, "language_name": name, "skill": "written_comprehension"}
    return None
