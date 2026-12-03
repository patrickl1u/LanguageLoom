"""Read-only missing-media detection for Anki vocabulary notes."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Iterable, Literal

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")

MissingMediaMode = Literal["any", "both", "audio", "sentence-audio"]


@dataclass(frozen=True)
class MediaNote:
    """One Anki note normalized for missing-media detection."""

    note_id: int
    card_ids: tuple[int, ...]
    traditional: str
    simplified: str
    pinyin: str
    pos: str
    example: str
    audio: str
    sentence_audio: str
    tags: tuple[str, ...]

    @property
    def display_word(self) -> str:
        """Return the best visible word label for this note."""
        return self.traditional or self.simplified or str(self.note_id)

    @property
    def missing_audio(self) -> bool:
        """Return whether the note is missing word audio."""
        return not bool(self.audio.strip())

    @property
    def missing_sentence_audio(self) -> bool:
        """Return whether the note is missing sentence audio."""
        return not bool(self.sentence_audio.strip())


@dataclass(frozen=True)
class MediaCardProgress:
    """Review and queue summary for one Anki card."""

    card_id: int
    queue: int
    card_type: int
    due: int
    interval: int
    reps: int
    lapses: int


def media_notes_from_anki_info(rows: Iterable[dict]) -> list[MediaNote]:
    """Return normalized media-note records from AnkiConnect notesInfo rows."""
    notes: list[MediaNote] = []
    for row in rows:
        note_id = row.get("noteId")
        if not isinstance(note_id, int):
            continue
        fields = _fields_from_row(row)
        notes.append(
            MediaNote(
                note_id=note_id,
                card_ids=tuple(card_id for card_id in row.get("cards", []) if isinstance(card_id, int)),
                traditional=_clean(fields.get("Traditional", "")),
                simplified=_clean(fields.get("Simplified", "")),
                pinyin=_clean(fields.get("Pinyin", "")),
                pos=_clean(fields.get("POS", "")),
                example=_clean(fields.get("Example", "") or fields.get("ExampleFrag", "")),
                audio=_clean_sound_field(fields.get("Audio", "")),
                sentence_audio=_clean_sound_field(fields.get("SentenceAudio", "")),
                tags=tuple(str(tag).strip() for tag in row.get("tags", []) if str(tag).strip()),
            )
        )
    return notes


def progress_from_cards_info(rows: Iterable[dict]) -> dict[int, MediaCardProgress]:
    """Return card progress keyed by Anki card id from cardsInfo rows."""
    progress: dict[int, MediaCardProgress] = {}
    for row in rows:
        card_id = row.get("cardId")
        if not isinstance(card_id, int):
            continue
        progress[card_id] = MediaCardProgress(
            card_id=card_id,
            queue=_int_field(row, "queue"),
            card_type=_int_field(row, "type"),
            due=_int_field(row, "due"),
            interval=_int_field(row, "interval"),
            reps=_int_field(row, "reps"),
            lapses=_int_field(row, "lapses"),
        )
    return progress


def find_missing_media_notes(
    notes: Iterable[MediaNote],
    *,
    mode: MissingMediaMode = "any",
) -> list[MediaNote]:
    """Return notes missing word audio, sentence audio, or both."""
    return [note for note in notes if _matches_mode(note, mode)]


def active_notes(
    notes: Iterable[MediaNote],
    progress_by_card: dict[int, MediaCardProgress],
) -> list[MediaNote]:
    """Return notes with at least one non-suspended card."""
    return [
        note
        for note in notes
        if any(progress_by_card.get(card_id, _missing_progress(card_id)).queue != -1 for card_id in note.card_ids)
    ]


def format_missing_media_report(
    notes: Iterable[MediaNote],
    progress_by_card: dict[int, MediaCardProgress] | None = None,
) -> str:
    """Return a readable missing-media report for console output."""
    note_list = list(notes)
    if not note_list:
        return "No missing-media notes found."

    lines = [f"Missing-media notes: {len(note_list)}"]
    for note in note_list:
        missing = _missing_labels(note)
        progress = _format_progress(note, progress_by_card or {})
        tags = f" tags={','.join(note.tags)}" if note.tags else ""
        example = f" example={note.example[:80]}" if note.example else " example=-"
        lines.append(
            f"- note={note.note_id} cards={list(note.card_ids)} word={note.display_word} "
            f"pos={note.pos or '-'} pinyin={note.pinyin or '-'} missing={missing}"
            f"{progress}{tags}{example}"
        )
    return "\n".join(lines)


def _fields_from_row(row: dict) -> dict[str, str]:
    raw_fields = row.get("fields") or {}
    fields: dict[str, str] = {}
    for key, value in raw_fields.items():
        fields[key] = str(value.get("value", "") if isinstance(value, dict) else value)
    return fields


def _clean(value: str) -> str:
    unescaped = html.unescape(str(value))
    no_tags = _HTML_TAG_RE.sub("", unescaped)
    return _SPACE_RE.sub(" ", no_tags).strip()


def _clean_sound_field(value: str) -> str:
    return html.unescape(str(value)).strip()


def _matches_mode(note: MediaNote, mode: MissingMediaMode) -> bool:
    if mode == "audio":
        return note.missing_audio
    if mode == "sentence-audio":
        return note.missing_sentence_audio
    if mode == "both":
        return note.missing_audio and note.missing_sentence_audio
    return note.missing_audio or note.missing_sentence_audio


def _missing_labels(note: MediaNote) -> str:
    labels = []
    if note.missing_audio:
        labels.append("Audio")
    if note.missing_sentence_audio:
        labels.append("SentenceAudio")
    return ",".join(labels)


def _missing_progress(card_id: int) -> MediaCardProgress:
    return MediaCardProgress(card_id=card_id, queue=0, card_type=0, due=0, interval=0, reps=0, lapses=0)


def _format_progress(
    note: MediaNote,
    progress_by_card: dict[int, MediaCardProgress],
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


def _int_field(row: dict, field_name: str) -> int:
    value = row.get(field_name, 0)
    return value if isinstance(value, int) else 0
