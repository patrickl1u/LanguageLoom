"""Deterministic revisions for optimistic Anki note updates."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping


def note_revision_from_info(row: Mapping[str, object]) -> str:
    """Return a stable content revision for one ``notesInfo`` row."""

    note_id = row.get("noteId")
    if not isinstance(note_id, int) or isinstance(note_id, bool) or note_id <= 0:
        raise ValueError("notesInfo row has no valid noteId")
    raw_fields = row.get("fields")
    fields = {
        str(name): _field_value(value)
        for name, value in (
            raw_fields.items() if isinstance(raw_fields, Mapping) else ()
        )
    }
    payload = {
        "note_id": note_id,
        "model_name": str(row.get("modelName") or ""),
        "fields": fields,
        "tags": sorted(str(tag) for tag in _sequence(row.get("tags"))),
        "cards": sorted(
            value
            for item in _sequence(row.get("cards"))
            if (value := _positive_int(item)) is not None
        ),
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _field_value(value: object) -> str:
    if isinstance(value, Mapping):
        return str(value.get("value") or "")
    return str(value)


def _sequence(value: object) -> tuple[object, ...]:
    if isinstance(value, (list, tuple)):
        return tuple(value)
    return ()


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if not isinstance(value, str):
        return None
    try:
        parsed = int(value)
    except ValueError:
        return None
    return parsed if parsed > 0 else None
