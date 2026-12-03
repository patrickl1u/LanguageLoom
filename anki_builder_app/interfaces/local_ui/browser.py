"""Anki-native card browsing and optimistic note mutation for the local rehearsal."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any

from anki.cards import Card, CardId
from anki.collection import Collection
from anki.decks import DeckId
from anki.errors import InvalidInput
from anki.template import TemplateRenderContext

from .media import rendered_audio


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def plain_text(value: str) -> str:
    parser = _TextParser()
    parser.feed(value)
    return " ".join(" ".join(parser.parts).split())


def require_deck(col: Collection, deck_id: str) -> DeckId:
    for deck in col.decks.all_names_and_ids():
        if str(deck.id) == deck_id:
            return deck.id
    raise ValueError("Choose an available deck.")


def scoped_ids(col: Collection, deck_id: str) -> list[CardId]:
    if not deck_id:
        return list(col.find_cards(""))
    did = require_deck(col, deck_id)
    name = col.decks.name(did)
    ids = [card_id for deck in col.decks.all_names_and_ids()
           if deck.name == name or deck.name.startswith(name + "::")
           for card_id in col.find_cards(f"did:{deck.id}")]
    return sorted(set(ids))


def require_card(col: Collection, card_id: str) -> Card:
    if not card_id.isascii() or not card_id.isdecimal() or len(card_id) > 20:
        raise ValueError("Choose an available card.")
    ids = col.find_cards(f"cid:{card_id}")
    if not ids:
        raise ValueError("This card is no longer available. Refresh the browser.")
    return col.get_card(ids[0])


def fingerprint(card: Card) -> str:
    note = card.note()
    snapshot = [note.id, note.mid, note.fields, sorted(note.tags),
                [[c.id, c.did, c.odid, c.ord, c.type, c.queue, c.due, c.ivl, c.reps,
                  c.lapses, c.factor, c.left, c.odue, c.flags] for c in note.cards()]]
    return hashlib.sha256(json.dumps(snapshot, ensure_ascii=True).encode()).hexdigest()


def card_state(card: Card) -> str:
    if card.queue == -1:
        return "Suspended"
    if card.queue < -1:
        return "Buried"
    return {0: "New", 1: "Learning", 2: "Review", 3: "Relearning"}.get(card.type, "Other")


def due_label(col: Collection, card: Card) -> str:
    if card.queue < 0:
        return "Not scheduled"
    if card.type == 0:
        return "New"
    if card.queue == 1:
        return datetime.fromtimestamp(card.due, timezone.utc).strftime("%d %b %H:%M UTC")
    if card.queue in (2, 3):
        delta = card.due - col.sched.today
        return "Due" if delta <= 0 else f"In {delta} day{'s' if delta != 1 else ''}"
    return "Filtered preview"


def row(col: Collection, card: Card) -> dict[str, Any]:
    note = card.note()
    deck = col.decks.get(card.did)
    return {
        "id": str(card.id), "note_id": str(note.id), "token": fingerprint(card),
        "front": plain_text(note.fields[0])[:140] if note.fields else "",
        "deck": deck["name"] if deck else "Unavailable", "deck_id": str(card.did),
        "note_type": note.note_type()["name"], "card_type": card.template()["name"],
        "state": card_state(card), "due": due_label(col, card),
        "interval": card.ivl, "reviews": card.reps, "lapses": card.lapses,
        "tags": note.tags, "sibling_count": len(note.cards()),
    }


def browse(col: Collection, deck_id: str, query: str, state: str,
           sort: str, page: int, lesson_cards: list[str] | None = None) -> dict[str, Any]:
    ids = set(scoped_ids(col, deck_id))
    if lesson_cards is not None:
        ids.intersection_update(int(card_id) for card_id in lesson_cards)
    filters = {"all": "", "new": "is:new", "learning": "is:learn", "review": "is:review",
               "due": "is:due", "suspended": "is:suspended", "buried": "is:buried"}
    if state not in filters or sort not in {"front", "deck", "state", "reviews", "lapses"}:
        raise ValueError("Choose a supported filter and sort.")
    try:
        for search in (query.strip(), filters[state]):
            if search:
                ids.intersection_update(col.find_cards(search))
    except InvalidInput as exc:
        raise ValueError("Check the Anki search expression and try again.") from exc
    items = [row(col, col.get_card(card_id)) for card_id in sorted(ids)]
    items.sort(key=lambda item: item[sort].casefold() if isinstance(item[sort], str)
               else -item[sort])
    pages = max(1, (len(items) + 29) // 30)
    page = max(1, min(page, pages))
    offset = (page - 1) * 30
    return {"items": items[offset:offset + 30], "total": len(items),
            "page": page, "pages": pages, "offset": offset}


def detail(col: Collection, card_id: str) -> dict[str, Any]:
    card = require_card(col, card_id)
    note = card.note()
    output = card.render_output()
    return {**row(col, card), "fields": dict(note.items()), "front_html": output.question_and_style(),
            "back_html": output.answer_and_style(), "audio": rendered_audio(output, revealed=True),
            "siblings": [{"id": str(c.id), "deck": col.decks.name(c.did)} for c in note.cards()]}


def require_selection(col: Collection, selected: dict[str, str]) -> list[Card]:
    if not selected or len(selected) > 200:
        raise ValueError("Select between 1 and 200 cards.")
    cards = [require_card(col, card_id) for card_id in selected]
    if any(fingerprint(card) != selected[str(card.id)] for card in cards):
        raise ValueError("Cards changed since you opened them. Refresh and review your selection.")
    return cards


def preview_note(col: Collection, card_id: str, token: str,
                 fields: dict[str, str], tags: list[str]) -> dict[str, Any]:
    card = require_selection(col, {card_id: token})[0]
    note = card.note()
    if set(fields) != set(note.keys()) or any(len(value) > 30000 for value in fields.values()):
        raise ValueError("Use the current note fields, at most 30,000 characters each.")
    for name, value in fields.items():
        note[name] = value
    note.tags = tags
    output = TemplateRenderContext.from_card_layout(
        note, card, note.note_type(), card.template(), fill_empty=False,
    ).render()
    return {"front_html": output.question_and_style(), "back_html": output.answer_and_style(),
            "audio": rendered_audio(output, revealed=True)}


def update_note(col: Collection, card_id: str, token: str,
                fields: dict[str, str], tags: list[str]) -> dict[str, Any]:
    card = require_selection(col, {card_id: token})[0]
    note = card.note()
    if set(fields) != set(note.keys()) or not any(value.strip() for value in fields.values()):
        raise ValueError("Keep the existing field names and at least one nonempty field.")
    if any(len(value) > 30000 for value in fields.values()):
        raise ValueError("Each field must be at most 30,000 characters.")
    if note.note_type()["type"] == 1 and (
        set(re.findall(r"\{\{c([1-9][0-9]*)::", " ".join(note.fields)))
        != set(re.findall(r"\{\{c([1-9][0-9]*)::", " ".join(fields.values())))
    ):
        raise ValueError("Keep the existing cloze numbers when editing, so card identities are retained.")
    if len(tags) > 100 or any(not tag or len(tag) > 100 or any(c.isspace() for c in tag) for tag in tags):
        raise ValueError("Use up to 100 tags without spaces inside each tag.")
    for name, value in fields.items():
        note[name] = value
    note.tags = list(dict.fromkeys(tags))
    col.update_note(note)
    return detail(col, card_id)


def move(col: Collection, selected: dict[str, str], deck_id: str) -> dict[str, int]:
    cards = require_selection(col, selected)
    destination = require_deck(col, deck_id)
    deck = col.decks.get(destination)
    if deck["dyn"] or any(c.odid for c in cards):
        raise ValueError("Move cards between ordinary decks; return filtered cards home first.")
    col.set_deck([card.id for card in cards], destination)
    return {"cards": len(cards)}


def deletion_preview(col: Collection, selected: dict[str, str]) -> dict[str, Any]:
    cards = require_selection(col, selected)
    notes = {card.nid: card.note() for card in cards}
    siblings = [c for note in notes.values() for c in note.cards()]
    return {"note_ids": sorted(str(nid) for nid in notes), "notes": len(notes),
            "cards": len(siblings), "decks": sorted({col.decks.name(c.did) for c in siblings})}


def delete(col: Collection, selected: dict[str, str], confirmed: list[str]) -> dict[str, Any]:
    preview = deletion_preview(col, selected)
    if sorted(confirmed) != preview["note_ids"]:
        raise ValueError("Review the note and sibling-card counts before deleting.")
    cards = require_selection(col, selected)
    col.remove_notes(list(dict.fromkeys(card.nid for card in cards)))
    return preview
