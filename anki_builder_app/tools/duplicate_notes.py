"""Read-only duplicate-note detection for an Anki deck."""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from anki_builder_app.deck_content.candidate_helpers import split_alt_forms

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class DuplicateNote:
    """One Anki note normalized for duplicate detection."""

    note_id: int
    card_ids: tuple[int, ...]
    note_key: str
    traditional: str
    simplified: str
    pos: str
    pinyin: str
    definition: str
    alt_forms: tuple[str, ...]
    tags: tuple[str, ...]

    @property
    def display_word(self) -> str:
        """Return the best visible word label for this note."""
        return self.traditional or self.simplified or self.note_key or str(self.note_id)


@dataclass(frozen=True)
class DuplicateGroup:
    """A group of notes that share one duplicate key."""

    reason: str
    key: str
    notes: tuple[DuplicateNote, ...]


@dataclass(frozen=True)
class DuplicateCardProgress:
    """Review-progress summary for one Anki card."""

    card_id: int
    queue: int
    card_type: int
    due: int
    interval: int
    factor: int
    reps: int
    lapses: int


def notes_from_anki_info(rows: Iterable[dict]) -> list[DuplicateNote]:
    """Return normalized duplicate-note records from AnkiConnect notesInfo rows."""
    notes: list[DuplicateNote] = []
    for row in rows:
        note_id = row.get("noteId")
        if not isinstance(note_id, int):
            continue
        fields = _fields_from_row(row)
        notes.append(
            DuplicateNote(
                note_id=note_id,
                card_ids=tuple(card_id for card_id in row.get("cards", []) if isinstance(card_id, int)),
                note_key=_clean(fields.get("NoteKey", "")),
                traditional=_clean(fields.get("Traditional", "")),
                simplified=_clean(fields.get("Simplified", "")),
                pos=_clean(fields.get("POS", "")),
                pinyin=_clean(fields.get("Pinyin", "")),
                definition=_clean(fields.get("Definition", "")),
                alt_forms=tuple(_clean(form) for form in split_alt_forms(fields.get("AltForms", "")) if _clean(form)),
                tags=tuple(str(tag).strip() for tag in row.get("tags", []) if str(tag).strip()),
            )
        )
    return notes


def find_duplicate_groups(
    notes: Iterable[DuplicateNote],
    *,
    include_word_overlap: bool = False,
) -> list[DuplicateGroup]:
    """Return duplicate groups ordered from most exact to broadest match."""
    note_list = list(notes)
    groups: list[DuplicateGroup] = []
    groups.extend(_groups_by_key("same NoteKey", _note_key, note_list))
    groups.extend(_groups_by_key("same word + POS + pinyin", _identity_key, note_list))
    if include_word_overlap:
        groups.extend(_word_overlap_groups(note_list))
    return _dedupe_groups(groups)


def progress_from_cards_info(rows: Iterable[dict]) -> dict[int, DuplicateCardProgress]:
    """Return card progress keyed by Anki card id from cardsInfo rows."""
    progress: dict[int, DuplicateCardProgress] = {}
    for row in rows:
        card_id = row.get("cardId")
        if not isinstance(card_id, int):
            continue
        progress[card_id] = DuplicateCardProgress(
            card_id=card_id,
            queue=_int_field(row, "queue"),
            card_type=_int_field(row, "type"),
            due=_int_field(row, "due"),
            interval=_int_field(row, "interval"),
            factor=_int_field(row, "factor"),
            reps=_int_field(row, "reps"),
            lapses=_int_field(row, "lapses"),
        )
    return progress


def format_duplicate_report(
    groups: Iterable[DuplicateGroup],
    progress_by_card: dict[int, DuplicateCardProgress] | None = None,
) -> str:
    """Return a readable duplicate report for console output."""
    group_list = list(groups)
    if not group_list:
        return "No duplicate candidates found."

    lines = [f"Duplicate candidate groups: {len(group_list)}"]
    for index, group in enumerate(group_list, start=1):
        lines.append("")
        lines.append(f"{index}. {group.reason}: {group.key}")
        for note in group.notes:
            lines.append(_format_note_line(note, progress_by_card or {}))
    return "\n".join(lines)


def _fields_from_row(row: dict) -> dict[str, str]:
    raw_fields = row.get("fields") or {}
    fields: dict[str, str] = {}
    for key, value in raw_fields.items():
        if isinstance(value, dict):
            fields[key] = str(value.get("value", ""))
        else:
            fields[key] = str(value)
    return fields


def _clean(value: str) -> str:
    unescaped = html.unescape(str(value))
    no_tags = _HTML_TAG_RE.sub("", unescaped)
    return _SPACE_RE.sub(" ", no_tags).strip()


def _note_key(note: DuplicateNote) -> str:
    return note.note_key


def _identity_key(note: DuplicateNote) -> str:
    word_key = _word_key(note)
    if not word_key:
        return ""
    return "|".join([word_key, note.pos.casefold(), _normalize_pinyin(note.pinyin)])


def _word_key(note: DuplicateNote) -> str:
    forms = _note_forms(note)
    if not forms:
        return ""
    return "/".join(sorted(forms))


def _note_forms(note: DuplicateNote) -> set[str]:
    return {
        _normalize_form(form)
        for form in [note.traditional, note.simplified, *note.alt_forms]
        if _normalize_form(form)
    }


def _normalize_form(value: str) -> str:
    return _clean(value).casefold()


def _normalize_pinyin(value: str) -> str:
    return _SPACE_RE.sub(" ", value.casefold()).strip()


def _groups_by_key(
    reason: str,
    key_fn: Callable[[DuplicateNote], str],
    notes: list[DuplicateNote],
) -> list[DuplicateGroup]:
    buckets: dict[str, list[DuplicateNote]] = {}
    for note in notes:
        key = key_fn(note)
        if not key:
            continue
        buckets.setdefault(key, []).append(note)
    return [
        DuplicateGroup(reason=reason, key=key, notes=tuple(items))
        for key, items in sorted(buckets.items())
        if len(items) > 1
    ]


def _word_overlap_groups(notes: list[DuplicateNote]) -> list[DuplicateGroup]:
    buckets: dict[str, list[DuplicateNote]] = {}
    for note in notes:
        for form in _note_forms(note):
            buckets.setdefault(form, []).append(note)
    return [
        DuplicateGroup(reason="shared Traditional/Simplified/AltForms", key=form, notes=tuple(_unique_notes(items)))
        for form, items in sorted(buckets.items())
        if len(_unique_notes(items)) > 1
    ]


def _unique_notes(notes: Iterable[DuplicateNote]) -> list[DuplicateNote]:
    seen: set[int] = set()
    unique: list[DuplicateNote] = []
    for note in notes:
        if note.note_id in seen:
            continue
        seen.add(note.note_id)
        unique.append(note)
    return unique


def _dedupe_groups(groups: Iterable[DuplicateGroup]) -> list[DuplicateGroup]:
    seen: set[tuple[str, tuple[int, ...]]] = set()
    unique: list[DuplicateGroup] = []
    for group in groups:
        note_ids = tuple(sorted(note.note_id for note in group.notes))
        key = (group.reason, note_ids)
        if key in seen:
            continue
        seen.add(key)
        unique.append(group)
    return unique


def _int_field(row: dict, field_name: str) -> int:
    value = row.get(field_name, 0)
    return value if isinstance(value, int) else 0


def _format_note_line(
    note: DuplicateNote,
    progress_by_card: dict[int, DuplicateCardProgress],
) -> str:
    tags = f" tags={','.join(note.tags)}" if note.tags else ""
    definition = f" def={note.definition[:90]}" if note.definition else ""
    progress = _format_progress(note, progress_by_card)
    return (
        f"   - note={note.note_id} cards={list(note.card_ids)} "
        f"word={note.display_word} pos={note.pos or '-'} pinyin={note.pinyin or '-'}"
        f"{progress}{tags}{definition}"
    )


def _format_progress(
    note: DuplicateNote,
    progress_by_card: dict[int, DuplicateCardProgress],
) -> str:
    parts = [
        (
            f"card={progress.card_id} queue={progress.queue} type={progress.card_type} "
            f"ivl={progress.interval} reps={progress.reps} lapses={progress.lapses} due={progress.due}"
        )
        for card_id in note.card_ids
        if (progress := progress_by_card.get(card_id)) is not None
    ]
    return f" progress=[{'; '.join(parts)}]" if parts else ""
