"""Real Anki scheduling for an explicitly owned local collection."""

from __future__ import annotations

import hashlib
import secrets
import re
from collections import defaultdict, OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from anki.collection import Collection
from anki.cards import CardId
from anki.decks import DeckId
from anki.scheduler.v3 import CardAnswer

from . import browser, course_notes, media, multilingual, pathways, recorded_course
from .progress import DEMO_SEARCH, DEMO_TAG, progress
from .deck_options import read_options, save_options


class LocalCollection:
    """Access only from the app's single collection executor thread."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.collection: Collection | None = None
        self.pending: dict[str, Any] | None = None

    def open(self, *, seed_sample: bool = True) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        marker = self.directory / ".local-ui-owned"
        path = self.directory / "collection.anki2"
        if path.exists() and not marker.exists():
            raise ValueError("Choose a new local UI directory, not an existing Anki collection.")
        new_collection = not path.exists()
        self.collection = Collection(str(self.directory / "collection.anki2"))
        marker.touch()
        if new_collection and seed_sample:
            deck_id = self.collection.decks.id("Local sample")
            model = self.collection.models.by_name("Basic")
            if model is None:
                raise RuntimeError("Anki Basic note type is unavailable")
            for front, back in (
                ("A small beginning", "One card at a time."),
                ("Where does review history live?", "In this local Anki collection."),
                ("What chooses the next interval?", "Anki's scheduler."),
            ):
                note = self.collection.new_note(model)
                note["Front"], note["Back"] = front, back
                self.collection.add_note(note, deck_id)

        if recorded_course.needs_upgrade(self.collection):
            with course_notes.operation(self.collection, "Add Shanghainese translations"):
                recorded_course.upgrade(self.collection)

    def close(self) -> None:
        self.pending = None
        if self.collection is not None:
            self.collection.close()
            self.collection = None

    def _collection(self) -> Collection:
        if self.collection is None:
            raise RuntimeError("Local collection is not open")
        return self.collection

    def decks(self) -> list[dict[str, Any]]:
        col = self._collection()
        guided_id = course_notes.registry(col).get("study_deck_id")
        decks = col.decks.all_names_and_ids()
        cards_by_deck: dict[str, set[CardId]] = defaultdict(set)
        for deck in decks:
            cards = col.find_cards(f"did:{deck.id}")
            name = deck.name
            # A filtered card can match both its current and original deck.
            while name:
                cards_by_deck[name].update(cards)
                name = name.rpartition("::")[0]
        return [
            {"id": str(deck.id), "name": deck.name,
             "cards": len(cards_by_deck[deck.name]),
             "filtered": bool(col.decks.get(deck.id)["dyn"]), "guided": deck.id == guided_id}
            for deck in decks
        ]

    def workspace(self) -> dict[str, Any]:
        return {"decks": self.decks(), "undo": self.undo_status()}

    def create_deck(self, name: str) -> list[dict[str, Any]]:
        name = name.strip()
        if not name or len(name) > 100 or any(ord(c) < 32 for c in name):
            raise ValueError("Use a deck name of 1 to 100 printable characters.")
        self._collection().decks.id(name)
        return self.decks()

    def next_card(self, deck_id: str, lesson_key: str = "") -> dict[str, Any]:
        col = self._collection()
        if not any(str(deck.id) == deck_id for deck in col.decks.all_names_and_ids()):
            raise ValueError("Choose an available deck.")
        if lesson_key:
            guided = course_notes.registry(col)
            if guided.get("study_key") != lesson_key or guided.get("study_deck_id") != int(deck_id):
                raise ValueError("This guided queue changed. Reopen the lesson to resume.")
        if self.pending is not None and self.pending["deck_id"] == deck_id:
            return self._present()
        col.decks.select(DeckId(int(deck_id)))
        queue = col.sched.get_queued_cards(fetch_limit=1)
        self.pending = None
        if not queue.cards:
            return {"finished": True, "counts": self._counts(queue)}
        queued = queue.cards[0]
        card = col.get_card(queued.card.id)
        card.start_timer()
        self.pending = {
            "token": secrets.token_urlsafe(24), "deck_id": deck_id,
            "card": card, "states": queued.states, "revealed": False,
            "counts": self._counts(queue),
        }
        return self._present()

    @staticmethod
    def _counts(queue: Any) -> dict[str, int]:
        return {"new": queue.new_count, "learning": queue.learning_count,
                "review": queue.review_count}

    def _present(self) -> dict[str, Any]:
        assert self.pending is not None
        item = self.pending
        card = item["card"]
        output = card.render_output()
        result = {
            "finished": False, "token": item["token"], "front": output.question_and_style(),
            "audio": media.rendered_audio(output, revealed=item["revealed"]),
            "css": card.note_type()["css"], "counts": item["counts"],
            "revealed": item["revealed"],
        }
        col = self._collection()
        assessment = (course_notes.assessment_context(col, card) or recorded_course.assessment_context(col, card)
                      or multilingual.assessment_context(col, card))
        if assessment:
            result["assessment"] = assessment
        if item["revealed"]:
            result["back"] = output.answer_and_style()
            result["intervals"] = list(
                col.sched.describe_next_states(item["states"])
            )
        return result

    def reveal(self, token: str) -> dict[str, Any]:
        self._require_pending(token)
        assert self.pending is not None
        self.pending["revealed"] = True
        return self._present()

    def answer(self, token: str, rating: int) -> dict[str, Any]:
        self._require_pending(token)
        assert self.pending is not None
        item = self.pending
        if not item["revealed"]:
            raise ValueError("Show the answer before choosing a rating.")
        if rating not in (1, 2, 3, 4):
            raise ValueError("Choose Again, Hard, Good or Easy.")
        scheduler = self._collection().sched
        answer = scheduler.build_answer(
            card=item["card"], states=item["states"],
            rating=(CardAnswer.AGAIN, CardAnswer.HARD, CardAnswer.GOOD, CardAnswer.EASY)[rating - 1],
        )
        scheduler.answer_card(answer)
        self.pending = None
        return {"saved": True}

    def _require_pending(self, token: str) -> None:
        if self.pending is None or not secrets.compare_digest(self.pending["token"], token):
            raise ValueError("This card changed or was already rated. Refresh the deck.")

    def browse(self, deck_id: str, query: str, state: str, sort: str, page: int,
               lesson: str = "") -> dict[str, Any]:
        col = self._collection()
        lesson_cards = pathways.scoped_card_ids(col, lesson) if lesson else None
        return browser.browse(col, deck_id, query, state, sort, page, lesson_cards)

    def card_detail(self, card_id: str) -> dict[str, Any]:
        return browser.detail(self._collection(), card_id)

    def save_note(self, card_id: str, token: str, fields: dict[str, str], tags: list[str]) -> dict[str, Any]:
        result = browser.update_note(self._collection(), card_id, token, fields, tags)
        self.pending = None
        return result

    def preview_note(self, card_id: str, token: str, fields: dict[str, str], tags: list[str]) -> dict[str, Any]:
        return browser.preview_note(self._collection(), card_id, token, fields, tags)

    def move_cards(self, selected: dict[str, str], deck_id: str) -> dict[str, int]:
        result = browser.move(self._collection(), selected, deck_id)
        self.pending = None
        return result

    def deletion_preview(self, selected: dict[str, str]) -> dict[str, Any]:
        return browser.deletion_preview(self._collection(), selected)

    def delete_notes(self, selected: dict[str, str], confirmed: list[str]) -> dict[str, Any]:
        result = browser.delete(self._collection(), selected, confirmed)
        self.pending = None
        return result

    def suspend_cards(self, selected: dict[str, str], suspended: bool) -> dict[str, int]:
        col = self._collection()
        cards = browser.require_selection(col, selected)
        ids = [card.id for card in cards]
        if suspended:
            col.sched.suspend_cards(ids)
        else:
            col.sched.unsuspend_cards(ids)
        self.pending = None
        return {"cards": len(cards)}

    def undo_status(self) -> dict[str, Any]:
        status = self._collection().undo_status()
        return {"label": status.undo, "step": status.last_step}

    def undo(self, step: int) -> dict[str, Any]:
        col = self._collection()
        status = col.undo_status()
        if not status.undo or step != status.last_step:
            raise ValueError("The last operation changed. Refresh before undoing.")
        col.undo()
        self.pending = None
        return self.undo_status()

    def media_file(self, name: str) -> tuple[Path, str] | None:
        return media.media_file(Path(self._collection().media.dir()), name)

    def progress(self, deck_id: str, days: int) -> dict[str, Any]:
        return progress(self._collection(), deck_id, days, datetime.now(timezone.utc))

    def deck_options(self, deck_id: str) -> dict[str, Any]:
        return read_options(self._collection(), deck_id)

    def save_deck_options(self, deck_id: str, token: str, new: int, reviews: int) -> dict[str, Any]:
        result = save_options(self._collection(), deck_id, token, new, reviews)
        self.pending = None
        return result

    def note_types(self) -> list[dict[str, Any]]:
        col = self._collection()
        return [{"name": model.name, "fields": [f["name"] for f in col.models.get(model.id)["flds"]]}
                for model in col.models.all_names_and_ids()]

    def add_note(self, deck_id: str, note_type: str, fields: dict[str, str], tags: list[str]) -> dict[str, Any]:
        col = self._collection()
        did = browser.require_deck(col, deck_id)
        if col.decks.get(did)["dyn"]:
            raise ValueError("Add notes to an ordinary deck.")
        model = col.models.by_name(note_type)
        if model is None:
            raise ValueError("Choose an available note type.")
        if set(fields) != {field["name"] for field in model["flds"]}:
            raise ValueError("Use the fields for the selected note type.")
        if not any(value.strip() for value in fields.values()) or any(len(value) > 30000 for value in fields.values()):
            raise ValueError("Enter note content with at most 30,000 characters per field.")
        if model["type"] == 1:
            if not re.search(r"\{\{c[1-9][0-9]*::", " ".join(fields.values())):
                raise ValueError("A cloze note needs a {{c1::hidden text}} deletion.")
        if len(tags) > 100 or any(not tag or len(tag) > 100 or any(c.isspace() for c in tag) for tag in tags):
            raise ValueError("Use up to 100 tags without spaces inside each tag.")
        note = col.new_note(model)
        for name, value in fields.items():
            note[name] = value
        note.tags = list(dict.fromkeys(tags))
        col.add_note(note, did)
        self.pending = None
        return {"note_id": str(note.id), "cards": len(note.cards())}

    def pathway(self) -> dict[str, Any]:
        return pathways.overview(self._collection())

    def study_lesson(self, lesson_id: str, language: str, cumulative: bool = True) -> dict[str, str]:
        result = pathways.study(self._collection(), lesson_id, language, cumulative)
        self.pending = None
        return result

    def prepare_lesson(self, module_id: str, language: str, cumulative: bool = True) -> dict[str, str]:
        result = pathways.prepare(self._collection(), module_id, language, cumulative)
        self.pending = None
        return result

    def language_sets(self) -> dict[str, Any]:
        return multilingual.overview(self._collection())

    def create_language_set(self, name: str, sample: str, languages: list[str]) -> dict[str, str]:
        result = multilingual.create_set(self._collection(), name, sample, languages)
        self.pending = None
        return result

    def upgrade_language_set(self, group_id: str) -> dict[str, str]:
        result = multilingual.upgrade_set(self._collection(), group_id)
        self.pending = None
        return result

    def add_set_language(self, group_id: str, language: str) -> dict[str, str]:
        result = multilingual.add_language(self._collection(), group_id, language)
        self.pending = None
        return result

    def add_demo(self) -> dict[str, Any]:
        col = self._collection()
        if col.find_notes(DEMO_SEARCH):
            return {"created": False, "message": "Demo notes already exist. Your history was preserved."}
        samples = [
            ("Good morning", "A friendly greeting to start the day."),
            ("Thank you", "An expression of gratitude."),
            ("See you later", "A casual farewell."),
            ("Excuse me", "A polite way to get attention."),
            ("How are you?", "A question about someone's wellbeing."),
            ("Nice to meet you", "A greeting when meeting someone new."),
            ("A return ticket", "A ticket for the outward and homeward journeys."),
            ("The next stop", "The upcoming station or destination."),
            ("A table for two", "A restaurant reservation for two people."),
            ("Where is the station?", "A question asking for directions."),
            ("Check in", "Register your arrival at a hotel."),
            ("On time", "Arriving at the scheduled time."),
        ]
        undo_entry = col.add_custom_undo_entry("Add synthetic demo")
        decks = [col.decks.id("Demo::Everyday"), col.decks.id("Demo::Travel")]
        for index, (front, back) in enumerate(samples):
            note_type = "Basic" if index < 6 else "Basic (and reversed card)"
            self.add_note(str(decks[index // 6]), note_type, {"Front": front, "Back": back}, [DEMO_TAG])
        reviews = 0
        for deck_id in decks:
            for rating in (4, 3, 2, 1):
                item = self.next_card(str(deck_id))
                if item["finished"]:
                    break
                self.reveal(item["token"])
                self.answer(item["token"], rating)
                reviews += 1
        col.merge_undo_entries(undo_entry)
        self.pending = None
        return {"created": True, "notes": 12, "cards": 18, "reviews": reviews,
                "message": "Added synthetic demo decks and reviews recorded today. Existing cards were preserved."}


class ActivityCollections:
    """Persistent per-account stores, accessed on the collection executor."""

    def __init__(self, directory: Path, max_open: int = 8) -> None:
        if max_open < 1:
            raise ValueError("Keep at least one Activity collection open.")
        self.directory = directory
        self.max_open = max_open
        self.opened: OrderedDict[str, LocalCollection] = OrderedDict()

    def get(self, account_id: str) -> LocalCollection:
        key = hashlib.sha256(account_id.encode("utf-8")).hexdigest()
        owner = self.opened.pop(key, None)
        if owner is None:
            if len(self.opened) >= self.max_open:
                self.opened.popitem(last=False)[1].close()
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            directory = self.directory / key
            directory.mkdir(mode=0o700, exist_ok=True)
            owner = LocalCollection(directory)
            try:
                owner.open(seed_sample=False)
            except Exception:
                owner.close()
                raise
        self.opened[key] = owner
        return owner

    def close(self) -> None:
        while self.opened:
            self.opened.popitem()[1].close()
