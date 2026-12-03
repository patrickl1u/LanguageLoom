"""Repository adapters for practice card lookup."""

from __future__ import annotations

import html
import re

from anki_builder_app.libs.anki_connect import AnkiClientProtocol, escape_anki_query_value
from anki_builder_app.deck_content.candidate_helpers import split_alt_forms
from anki_builder_app.languages.chinese.script import lookup_variants

from anki_builder_app.practice.domain.models import PracticeCard, CardProgress

_TAG_RE = re.compile(r"<[^>]+>")


class PracticeAnkiCardRepository:
    """Read practice card data from Anki through AnkiConnect."""

    def __init__(
        self,
        client: AnkiClientProtocol,
        model_name: str,
        deck_name: str,
    ) -> None:
        self.client = client
        self.model_name = model_name
        self.deck_name = deck_name.strip()

    def find_cards(self, word: str) -> list[PracticeCard]:
        """Return practice cards matching Traditional, Simplified, or AltForms."""
        lookup_terms = self._script_lookup_terms(word)
        note_ids = self._find_matching_note_ids(self.client, lookup_terms)
        if not note_ids:
            return []
        info = self.client.invoke("notesInfo", {"notes": note_ids}) or []
        return [
            card
            for card in self._cards_from_notes_info(info)
            if self._card_matches_lookup_terms(card, set(lookup_terms))
        ]

    def find_one(self, word: str) -> PracticeCard | None:
        """Return the first matching practice card, if any."""
        cards = self.find_cards(word)
        return cards[0] if cards else None

    def get_due_cards(self, limit: int = 10) -> list[tuple[PracticeCard, tuple[CardProgress, ...]]]:
        """Return due practice cards with Anki progress data."""
        return self._cards_with_progress_for_query("is:due", limit)

    def count_due_cards(self) -> int:
        """Return the exact number of due Anki cards in the configured scope."""
        return self._count_cards_for_query("is:due")

    def get_missed_cards(
        self,
        days: int = 1,
        limit: int = 10,
    ) -> list[tuple[PracticeCard, tuple[CardProgress, ...]]]:
        """Return recently failed practice cards with Anki progress data."""
        return self._cards_with_progress_for_query(f"rated:{days}:1", limit)

    def count_missed_cards(self, days: int = 1) -> int:
        """Return the exact number of failed Anki cards in the recent review window."""
        return self._count_cards_for_query(f"rated:{days}:1")

    def get_candidate_weak_cards(
        self,
        limit: int = 50,
    ) -> list[tuple[PracticeCard, tuple[CardProgress, ...]]]:
        """Return cards from useful weak-card Anki queries with progress data."""
        queries = ["rated:1:1", "rated:7:1", "is:due", "prop:lapses>0", "tag:leech"]
        card_ids: list[int] = []
        failed_today_ids = set(self._find_card_ids(self.client, "rated:1:1"))
        failed_recently_ids = set(self._find_card_ids(self.client, "rated:7:1"))
        for query in queries:
            card_ids.extend(self._find_card_ids(self.client, query))
        return self._cards_with_progress_for_card_ids(
            self.client,
            list(dict.fromkeys(card_ids))[:limit],
            failed_today_ids,
            failed_recently_ids,
        )

    def _find_matching_note_ids(
        self,
        client: AnkiClientProtocol,
        lookup_terms: list[str],
    ) -> list[int]:
        note_ids: list[int] = []
        for term in lookup_terms:
            note_ids.extend(self._find_note_ids_by_field(client, "Traditional", term))
            note_ids.extend(self._find_note_ids_by_field(client, "Simplified", term))
            note_ids.extend(self._find_note_ids_by_field(client, "AltForms", term))
        return list(dict.fromkeys(note_ids))

    def _find_note_ids_by_field(
        self,
        client: AnkiClientProtocol,
        field_name: str,
        value: str,
    ) -> list[int]:
        query = (
            f'note:"{escape_anki_query_value(self.model_name)}" '
            f'{field_name}:"{escape_anki_query_value(value)}"'
        )
        return client.invoke("findNotes", {"query": query}) or []

    def _cards_with_progress_for_query(
        self,
        query: str,
        limit: int,
    ) -> list[tuple[PracticeCard, tuple[CardProgress, ...]]]:
        card_ids = self._find_card_ids(self.client, query)[:limit]
        return self._cards_with_progress_for_card_ids(
            self.client,
            card_ids,
            set(),
            set(),
        )

    def _count_cards_for_query(self, query: str) -> int:
        return len(self._find_card_ids(self.client, query))

    def _find_card_ids(self, client: AnkiClientProtocol, query: str) -> list[int]:
        deck_part = (
            f'deck:"{escape_anki_query_value(self.deck_name)}" '
            if self.deck_name
            else ""
        )
        scoped_query = f'{deck_part}note:"{escape_anki_query_value(self.model_name)}" {query}'
        return client.invoke("findCards", {"query": scoped_query}) or []

    def _cards_with_progress_for_card_ids(
        self,
        client: AnkiClientProtocol,
        card_ids: list[int],
        failed_today_ids: set[int],
        failed_recently_ids: set[int],
    ) -> list[tuple[PracticeCard, tuple[CardProgress, ...]]]:
        if not card_ids:
            return []
        card_info = client.invoke("cardsInfo", {"cards": card_ids}) or []
        note_ids = list(dict.fromkeys(_note_id_from_card_info(row) for row in card_info))
        note_ids = [note_id for note_id in note_ids if note_id is not None]
        notes_info = client.invoke("notesInfo", {"notes": note_ids}) or []
        cards_by_note_id = {card.note_id: card for card in self._cards_from_notes_info(notes_info)}
        progress_by_note_id: dict[int, list[CardProgress]] = {}
        for row in card_info:
            progress = _progress_from_card_info(row, failed_today_ids, failed_recently_ids)
            if progress is None:
                continue
            progress_by_note_id.setdefault(progress.note_id, []).append(progress)
        return [
            (card, tuple(progress_by_note_id.get(note_id, [])))
            for note_id, card in cards_by_note_id.items()
            if progress_by_note_id.get(note_id)
        ]

    @staticmethod
    def _script_lookup_terms(word: str) -> list[str]:
        try:
            return lookup_variants(word)
        except RuntimeError:
            return [word]

    @staticmethod
    def _cards_from_notes_info(info: list[dict]) -> list[PracticeCard]:
        cards: list[PracticeCard] = []
        for row in info:
            note_id = row.get("noteId")
            if not isinstance(note_id, int):
                continue
            fields = _fields_from_notes_info_row(row)
            cards.append(
                PracticeCard(
                    note_id=note_id,
                    note_key=fields.get("NoteKey", ""),
                    traditional=html.unescape(fields.get("Traditional", "")).strip(),
                    simplified=html.unescape(fields.get("Simplified", "")).strip(),
                    pos=html.unescape(fields.get("POS", "")).strip(),
                    pinyin=html.unescape(fields.get("Pinyin", "")).strip(),
                    definition_html=fields.get("Definition", ""),
                    definition_text=_strip_html(fields.get("Definition", "")),
                    example_html=fields.get("ExampleFrag", ""),
                    example_text=_strip_html(fields.get("ExampleFrag", "")),
                    alt_forms=tuple(_split_clean_alt_forms(fields.get("AltForms", ""))),
                    fields=fields,
                )
            )
        return cards

    @staticmethod
    def _card_matches_lookup_terms(card: PracticeCard, lookup_terms: set[str]) -> bool:
        if card.traditional in lookup_terms:
            return True
        if card.simplified in lookup_terms:
            return True
        return bool(set(card.alt_forms) & lookup_terms)


def _fields_from_notes_info_row(row: dict) -> dict[str, str]:
    raw_fields = row.get("fields") or {}
    return {
        key: (value.get("value", "") if isinstance(value, dict) else str(value))
        for key, value in raw_fields.items()
    }


def _split_clean_alt_forms(value: str) -> list[str]:
    return [html.unescape(form).strip() for form in split_alt_forms(value) if form.strip()]


def _strip_html(value: str) -> str:
    unescaped = html.unescape(value)
    with_breaks = re.sub(r"(?i)<\s*br\s*/?\s*>", "\n", unescaped)
    stripped = _TAG_RE.sub("", with_breaks)
    return re.sub(r"[ \t\r\f\v]+", " ", stripped).strip()


def _note_id_from_card_info(row: dict) -> int | None:
    note_id = row.get("note") or row.get("noteId")
    return note_id if isinstance(note_id, int) else None


def _progress_from_card_info(
    row: dict,
    failed_today_ids: set[int],
    failed_recently_ids: set[int],
) -> CardProgress | None:
    card_id = row.get("cardId") or row.get("card_id")
    note_id = _note_id_from_card_info(row)
    if not isinstance(card_id, int) or note_id is None:
        return None
    return CardProgress(
        card_id=card_id,
        note_id=note_id,
        queue=_int_field(row, "queue"),
        card_type=_int_field(row, "type"),
        due=_int_field(row, "due"),
        interval=_int_field(row, "interval"),
        factor=_int_field(row, "factor"),
        reps=_int_field(row, "reps"),
        lapses=_int_field(row, "lapses"),
        failed_recently=card_id in failed_recently_ids,
        failed_today=card_id in failed_today_ids,
    )


def _int_field(row: dict, key: str) -> int:
    value = row.get(key, 0)
    return value if isinstance(value, int) else 0
