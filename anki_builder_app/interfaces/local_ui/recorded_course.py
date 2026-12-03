"""Native Anki notes for the recorded Shanghainese starter course."""

from functools import lru_cache
from html import escape
import json
from pathlib import Path
from typing import Any

from anki.collection import AddNoteRequest, Collection

from .multilingual import CARD_CSS, LANGUAGES


CONFIG_KEY = "local_ui_shanghainese_course_v1"
MODEL_NAME = "Language Lab Shanghainese v1"
SOURCE_URL = "https://www.yojik.eu/audiocollections/detailled/wuu-tatoeba-congcong/readme.txt"
ATTRIBUTION = "Shanghai speaker Fu Congcong (傅琮琮). Shtooka and Tatoeba recordings, CC BY 3.0 US."


REFERENCE_FIELDS = {"es": "Spanish", "en": "English", "zh": "Mandarin", "ja": "Japanese", "fr": "French"}
SUPPLEMENT_LANGUAGES = ("es", "ja", "fr")
EXTRA_FIELDS = ("ExampleReading", *(field for code in SUPPLEMENT_LANGUAGES
                                   for field in (REFERENCE_FIELDS[code], "Example" + REFERENCE_FIELDS[code])))


@lru_cache(maxsize=1)
def shanghainese_lessons() -> dict[str, list[dict[str, str]]]:
    path = Path(__file__).with_name("curriculum_data") / "shanghainese.json"
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _translations() -> dict[str, dict[str, tuple[str, str]]]:
    path = Path(__file__).with_name("curriculum_data") / "shanghainese_translations.json"
    return json.loads(path.read_text(encoding="utf-8"))


def references(row: dict[str, str]) -> list[dict[str, str]]:
    translations = {**_translations()[row["clip"]], "en": (row["meaning"], row["example_meaning"]),
                    "zh": (row["mandarin"], row["example_mandarin"])}
    return [{"language": code, "label": name, "word": translations[code][0], "example": translations[code][1]}
            for code, name in LANGUAGES.items()]


def _supplement_fields(row: dict[str, str]) -> dict[str, str]:
    fields = {}
    for code in SUPPLEMENT_LANGUAGES:
        name = REFERENCE_FIELDS[code]
        fields[name], fields["Example" + name] = _translations()[row["clip"]][code]
    return fields


def index(col: Collection) -> dict[str, Any]:
    model_id = col.get_config(CONFIG_KEY)
    if not model_id:
        return {}
    notes = (col.get_note(nid) for nid in col.find_notes(f"mid:{model_id}"))
    return {note["Recording"]: note for note in notes}


def cards_for(rows: list[dict[str, str]], notes: dict[str, Any]) -> list[Any]:
    return [card for row in rows if (note := notes.get(row["clip"])) for card in note.cards()]


def _answer_layout() -> str:
    back = (
        '{{FrontSide}}{{#Reading}}<p class="reading">{{Reading}}</p>{{/Reading}}'
        '<section class="recorded-example"><h3>Example</h3><p class="context" lang="wuu">{{Example}}</p>'
        '{{#ExampleReading}}<p class="reading example-reading">{{ExampleReading}}</p>{{/ExampleReading}}</section>'
        '<details class="references shanghainese-references" open><summary>Translations</summary><div class="translations">'
    )
    for code, name in LANGUAGES.items():
        word = REFERENCE_FIELDS[code]
        example = "Example" + word
        back += (
            "{{#" + word + "}}"
            f'<section class="translation" data-reference-lang="{code}">'
            f'<span class="language">{name}</span><strong lang="{code}">' + "{{" + word + "}}</strong>"
            "{{#" + example + "}}" + f'<p lang="{code}">' + "{{" + example + "}}</p>"
            "{{/" + example + "}}</section>{{/" + word + "}}"
        )
    return back + '</div></details>'


def needs_upgrade(col: Collection) -> bool:
    model_id = col.get_config(CONFIG_KEY)
    model = col.models.get(model_id) if model_id else None
    return model is not None and not set(EXTRA_FIELDS).issubset(field["name"] for field in model["flds"])


def upgrade(col: Collection) -> None:
    model = col.models.get(col.get_config(CONFIG_KEY))
    if [template["name"] for template in model["tmpls"]] != ["Shanghainese comprehension"]:
        raise ValueError("Restore the managed Shanghainese template before adding translations.")
    existing_fields = {field["name"] for field in model["flds"]}
    for field in EXTRA_FIELDS:
        if field not in existing_fields:
            col.models.add_field(model, col.models.new_field(field))
    model["tmpls"][0]["afmt"] = _answer_layout()
    col.models.update_dict(model)
    rows = {row["clip"]: row for lesson in shanghainese_lessons().values() for row in lesson}
    updates = []
    for clip, note in index(col).items():
        row = rows.get(clip)
        if not row:
            continue
        updates_fields = _supplement_fields(row)
        if note["Example"] == escape(row["example"]):
            updates_fields["ExampleReading"] = row["example_reading"]
        changed = False
        for field, value in updates_fields.items():
            if not note[field]:
                note[field] = escape(value)
                changed = True
        if changed:
            updates.append(note)
    if updates:
        col.update_notes(updates)


def prepare(col: Collection, rows: list[dict[str, str]]) -> None:
    model_id = col.get_config(CONFIG_KEY)
    if model_id:
        if needs_upgrade(col):
            upgrade(col)
        model = col.models.get(model_id)
        if model is None:
            raise ValueError("The Shanghainese note type is missing. Restore it before preparing lessons.")
    else:
        if col.models.by_name(MODEL_NAME) is not None:
            raise ValueError("Rename the unmanaged Shanghainese note type before preparing lessons.")
        model = col.models.new(MODEL_NAME)
        model["css"] = CARD_CSS
        for field in ("Shanghainese", "Reading", "English", "Mandarin", "Example", "ExampleEnglish",
                      "ExampleMandarin", "Recording", "Source", *EXTRA_FIELDS):
            col.models.add_field(model, col.models.new_field(field))
        template = col.models.new_template("Shanghainese comprehension")
        template["qfmt"] = '<p class="language">Shanghainese</p><div class="word" lang="wuu">{{Shanghainese}}</div>'
        template["afmt"] = _answer_layout()
        col.models.add_template(model, template)
        model_id = col.models.add_dict(model).id
        col.set_config(CONFIG_KEY, model_id, undoable=True)
        model = col.models.get(model_id)

    deck_id = col.decks.id("Language Lab::Starter draft::Shanghainese")
    existing = index(col)
    additions = []
    for row in rows:
        if row["clip"] in existing:
            continue
        note = col.new_note(model)
        for field, value in {
            "Shanghainese": row["form"], "Reading": row.get("reading", ""),
            "English": row["meaning"], "Mandarin": row["mandarin"], "Example": row["example"],
            "ExampleReading": row["example_reading"], "ExampleEnglish": row["example_meaning"], "ExampleMandarin": row["example_mandarin"],
            "Recording": row["clip"],
            "Source": f"{ATTRIBUTION} {SOURCE_URL}",
            **_supplement_fields(row),
        }.items():
            note[field] = escape(value)
        additions.append(AddNoteRequest(note, deck_id))
    if additions:
        col.add_notes(additions)


def assessment_context(col: Collection, card: Any) -> dict[str, str] | None:
    if card.note().mid == col.get_config(CONFIG_KEY):
        return {"language": "wuu", "language_name": "Shanghainese", "skill": "written_comprehension"}
    return None
