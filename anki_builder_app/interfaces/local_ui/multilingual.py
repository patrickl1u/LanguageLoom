"""Small multilingual rehearsal sets stored as native Anki notes and siblings."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from html import escape
import secrets
from typing import Any

from anki.collection import Collection
from anki.cards import Card
from anki.models import NotetypeDict, NotetypeId

from .curriculum import LESSON_ENTRIES, MODULES
from .spoken_content import sample_spoken_content


CONFIG_KEY = "local_ui_language_sets_v1"
COMPREHENSION_LAYOUT_VERSION = 6
LANGUAGES = {"es": "Spanish", "en": "English", "zh": "Chinese", "ja": "Japanese", "fr": "French"}
SAMPLES = {"everyday": "Everyday essentials", "travel": "Travel essentials"}
# Curated rehearsal content, not corpus-ranked words or certified translations.
ENTRIES = {
    "everyday": [
        ("water.n", "Water (noun, substance)", [("agua", ""), ("water", ""), ("水", "shuǐ"), ("水", "みず"), ("eau", "")]),
        ("bread.n", "Bread (noun, food)", [("pan", ""), ("bread", ""), ("面包", "miànbāo"), ("パン", "ぱん"), ("pain", "")]),
        ("book.n", "Book (noun, reading)", [("libro", ""), ("book", ""), ("书", "shū"), ("本", "ほん"), ("livre", "")]),
        ("cat.n", "Cat (noun, animal)", [("gato", ""), ("cat", ""), ("猫", "māo"), ("猫", "ねこ"), ("chat", "")]),
        ("sun.n", "Sun (noun, star)", [("sol", ""), ("sun", ""), ("太阳", "tàiyáng"), ("太陽", "たいよう"), ("soleil", "")]),
        ("eat.v", "Eat (verb, consume food)", [("comer", ""), ("eat", ""), ("吃", "chī"), ("食べる", "たべる"), ("manger", "")]),
    ],
    "travel": [
        ("station.n", "Station (noun, railway)", [("estación", ""), ("station", ""), ("火车站", "huǒchēzhàn"), ("駅", "えき"), ("gare", "")]),
        ("ticket.n", "Ticket (noun, transport)", [("billete", ""), ("ticket", ""), ("票", "piào"), ("切符", "きっぷ"), ("billet", "")]),
        ("hotel.n", "Hotel (noun, accommodation)", [("hotel", ""), ("hotel", ""), ("酒店", "jiǔdiàn"), ("ホテル", "ほてる"), ("hôtel", "")]),
        ("airport.n", "Airport (noun, transport)", [("aeropuerto", ""), ("airport", ""), ("机场", "jīchǎng"), ("空港", "くうこう"), ("aéroport", "")]),
        ("passport.n", "Passport (noun, document)", [("pasaporte", ""), ("passport", ""), ("护照", "hùzhào"), ("パスポート", "ぱすぽーと"), ("passeport", "")]),
        ("exit.n", "Exit (noun, way out)", [("salida", ""), ("exit", ""), ("出口", "chūkǒu"), ("出口", "でぐち"), ("sortie", "")]),
    ],
}
ENTRIES = {**ENTRIES, **LESSON_ENTRIES}
SAMPLES = {**SAMPLES, **{module.sample: module.title for module in MODULES if module.sample not in SAMPLES}}

CARD_CSS = """
.card { font-family: Georgia, serif; color: #20302d; background: #fff; padding: 24px; text-align: center; }
.language { font: 12px sans-serif; text-transform: uppercase; letter-spacing: .16em; color: #176c64; }
.word { font-size: 40px; margin: 20px 0; overflow-wrap: anywhere; }
.reading { color: #63707b; font-size: 15px; }
.translations { text-align: left; max-width: 560px; margin: auto; }
.translation { border-top: 1px solid #d6ddd2; padding: 12px 0; }
.translation strong { display: block; font-size: 24px; }
.meaning-check { max-width: 560px; margin: 20px auto; padding: 16px 0; border-top: 1px solid #d6ddd2; }
.meaning-check h2 { font-size: 24px; font-weight: normal; margin: 8px 0; }
.references { text-align: left; max-width: 560px; margin: 20px auto; }
.references summary { cursor: pointer; color: #176c64; font: 15px sans-serif; }
"""


def _registry(col: Collection) -> list[dict[str, Any]]:
    return col.get_config(CONFIG_KEY, [])


def _group(col: Collection, group_id: str) -> dict[str, Any]:
    for group in _registry(col):
        if group["id"] == group_id:
            return group
    raise ValueError("This language set is unavailable. Refresh the workspace.")


def _model(col: Collection, group: dict[str, Any]) -> NotetypeDict:
    model = col.models.get(NotetypeId(group["model_id"]))
    if model is None:
        raise ValueError("This set's note type is missing. Restore it with Undo or a backup.")
    return model


@contextmanager
def _operation(col: Collection, name: str) -> Iterator[None]:
    step = col.add_custom_undo_entry(name)
    try:
        yield
    except Exception:
        col.merge_undo_entries(step)
        col.undo()
        raise
    else:
        col.merge_undo_entries(step)


def _layout(language: str, languages: list[str]) -> tuple[str, str]:
    name = LANGUAGES[language]
    front = (f'{{{{#{name}}}}}<p class="language">{name}</p>'
             f'<div class="word" lang="{language}">{{{{{name}}}}}</div>'
             f'{{{{/{name}}}}}')
    back = ('{{FrontSide}}' + f'{{{{#{name}Reading}}}}<p class="reading">'
            f'{{{{{name}Reading}}}}</p>{{{{/{name}Reading}}}}'
            '<section class="meaning-check"><h2>{{Meaning}}</h2></section>'
            f'{{{{#{name}Example}}}}<section><h3>Example</h3><p class="context" lang="{language}">'
            f'{{{{{name}Example}}}}</p>{{{{#{name}ExampleReading}}}}<p class="reading example-reading">'
            f'{{{{{name}ExampleReading}}}}</p>{{{{/{name}ExampleReading}}}}</section>{{{{/{name}Example}}}}'
            '<details class="references" open><summary>Other languages</summary>'
            '<div class="translations">')
    for code in languages:
        label = LANGUAGES[code]
        reading = f'{{{{#{label}Reading}}}}<span class="reading">{{{{{label}Reading}}}}</span>{{{{/{label}Reading}}}}'
        if code != language:
            back += (f'{{{{#{label}}}}}<section class="translation"><span class="language">{label}</span>'
                     f'<strong lang="{code}">{{{{{label}}}}}</strong>{reading}</section>{{{{/{label}}}}}')
    return front, back + '</div></details>'


def _append_language(col: Collection, model: NotetypeDict, code: str, deck_id: int) -> None:
    name = LANGUAGES[code]
    for field in (name, name + "Reading", name + "Example", name + "ExampleReading"):
        col.models.add_field(model, col.models.new_field(field))
    template = col.models.new_template(name + " comprehension")
    template["did"] = deck_id
    col.models.add_template(model, template)


def _template_languages(model: NotetypeDict, languages: list[str]) -> dict[str, str]:
    aliases = {LANGUAGES[code] + suffix: code for code in languages for suffix in (" prompt", " comprehension")}
    mapping = {template["name"]: aliases.get(template["name"], "") for template in model["tmpls"]}
    if len(model["tmpls"]) != len(languages) or sorted(mapping.values()) != sorted(languages):
        raise ValueError("This set's templates changed. Restore the language layouts before updating it.")
    return mapping


def _render_layouts(model: NotetypeDict, languages: list[str]) -> None:
    mapping = _template_languages(model, languages)
    for template in model["tmpls"]:
        code = mapping[template["name"]]
        template["name"] = LANGUAGES[code] + " comprehension"
        template["qfmt"], template["afmt"] = _layout(code, languages)


def upgrade_set(col: Collection, group_id: str) -> dict[str, str]:
    group = _group(col, group_id)
    if group.get("layout_version") == COMPREHENSION_LAYOUT_VERSION:
        return {"id": group_id, "message": "Comprehension cards are already up to date. History was preserved."}
    model = deepcopy(_model(col, group))
    fields = {field["name"] for field in model["flds"]}
    for code in group["languages"]:
        for suffix in ("Example", "ExampleReading"):
            field = LANGUAGES[code] + suffix
            if field not in fields:
                col.models.add_field(model, col.models.new_field(field))
    _render_layouts(model, group["languages"])
    model["css"] = CARD_CSS
    with _operation(col, "Update comprehension cards"):
        # Keep each template's ordinal so native Anki retains its scheduled cards.
        col.models.update_dict(model)
        for note_id in col.models.nids(model["id"]):
            note = col.get_note(note_id)
            changed = False
            for code in group["languages"]:
                sample = _sample_fields(group["sample"], note["EntryID"], code)
                if sample is None:
                    continue
                name = LANGUAGES[code]
                form, reading, example, example_reading = sample
                if note[name] != escape(form):
                    continue
                for suffix, value in (("Reading", reading), ("Example", example), ("ExampleReading", example_reading)):
                    if suffix == "ExampleReading" and note[name + "Example"] != escape(example):
                        continue
                    if value and not note[name + suffix]:
                        note[name + suffix] = escape(value)
                        changed = True
            if changed:
                col.update_note(note)
        updated = {**group, "layout_version": COMPREHENSION_LAYOUT_VERSION}
        col.set_config(CONFIG_KEY, [updated if item["id"] == group_id else item for item in _registry(col)], undoable=True)
    return {"id": group_id, "message": "Updated comprehension cards. Notes, card IDs, schedules and review history were retained."}


def assessment_context(col: Collection, card: Card) -> dict[str, str] | None:
    note = card.note()
    for group in _registry(col):
        if group["model_id"] == note.mid and group.get("layout_version") == COMPREHENSION_LAYOUT_VERSION:
            for code in group["languages"]:
                if card.template()["name"] == LANGUAGES[code] + " comprehension":
                    return {"language": code, "language_name": LANGUAGES[code], "skill": "written_comprehension"}
    return None


def _sample_fields(sample: str, entry_id: str, code: str) -> tuple[str, str, str, str] | None:
    for key, _meaning, translations in ENTRIES[sample]:
        if key == entry_id:
            form, reading = translations[list(LANGUAGES).index(code)]
            standard_reading, example, example_reading = sample_spoken_content(sample, entry_id, code, form)
            return form, reading or standard_reading, example, example_reading
    return None


def create_set(col: Collection, name: str, sample: str, languages: list[str]) -> dict[str, str]:
    name = name.strip()
    if not name or len(name) > 64 or "::" in name or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ValueError("Use a set name of 1 to 64 characters, without deck separators or control characters.")
    if sample not in SAMPLES:
        raise ValueError("Choose an available curated sample.")
    if not 2 <= len(languages) <= len(LANGUAGES) or len(set(languages)) != len(languages) or any(
        code not in LANGUAGES for code in languages
    ):
        raise ValueError("Choose at least two different supported languages.")
    root = "Language Lab::" + name
    if col.decks.id_for_name(root) is not None:
        raise ValueError("A set or deck already uses that name. Choose a different set name.")
    group: dict[str, Any] = {"id": secrets.token_hex(8), "name": name, "sample": sample,
                             "languages": list(languages), "decks": {}, "layout_version": COMPREHENSION_LAYOUT_VERSION}
    with _operation(col, "Create multilingual set"):
        root_id = col.decks.id(root)
        model = col.models.new("Language Lab " + group["id"])
        model["css"] = CARD_CSS
        for field in ("Meaning", "EntryID", "Source"):
            col.models.add_field(model, col.models.new_field(field))
        for code in languages:
            deck_id = col.decks.id(root + "::" + LANGUAGES[code])
            group["decks"][code] = int(deck_id)
            _append_language(col, model, code, int(deck_id))
        _render_layouts(model, languages)
        group["model_id"] = col.models.add_dict(model).id
        model = _model(col, group)
        for entry_id, meaning, _translations in ENTRIES[sample]:
            note = col.new_note(model)
            note["EntryID"], note["Meaning"] = entry_id, meaning
            note["Source"] = "Curated POC sample; not a frequency-ranked or certified vocabulary list."
            note.tags = ["anki-builder-multilingual", "sample::" + sample]
            for code in languages:
                fields = _sample_fields(sample, entry_id, code)
                if fields is None:
                    raise ValueError("A sample entry has no translation for this language.")
                label = LANGUAGES[code]
                for suffix, value in zip(("", "Reading", "Example", "ExampleReading"), fields, strict=True):
                    note[label + suffix] = escape(value)
            col.add_note(note, root_id)
        col.set_config(CONFIG_KEY, [*_registry(col), group], undoable=True)
    count = len(ENTRIES[sample])
    return {"id": group["id"], "message": f"Created {name}: {count} shared notes and {count * len(languages)} independently scheduled cards."}


def add_language(col: Collection, group_id: str, code: str) -> dict[str, str]:
    group = _group(col, group_id)
    if code not in LANGUAGES:
        raise ValueError("Choose a supported language.")
    if code in group["languages"]:
        return {"id": group_id, "message": LANGUAGES[code] + " already exists. Existing cards were preserved."}
    if group.get("layout_version") != COMPREHENSION_LAYOUT_VERSION:
        raise ValueError("Update this set's comprehension cards before adding another language.")
    model = deepcopy(_model(col, group))
    notes = [col.get_note(nid) for nid in col.models.nids(model["id"])]
    additions = {}
    for note in notes:
        fields = _sample_fields(group["sample"], note["EntryID"], code)
        if fields is None:
            raise ValueError("A note has no matching sample entry. Review its EntryID before adding a language.")
        additions[note.id] = fields
    languages = [*group["languages"], code]
    root = "Language Lab::" + group["name"]
    if col.decks.id_for_name(root + "::" + LANGUAGES[code]) is not None:
        raise ValueError("The new language's deck already exists. Rename it before expanding this set.")
    with _operation(col, "Add language to set"):
        deck_id = col.decks.id(root + "::" + LANGUAGES[code])
        _append_language(col, model, code, int(deck_id))
        _render_layouts(model, languages)
        col.models.update_dict(model)
        for original in notes:
            note = col.get_note(original.id)
            label = LANGUAGES[code]
            for suffix, value in zip(("", "Reading", "Example", "ExampleReading"), additions[note.id], strict=True):
                note[label + suffix] = escape(value)
            col.update_note(note)
        updated = {**group, "languages": languages, "decks": {**group["decks"], code: int(deck_id)}}
        col.set_config(CONFIG_KEY, [updated if item["id"] == group_id else item for item in _registry(col)], undoable=True)
    return {"id": group_id, "message": f"Added {LANGUAGES[code]} to {group['name']}. Existing translations, card IDs and review history were retained."}


def overview(col: Collection) -> dict[str, Any]:
    groups = []
    for group in _registry(col):
        model = _model(col, group)
        languages = [{"id": code, "name": LANGUAGES[code], "deck_id": str(group["decks"][code]),
                      "deck": col.decks.name(group["decks"][code]), "cards": 0, "reviews": 0, "suspended": 0}
                     for code in group["languages"]]
        mapping = _template_languages(model, group["languages"])
        by_code = {lang["id"]: lang for lang in languages}
        by_template = {name: by_code[code] for name, code in mapping.items()}
        entries = []
        for nid in col.models.nids(model["id"]):
            note = col.get_note(nid)
            cards = {}
            for card in note.cards():
                lang = by_template.get(model["tmpls"][card.ord]["name"])
                if lang:
                    cards[lang["id"]] = str(card.id)
                    lang["cards"] += 1
                    lang["reviews"] += card.reps
                    lang["suspended"] += int(card.queue == -1)
            entries.append({"id": str(nid), "meaning": note["Meaning"], "translations": [
                {"language": lang["id"], "name": lang["name"], "text": note[lang["name"]],
                 "reading": note[lang["name"] + "Reading"], "card_id": cards.get(lang["id"], "")}
                for lang in languages
            ]})
        groups.append({"id": group["id"], "name": group["name"], "sample": group["sample"],
                       "notes": len(entries), "cards": sum(lang["cards"] for lang in languages),
                       "languages": languages, "entries": entries,
                       "needs_comprehension_update": group.get("layout_version") != COMPREHENSION_LAYOUT_VERSION})
    return {"catalog": [{"id": code, "name": name} for code, name in LANGUAGES.items()],
            "samples": [{"id": key, "name": value, "notes": len(ENTRIES[key])} for key, value in SAMPLES.items()],
            "sets": groups}
