"""Pure validation and transformation for isolated study-target deck clones."""

from __future__ import annotations

import hashlib
import html
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from html.parser import HTMLParser
import json
import re
from typing import Literal

from anki_builder_app.libs.anki_connect.media import (
    MAX_MEDIA_FILENAME_BYTES,
    require_no_casefold_media_collisions,
    require_normalized_media_filename,
)

_LEGACY_OPERATION_TAG_RE = re.compile(r"anki_builder_op_[0-9a-f]{64}\Z")
_SOUND_REFERENCE_RE = re.compile(r"\[sound:([^\]\r\n]+)\]")
_HTML_SRC_RE = re.compile(
    r"""
    (?P<prefix>(?<![\w:-])src\s*=\s*)
    (?:
        "(?P<double>[^"]*)"
        |'(?P<single>[^']*)'
        |(?P<bare>[^\s"'=<>`]+)
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)
_MEDIA_SLUG_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_UNSUPPORTED_EMBEDDED_MEDIA_RE = re.compile(
    r"(?:\b(?:poster|srcset)\s*=|\burl\s*\(|<\s*(?:script|style)\b)",
    re.IGNORECASE,
)

MediaReferenceKind = Literal["sound", "html_src"]


@dataclass(frozen=True, slots=True)
class SourceCardDeck:
    """Exact source deck placement for one card reported by cardsInfo."""

    source_card_id: int
    deck_name: str


@dataclass(frozen=True, slots=True, order=True)
class MediaReference:
    """One local Anki media reference found in a normalized note field."""

    field_name: str
    kind: MediaReferenceKind
    filename: str


@dataclass(frozen=True, slots=True, order=True)
class MediaNameMapping:
    """Deterministic source-to-destination Anki media filename mapping."""

    source_filename: str
    destination_filename: str


@dataclass(frozen=True, slots=True)
class SourceNoteSnapshot:
    """Validated source note content without any destination identity."""

    source_note_id: int
    model_name: str
    source_deck_name: str
    note_key_field: str
    note_key: str
    fields: tuple[tuple[str, str], ...]
    tags: tuple[str, ...]
    cards: tuple[SourceCardDeck, ...]
    media_references: tuple[MediaReference, ...]

    def fields_dict(self) -> dict[str, str]:
        """Return a detached field mapping suitable for transformation."""

        return dict(self.fields)


@dataclass(frozen=True, slots=True)
class StudyTargetCloneSnapshot:
    """Stable, complete source-deck snapshot prepared for clone planning."""

    source_deck_root: str
    note_key_field: str
    model_name: str
    notes: tuple[SourceNoteSnapshot, ...]
    media_filenames: tuple[str, ...]
    content_fingerprint: str


@dataclass(frozen=True, slots=True)
class PreparedCloneNote:
    """One fresh addNotes payload plan linked to its source only for journaling."""

    source_note_id: int
    source_deck_name: str
    destination_deck_name: str
    model_name: str
    note_key_field: str
    note_key: str
    fields: tuple[tuple[str, str], ...]
    tags: tuple[str, ...]

    def add_note_payload(self) -> dict[str, object]:
        """Return a detached payload that asks Anki to allocate fresh identities."""

        return {
            "deckName": self.destination_deck_name,
            "modelName": self.model_name,
            "fields": dict(self.fields),
            "tags": list(self.tags),
            "options": {"allowDuplicate": True},
        }


@dataclass(frozen=True, slots=True)
class PreparedStudyTargetClone:
    """Pure destination plan consumed later by a guarded operator service."""

    source_content_fingerprint: str
    destination_target_id: str
    destination_deck_root: str
    note_key_field: str
    model_name: str
    notes: tuple[PreparedCloneNote, ...]
    media_name_map: tuple[MediaNameMapping, ...]
    content_fingerprint: str

    def add_note_payloads(self) -> list[dict[str, object]]:
        """Return fresh detached addNotes payloads in deterministic order."""

        return [note.add_note_payload() for note in self.notes]


def build_clone_snapshot(
    note_rows: Iterable[Mapping[str, object]],
    card_rows: Iterable[Mapping[str, object]],
    *,
    source_deck_root: str,
    note_key_field: str = "NoteKey",
) -> StudyTargetCloneSnapshot:
    """Validate exact notesInfo/cardsInfo rows into a stable source snapshot."""

    source_root = _validated_deck_root(source_deck_root, "source deck root")
    key_field = _required_text(note_key_field, "note key field")
    cards_by_id = _normalize_card_rows(card_rows, source_deck_root=source_root)
    notes: list[SourceNoteSnapshot] = []
    seen_note_ids: set[int] = set()
    seen_card_ids: set[int] = set()
    seen_note_keys: set[str] = set()

    for raw_row in note_rows:
        row = _required_mapping(raw_row, "notesInfo row")
        note_id = _positive_int(row.get("noteId"), "notesInfo noteId")
        if note_id in seen_note_ids:
            raise ValueError(f"duplicate notesInfo noteId: {note_id}")
        seen_note_ids.add(note_id)
        model_name = _required_text(row.get("modelName"), "notesInfo modelName")
        fields = _normalize_note_fields(row.get("fields"))
        note_key = fields.get(key_field)
        if note_key is None or not note_key.strip():
            raise ValueError(f"notesInfo note {note_id} is missing {key_field!r}")
        if note_key in seen_note_keys:
            raise ValueError(f"duplicate semantic note key: {note_key!r}")
        seen_note_keys.add(note_key)
        tags = _normalize_tags(row.get("tags"))
        source_card_ids = _normalize_id_list(
            row.get("cards"), label=f"notesInfo note {note_id} cards"
        )
        if not source_card_ids:
            raise ValueError(f"notesInfo note {note_id} has no cards")

        cards: list[SourceCardDeck] = []
        note_decks: set[str] = set()
        for card_id in source_card_ids:
            if card_id in seen_card_ids:
                raise ValueError(f"source card {card_id} belongs to multiple notes")
            seen_card_ids.add(card_id)
            card = cards_by_id.get(card_id)
            if card is None:
                raise ValueError(f"cardsInfo row is missing for source card {card_id}")
            if card.note_id is not None and card.note_id != note_id:
                raise ValueError(
                    f"cardsInfo card {card_id} points to note {card.note_id}, not {note_id}"
                )
            if card.model_name is not None and card.model_name != model_name:
                raise ValueError(
                    f"cardsInfo card {card_id} model does not match note {note_id}"
                )
            note_decks.add(card.deck_name)
            cards.append(
                SourceCardDeck(source_card_id=card.card_id, deck_name=card.deck_name)
            )
        if len(note_decks) != 1:
            raise ValueError(
                f"source note {note_id} has cards in multiple exact decks: "
                f"{sorted(note_decks)!r}"
            )
        source_deck_name = next(iter(note_decks))
        media_references = tuple(
            reference
            for reference in extract_local_media_references(fields)
            if reference.field_name != key_field
        )
        notes.append(
            SourceNoteSnapshot(
                source_note_id=note_id,
                model_name=model_name,
                source_deck_name=source_deck_name,
                note_key_field=key_field,
                note_key=note_key,
                fields=tuple(sorted(fields.items())),
                tags=tags,
                cards=tuple(sorted(cards, key=lambda value: value.source_card_id)),
                media_references=media_references,
            )
        )

    if not notes:
        raise ValueError("source clone snapshot must contain at least one note")
    unexpected_card_ids = set(cards_by_id) - seen_card_ids
    if unexpected_card_ids:
        raise ValueError(
            "cardsInfo contains cards outside the exact notesInfo snapshot: "
            f"{sorted(unexpected_card_ids)!r}"
        )
    model_names = {note.model_name for note in notes}
    if len(model_names) != 1:
        raise ValueError(
            f"source clone snapshot contains multiple note models: {sorted(model_names)!r}"
        )
    normalized_notes = tuple(
        sorted(notes, key=lambda value: (value.note_key, value.source_note_id))
    )
    media_filenames = tuple(
        sorted(
            {
                reference.filename
                for note in normalized_notes
                for reference in note.media_references
            }
        )
    )
    canonical = {
        "source_deck_root": source_root,
        "note_key_field": key_field,
        "model_name": next(iter(model_names)),
        "media_filenames": list(media_filenames),
        "notes": [_source_note_fingerprint_data(note) for note in normalized_notes],
    }
    return StudyTargetCloneSnapshot(
        source_deck_root=source_root,
        note_key_field=key_field,
        model_name=next(iter(model_names)),
        notes=normalized_notes,
        media_filenames=media_filenames,
        content_fingerprint=_fingerprint(canonical),
    )


def map_clone_deck_name(
    source_deck_name: str,
    *,
    source_deck_root: str,
    destination_deck_root: str,
) -> str:
    """Map an exact source root or subdeck below a distinct destination root."""

    source_root = _validated_deck_root(source_deck_root, "source deck root")
    destination_root = _validated_deck_root(
        destination_deck_root, "destination deck root"
    )
    source_name = _validated_deck_root(source_deck_name, "source deck name")
    if source_name == source_root:
        return destination_root
    prefix = f"{source_root}::"
    if not source_name.startswith(prefix):
        raise ValueError(
            f"source deck {source_name!r} is outside root {source_root!r}"
        )
    return f"{destination_root}::{source_name[len(prefix):]}"


def extract_local_media_references(
    fields: Mapping[str, str],
) -> tuple[MediaReference, ...]:
    """Return unique local sound and HTML src references from note fields."""

    references: set[MediaReference] = set()
    for field_name, field_value in fields.items():
        name = _required_text(field_name, "field name")
        value = str(field_value)
        if _UNSUPPORTED_EMBEDDED_MEDIA_RE.search(value):
            raise ValueError(
                f"field {name!r} uses unsupported embedded-media syntax"
            )
        for match in _SOUND_REFERENCE_RE.finditer(value):
            filename = match.group(1)
            if _is_local_media_reference(filename):
                references.add(MediaReference(name, "sound", filename))
        parser = _LocalMediaHTMLParser(field_name=name)
        parser.feed(value)
        parser.close()
        references.update(parser.references)
    return tuple(sorted(references))


def media_prefix_for_target(destination_target_id: str) -> str:
    """Return a bounded deterministic filename prefix for one target id."""

    target_id = _required_text(destination_target_id, "destination target id")
    slug = _MEDIA_SLUG_RE.sub("_", target_id).strip("._-")[:48] or "target"
    digest = hashlib.sha256(target_id.encode("utf-8")).hexdigest()[:12]
    return f"anki_clone_{slug}_{digest}"


def build_media_name_map(
    filenames: Iterable[str],
    *,
    destination_target_id: str,
) -> tuple[MediaNameMapping, ...]:
    """Build collision-resistant, target-prefixed destination media names."""

    prefix = media_prefix_for_target(destination_target_id)
    source_names: set[str] = set()
    for raw_filename in filenames:
        try:
            filename = require_normalized_media_filename(raw_filename)
        except ValueError as exc:
            raise ValueError(
                f"invalid local Anki media filename: {raw_filename!r}"
            ) from exc
        if not _is_local_media_reference(filename):
            raise ValueError(f"invalid local Anki media filename: {filename!r}")
        source_names.add(filename)
    try:
        require_no_casefold_media_collisions(sorted(source_names))
    except ValueError as exc:
        raise ValueError("source media filenames collide case-insensitively") from exc
    mappings: list[MediaNameMapping] = []
    destination_names: set[str] = set()
    for filename in sorted(source_names):
        safe_name = _MEDIA_SLUG_RE.sub("_", filename).strip("._-")
        if not safe_name:
            safe_name = "media.bin"
        source_digest = hashlib.sha256(filename.encode("utf-8")).hexdigest()[:12]
        fixed_prefix = f"{prefix}_{source_digest}_"
        safe_name_bytes = MAX_MEDIA_FILENAME_BYTES - len(fixed_prefix.encode("utf-8"))
        if safe_name_bytes <= 0:
            raise ValueError("deterministic media prefix exceeds Anki's filename limit")
        destination = f"{fixed_prefix}{safe_name[-safe_name_bytes:]}"
        try:
            require_normalized_media_filename(destination)
        except ValueError as exc:
            raise ValueError("generated destination media filename is invalid") from exc
        if destination in destination_names:
            raise ValueError("deterministic media filename collision")
        destination_names.add(destination)
        mappings.append(MediaNameMapping(filename, destination))
    try:
        require_no_casefold_media_collisions(destination_names)
    except ValueError as exc:
        raise ValueError("destination media filenames collide case-insensitively") from exc
    return tuple(mappings)


def rewrite_media_references(
    value: str,
    media_name_map: Mapping[str, str],
) -> str:
    """Rewrite mapped local media references while preserving remote URLs."""

    mapping = _validated_media_mapping(media_name_map)
    return _rewrite_media_references_with_validated_map(value, mapping)


def _rewrite_media_references_with_validated_map(
    value: str,
    mapping: Mapping[str, str],
) -> str:
    """Rewrite media references using a mapping validated by the caller."""

    def replace_sound(match: re.Match[str]) -> str:
        filename = match.group(1)
        destination = mapping.get(filename)
        if destination is None or not _is_local_media_reference(filename):
            return match.group(0)
        return f"[sound:{destination}]"

    def replace_src(match: re.Match[str]) -> str:
        group_name = next(
            name for name in ("double", "single", "bare") if match.group(name) is not None
        )
        raw_filename = match.group(group_name)
        filename = html.unescape(raw_filename)
        destination = mapping.get(filename)
        if destination is None or not _is_local_media_reference(filename):
            return match.group(0)
        if group_name == "double":
            rendered = f'"{html.escape(destination, quote=True)}"'
        elif group_name == "single":
            rendered = f"'{html.escape(destination, quote=True)}'"
        else:
            rendered = destination
        return f"{match.group('prefix')}{rendered}"

    return _HTML_SRC_RE.sub(replace_src, _SOUND_REFERENCE_RE.sub(replace_sound, str(value)))


def remove_legacy_operation_tags(tags: Iterable[str]) -> tuple[str, ...]:
    """Remove only exact obsolete lowercase SHA-256 operation tags."""

    normalized: set[str] = set()
    for tag in tags:
        if not isinstance(tag, str):
            raise ValueError("Anki tags must be strings")
        if not tag:
            raise ValueError("Anki tags must not be empty")
        if _LEGACY_OPERATION_TAG_RE.fullmatch(tag) is None:
            normalized.add(tag)
    return tuple(sorted(normalized))


def prepare_clone(
    snapshot: StudyTargetCloneSnapshot,
    *,
    destination_target_id: str,
    destination_deck_root: str,
) -> PreparedStudyTargetClone:
    """Transform a validated source snapshot into fresh destination payloads."""

    if stable_content_fingerprint(snapshot) != snapshot.content_fingerprint:
        raise ValueError("source clone snapshot fingerprint does not match its content")
    target_id = _required_text(destination_target_id, "destination target id")
    destination_root = _validated_deck_root(
        destination_deck_root, "destination deck root"
    )
    if destination_root == snapshot.source_deck_root:
        raise ValueError("destination deck root must differ from the source deck root")
    media_mappings = build_media_name_map(
        snapshot.media_filenames,
        destination_target_id=target_id,
    )
    media_map = {
        mapping.source_filename: mapping.destination_filename
        for mapping in media_mappings
    }
    validated_media_map = _validated_media_mapping(media_map)
    notes: list[PreparedCloneNote] = []
    for source_note in snapshot.notes:
        fields = {
            field_name: (
                field_value
                if field_name == source_note.note_key_field
                else _rewrite_media_references_with_validated_map(
                    field_value,
                    validated_media_map,
                )
            )
            for field_name, field_value in source_note.fields
        }
        if fields[source_note.note_key_field] != source_note.note_key:
            raise ValueError("clone transformation changed the semantic NoteKey")
        notes.append(
            PreparedCloneNote(
                source_note_id=source_note.source_note_id,
                source_deck_name=source_note.source_deck_name,
                destination_deck_name=map_clone_deck_name(
                    source_note.source_deck_name,
                    source_deck_root=snapshot.source_deck_root,
                    destination_deck_root=destination_root,
                ),
                model_name=source_note.model_name,
                note_key_field=source_note.note_key_field,
                note_key=source_note.note_key,
                fields=tuple(sorted(fields.items())),
                tags=remove_legacy_operation_tags(source_note.tags),
            )
        )
    normalized_notes = tuple(
        sorted(notes, key=lambda value: (value.note_key, value.source_note_id))
    )
    canonical = {
        "source_content_fingerprint": snapshot.content_fingerprint,
        "destination_target_id": target_id,
        "destination_deck_root": destination_root,
        "note_key_field": snapshot.note_key_field,
        "model_name": snapshot.model_name,
        "media_name_map": [
            [mapping.source_filename, mapping.destination_filename]
            for mapping in media_mappings
        ],
        "notes": [_prepared_note_fingerprint_data(note) for note in normalized_notes],
    }
    return PreparedStudyTargetClone(
        source_content_fingerprint=snapshot.content_fingerprint,
        destination_target_id=target_id,
        destination_deck_root=destination_root,
        note_key_field=snapshot.note_key_field,
        model_name=snapshot.model_name,
        notes=normalized_notes,
        media_name_map=media_mappings,
        content_fingerprint=_fingerprint(canonical),
    )


def stable_content_fingerprint(
    value: StudyTargetCloneSnapshot | PreparedStudyTargetClone,
) -> str:
    """Recompute the canonical fingerprint of a source snapshot or clone plan."""

    if isinstance(value, StudyTargetCloneSnapshot):
        return _fingerprint(
            {
                "source_deck_root": value.source_deck_root,
                "note_key_field": value.note_key_field,
                "model_name": value.model_name,
                "media_filenames": list(value.media_filenames),
                "notes": [_source_note_fingerprint_data(note) for note in value.notes],
            }
        )
    if isinstance(value, PreparedStudyTargetClone):
        return _fingerprint(
            {
                "source_content_fingerprint": value.source_content_fingerprint,
                "destination_target_id": value.destination_target_id,
                "destination_deck_root": value.destination_deck_root,
                "note_key_field": value.note_key_field,
                "model_name": value.model_name,
                "media_name_map": [
                    [mapping.source_filename, mapping.destination_filename]
                    for mapping in value.media_name_map
                ],
                "notes": [_prepared_note_fingerprint_data(note) for note in value.notes],
            }
        )
    raise TypeError(f"unsupported clone fingerprint value: {type(value).__name__}")


@dataclass(frozen=True, slots=True)
class _NormalizedCardRow:
    card_id: int
    note_id: int | None
    model_name: str | None
    deck_name: str


class _LocalMediaHTMLParser(HTMLParser):
    def __init__(self, *, field_name: str) -> None:
        super().__init__(convert_charrefs=True)
        self.field_name = field_name
        self.references: set[MediaReference] = set()

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        self._record_attrs(attrs)

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        self._record_attrs(attrs)

    def _record_attrs(self, attrs: list[tuple[str, str | None]]) -> None:
        for name, raw_value in attrs:
            if name.casefold() != "src" or raw_value is None:
                continue
            filename = html.unescape(raw_value)
            if _is_local_media_reference(filename):
                self.references.add(
                    MediaReference(self.field_name, "html_src", filename)
                )


def _normalize_card_rows(
    rows: Iterable[Mapping[str, object]],
    *,
    source_deck_root: str,
) -> dict[int, _NormalizedCardRow]:
    cards: dict[int, _NormalizedCardRow] = {}
    for raw_row in rows:
        row = _required_mapping(raw_row, "cardsInfo row")
        card_id = _positive_int(row.get("cardId"), "cardsInfo cardId")
        if card_id in cards:
            raise ValueError(f"duplicate cardsInfo cardId: {card_id}")
        deck_name = _validated_deck_root(row.get("deckName"), "cardsInfo deckName")
        map_clone_deck_name(
            deck_name,
            source_deck_root=source_deck_root,
            destination_deck_root="CloneValidationRoot",
        )
        note_values = [row[name] for name in ("note", "noteId") if name in row]
        if not note_values:
            raise ValueError(f"cardsInfo card {card_id} is missing its note id")
        normalized_ids = {
            _positive_int(value, "cardsInfo note id") for value in note_values
        }
        if len(normalized_ids) != 1:
            raise ValueError(f"cardsInfo card {card_id} has conflicting note ids")
        note_id = next(iter(normalized_ids))
        model_name = _required_text(row.get("modelName"), "cardsInfo modelName")
        cards[card_id] = _NormalizedCardRow(
            card_id=card_id,
            note_id=note_id,
            model_name=model_name,
            deck_name=deck_name,
        )
    return cards


def _normalize_note_fields(value: object) -> dict[str, str]:
    fields = _required_mapping(value, "notesInfo fields")
    normalized: dict[str, str] = {}
    for raw_name, raw_field in fields.items():
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValueError("notesInfo field names must be non-empty strings")
        field = _required_mapping(raw_field, f"notesInfo field {raw_name!r}")
        if "value" not in field or not isinstance(field["value"], str):
            raise ValueError(
                f"notesInfo field {raw_name!r} must contain a string value"
            )
        normalized[raw_name] = field["value"]
    if not normalized:
        raise ValueError("notesInfo fields must not be empty")
    return normalized


def _normalize_tags(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError("notesInfo tags must be a list")
    normalized: set[str] = set()
    for tag in value:
        if not isinstance(tag, str):
            raise ValueError("Anki tags must be strings")
        if not tag:
            raise ValueError("Anki tags must not be empty")
        normalized.add(tag)
    return tuple(sorted(normalized))


def _normalize_id_list(value: object, *, label: str) -> tuple[int, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{label} must be a list")
    identifiers = tuple(_positive_int(item, label) for item in value)
    if len(set(identifiers)) != len(identifiers):
        raise ValueError(f"{label} contains duplicate ids")
    return identifiers


def _validated_media_mapping(value: Mapping[str, str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    destinations: set[str] = set()
    for source, destination in value.items():
        try:
            require_normalized_media_filename(source)
        except ValueError as exc:
            raise ValueError(f"invalid source media filename: {source!r}") from exc
        try:
            require_normalized_media_filename(destination)
        except ValueError as exc:
            raise ValueError(
                f"invalid destination media filename: {destination!r}"
            ) from exc
        if destination in destinations:
            raise ValueError(f"duplicate destination media filename: {destination!r}")
        mapping[source] = destination
        destinations.add(destination)
    try:
        require_no_casefold_media_collisions(mapping)
        require_no_casefold_media_collisions(destinations)
    except ValueError as exc:
        raise ValueError("media mapping contains a case-insensitive collision") from exc
    return mapping


def _is_local_media_reference(value: object) -> bool:
    try:
        require_normalized_media_filename(value)
    except ValueError:
        return False
    return True


def _validated_deck_root(value: object, label: str) -> str:
    deck_name = _required_text(value, label)
    parts = deck_name.split("::")
    if any(not part.strip() for part in parts):
        raise ValueError(f"{label} contains an empty deck component")
    return deck_name


def _required_mapping(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a mapping")
    return value


def _required_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()


def _positive_int(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _source_note_fingerprint_data(note: SourceNoteSnapshot) -> dict[str, object]:
    return {
        "source_note_id": note.source_note_id,
        "model_name": note.model_name,
        "source_deck_name": note.source_deck_name,
        "note_key_field": note.note_key_field,
        "note_key": note.note_key,
        "fields": [list(field) for field in note.fields],
        "tags": list(note.tags),
        "cards": [
            [card.source_card_id, card.deck_name]
            for card in sorted(note.cards, key=lambda value: value.source_card_id)
        ],
        "media_references": [
            [reference.field_name, reference.kind, reference.filename]
            for reference in sorted(note.media_references)
        ],
    }


def _prepared_note_fingerprint_data(note: PreparedCloneNote) -> dict[str, object]:
    return {
        "source_note_id": note.source_note_id,
        "source_deck_name": note.source_deck_name,
        "destination_deck_name": note.destination_deck_name,
        "model_name": note.model_name,
        "note_key_field": note.note_key_field,
        "note_key": note.note_key,
        "fields": [list(field) for field in note.fields],
        "tags": list(note.tags),
    }


def _fingerprint(value: object) -> str:
    canonical = json.dumps(
        value,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()
