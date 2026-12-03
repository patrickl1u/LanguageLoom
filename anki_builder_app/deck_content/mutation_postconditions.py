"""Content-free proofs for Anki mutations that must survive synchronization."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol

from anki_builder_app.study_profiles.models import StudyProfile


POSTCONDITION_SCHEMA_VERSION = 1
NOTE_CARDS_PRESENT_KIND = "note_cards_present"
MAX_POSTCONDITION_TARGETS = 200
MAX_MANAGED_FIELDS_PER_TARGET = 100


class MutationPostconditionFormatError(ValueError):
    """A persisted postcondition cannot be interpreted safely."""

    code = "mutation_postcondition_invalid"
    retryable = False


class MutationPostconditionMismatchError(RuntimeError):
    """Authoritative collection state does not satisfy a mutation receipt."""

    code = "remote_state_conflict"
    retryable = False


class MutationPostconditionReader(Protocol):
    """Read boundary used by foreground repositories and recovery clients."""

    def notes_info(self, note_ids: list[int]) -> list[dict]: ...

    def cards_info(self, card_ids: list[int]) -> list[dict]: ...

    def are_cards_suspended(self, card_ids: list[int]) -> dict[int, bool]: ...


@dataclass(frozen=True, slots=True)
class MutationFieldDigest:
    """Content-free proof of one exact managed Anki field value."""

    field_name: str
    value_sha256: str

    def __post_init__(self) -> None:
        if not self.field_name.strip() or self.field_name != self.field_name.strip():
            raise MutationPostconditionFormatError(
                "postcondition managed field name is invalid"
            )
        digest = self.value_sha256.strip().lower()
        if len(digest) != 64 or any(
            character not in "0123456789abcdef" for character in digest
        ):
            raise MutationPostconditionFormatError(
                "postcondition managed field digest is invalid"
            )
        object.__setattr__(self, "value_sha256", digest)


@dataclass(frozen=True, slots=True)
class MutationNoteTarget:
    """Hashed identity, managed fields, and cards for one exact Anki note."""

    note_id: int
    note_key_sha256: str
    cards_required: bool
    managed_fields: tuple[MutationFieldDigest, ...]
    expected_deck_name: str | None
    expected_suspended: bool | None

    def __post_init__(self) -> None:
        if type(self.note_id) is not int or self.note_id <= 0:
            raise MutationPostconditionFormatError("postcondition note id is invalid")
        digest = self.note_key_sha256.strip().lower()
        if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
            raise MutationPostconditionFormatError(
                "postcondition NoteKey digest is invalid"
            )
        if type(self.cards_required) is not bool:
            raise MutationPostconditionFormatError(
                "postcondition card requirement is invalid"
            )
        if self.expected_deck_name is not None and (
            not isinstance(self.expected_deck_name, str)
            or not self.expected_deck_name.strip()
            or self.expected_deck_name != self.expected_deck_name.strip()
        ):
            raise MutationPostconditionFormatError(
                "postcondition expected deck is invalid"
            )
        if self.expected_suspended is not None and (
            type(self.expected_suspended) is not bool
            or not self.cards_required
        ):
            raise MutationPostconditionFormatError(
                "postcondition expected suspension is invalid"
            )
        if not self.managed_fields or (
            len(self.managed_fields) > MAX_MANAGED_FIELDS_PER_TARGET
        ):
            raise MutationPostconditionFormatError(
                "postcondition managed field count is invalid"
            )
        if any(
            not isinstance(field, MutationFieldDigest)
            for field in self.managed_fields
        ):
            raise MutationPostconditionFormatError(
                "postcondition managed field is invalid"
            )
        field_names = tuple(field.field_name for field in self.managed_fields)
        if field_names != tuple(sorted(field_names)):
            raise MutationPostconditionFormatError(
                "postcondition managed fields are not canonical"
            )
        if len(field_names) != len(set(field_names)):
            raise MutationPostconditionFormatError(
                "postcondition managed fields contain duplicates"
            )
        object.__setattr__(self, "note_key_sha256", digest)


@dataclass(frozen=True, slots=True)
class MutationPostcondition:
    """Versioned post-sync truth for one profile-scoped mutation."""

    schema_version: int
    kind: str
    profile_id: str
    card_template_id: str
    model_name: str
    note_key_field: str
    targets: tuple[MutationNoteTarget, ...]

    def __post_init__(self) -> None:
        if self.schema_version != POSTCONDITION_SCHEMA_VERSION:
            raise MutationPostconditionFormatError(
                "unsupported mutation postcondition schema version"
            )
        if self.kind != NOTE_CARDS_PRESENT_KIND:
            raise MutationPostconditionFormatError(
                "unsupported mutation postcondition kind"
            )
        for value, label in (
            (self.profile_id, "profile id"),
            (self.card_template_id, "card template id"),
            (self.model_name, "model name"),
            (self.note_key_field, "NoteKey field"),
        ):
            if not value.strip():
                raise MutationPostconditionFormatError(
                    f"postcondition {label} is required"
                )
        if not self.targets or len(self.targets) > MAX_POSTCONDITION_TARGETS:
            raise MutationPostconditionFormatError(
                "postcondition target count is invalid"
            )
        note_ids = tuple(target.note_id for target in self.targets)
        if len(note_ids) != len(set(note_ids)):
            raise MutationPostconditionFormatError(
                "postcondition note ids contain duplicates"
            )


def note_key_sha256(note_key: str) -> str:
    """Return a stable digest without persisting card content."""

    cleaned = note_key.strip()
    if not cleaned:
        raise MutationPostconditionFormatError(
            "postcondition NoteKey cannot be blank"
        )
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()


def managed_field_value_sha256(value: str) -> str:
    """Return the exact UTF-8 field-value digest persisted in a receipt."""

    if not isinstance(value, str):
        raise MutationPostconditionFormatError(
            "postcondition managed field value is invalid"
        )
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def build_note_cards_postcondition(
    profile: StudyProfile,
    *,
    note_key_field: str,
    targets: Iterable[tuple[int, str, bool, Mapping[str, str]]],
    expected_deck_names: Mapping[int, str | None] | None = None,
    expected_suspension_by_note_id: Mapping[int, bool] | None = None,
) -> MutationPostcondition:
    """Build one canonical content-free proof from exact written note state."""

    target_rows = tuple(targets)
    target_note_ids = {target[0] for target in target_rows}
    deck_names = expected_deck_names or {}
    suspension_states = expected_suspension_by_note_id or {}
    for overrides, label in (
        (deck_names, "expected deck"),
        (suspension_states, "expected suspension"),
    ):
        if any(type(note_id) is not int for note_id in overrides):
            raise MutationPostconditionFormatError(
                f"postcondition {label} note id is invalid"
            )
        if not set(overrides).issubset(target_note_ids):
            raise MutationPostconditionFormatError(
                f"postcondition {label} references an unknown note"
            )

    normalized = tuple(
        sorted(
            (
                MutationNoteTarget(
                    note_id=note_id,
                    note_key_sha256=note_key_sha256(note_key),
                    cards_required=cards_required,
                    managed_fields=tuple(
                        MutationFieldDigest(
                            field_name=field_name,
                            value_sha256=managed_field_value_sha256(value),
                        )
                        for field_name, value in sorted(managed_fields.items())
                    ),
                    expected_deck_name=(
                        deck_names[note_id]
                        if note_id in deck_names
                        else profile.deck_name
                    ),
                    expected_suspended=suspension_states.get(note_id),
                )
                for note_id, note_key, cards_required, managed_fields in target_rows
            ),
            key=lambda target: target.note_id,
        )
    )
    return MutationPostcondition(
        schema_version=POSTCONDITION_SCHEMA_VERSION,
        kind=NOTE_CARDS_PRESENT_KIND,
        profile_id=profile.profile_id,
        card_template_id=profile.card_template_id,
        model_name=profile.model_name,
        note_key_field=note_key_field,
        targets=normalized,
    )


def mutation_postcondition_json(condition: MutationPostcondition) -> str:
    """Serialize a postcondition in a deterministic content-free envelope."""

    return json.dumps(
        {
            "schema_version": condition.schema_version,
            "kind": condition.kind,
            "profile_id": condition.profile_id,
            "card_template_id": condition.card_template_id,
            "model_name": condition.model_name,
            "note_key_field": condition.note_key_field,
            "targets": [
                {
                    "note_id": target.note_id,
                    "note_key_sha256": target.note_key_sha256,
                    "cards_required": target.cards_required,
                    "expected_deck_name": target.expected_deck_name,
                    "expected_suspended": target.expected_suspended,
                    "managed_fields": [
                        {
                            "field_name": field.field_name,
                            "value_sha256": field.value_sha256,
                        }
                        for field in target.managed_fields
                    ],
                }
                for target in condition.targets
            ],
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )


def parse_mutation_postcondition(value: str) -> MutationPostcondition:
    """Parse one strict persisted postcondition envelope."""

    try:
        payload = json.loads(value)
    except (TypeError, json.JSONDecodeError) as exc:
        raise MutationPostconditionFormatError(
            "mutation postcondition JSON is invalid"
        ) from exc
    if not isinstance(payload, dict) or set(payload) != {
        "schema_version",
        "kind",
        "profile_id",
        "card_template_id",
        "model_name",
        "note_key_field",
        "targets",
    }:
        raise MutationPostconditionFormatError(
            "mutation postcondition envelope is invalid"
        )
    raw_targets = payload["targets"]
    if not isinstance(raw_targets, list):
        raise MutationPostconditionFormatError(
            "mutation postcondition targets are invalid"
        )
    targets: list[MutationNoteTarget] = []
    for raw_target in raw_targets:
        if not isinstance(raw_target, dict) or set(raw_target) != {
            "note_id",
            "note_key_sha256",
            "cards_required",
            "expected_deck_name",
            "expected_suspended",
            "managed_fields",
        }:
            raise MutationPostconditionFormatError(
                "mutation postcondition target is invalid"
            )
        raw_managed_fields = raw_target["managed_fields"]
        if not isinstance(raw_managed_fields, list):
            raise MutationPostconditionFormatError(
                "mutation postcondition managed fields are invalid"
            )
        managed_fields: list[MutationFieldDigest] = []
        for raw_field in raw_managed_fields:
            if not isinstance(raw_field, dict) or set(raw_field) != {
                "field_name",
                "value_sha256",
            }:
                raise MutationPostconditionFormatError(
                    "mutation postcondition managed field is invalid"
                )
            managed_fields.append(
                MutationFieldDigest(
                    field_name=(
                        raw_field["field_name"]
                        if isinstance(raw_field["field_name"], str)
                        else ""
                    ),
                    value_sha256=(
                        raw_field["value_sha256"]
                        if isinstance(raw_field["value_sha256"], str)
                        else ""
                    ),
                )
            )
        raw_expected_deck_name = raw_target["expected_deck_name"]
        if raw_expected_deck_name is not None and not isinstance(
            raw_expected_deck_name,
            str,
        ):
            raise MutationPostconditionFormatError(
                "postcondition expected deck is invalid"
            )
        targets.append(
            MutationNoteTarget(
                note_id=raw_target["note_id"],
                note_key_sha256=(
                    raw_target["note_key_sha256"]
                    if isinstance(raw_target["note_key_sha256"], str)
                    else ""
                ),
                cards_required=raw_target["cards_required"],
                managed_fields=tuple(managed_fields),
                expected_deck_name=raw_expected_deck_name,
                expected_suspended=raw_target["expected_suspended"],
            )
        )
    if type(payload["schema_version"]) is not int:
        raise MutationPostconditionFormatError(
            "mutation postcondition schema version is invalid"
        )
    return MutationPostcondition(
        schema_version=payload["schema_version"],
        kind=payload["kind"] if isinstance(payload["kind"], str) else "",
        profile_id=(
            payload["profile_id"] if isinstance(payload["profile_id"], str) else ""
        ),
        card_template_id=(
            payload["card_template_id"]
            if isinstance(payload["card_template_id"], str)
            else ""
        ),
        model_name=(
            payload["model_name"] if isinstance(payload["model_name"], str) else ""
        ),
        note_key_field=(
            payload["note_key_field"]
            if isinstance(payload["note_key_field"], str)
            else ""
        ),
        targets=tuple(targets),
    )


def verify_mutation_postcondition(
    reader: MutationPostconditionReader,
    profile: StudyProfile,
    condition: MutationPostcondition,
) -> None:
    """Require every pinned note identity and required card after sync."""

    if (
        condition.profile_id != profile.profile_id
        or condition.card_template_id != profile.card_template_id
        or condition.model_name != profile.model_name
    ):
        raise MutationPostconditionMismatchError(
            "the mutation postcondition no longer matches its study profile"
        )
    expected_by_id = {target.note_id: target for target in condition.targets}
    note_rows = reader.notes_info(sorted(expected_by_id))
    if not isinstance(note_rows, list) or any(
        not isinstance(row, dict) for row in note_rows
    ):
        raise MutationPostconditionMismatchError(
            "the synchronized mutation notes could not be verified"
        )
    returned_ids = [row.get("noteId") for row in note_rows]
    if (
        any(type(note_id) is not int or note_id <= 0 for note_id in returned_ids)
        or len(returned_ids) != len(set(returned_ids))
        or set(returned_ids) != set(expected_by_id)
    ):
        raise MutationPostconditionMismatchError(
            "a synchronized mutation note is missing or was replaced"
        )

    required_card_ids: list[int] = []
    expected_deck_by_card_id: dict[int, str | None] = {}
    expected_suspension_by_card_id: dict[int, bool] = {}
    for row in note_rows:
        note_id = row["noteId"]
        target = expected_by_id[note_id]
        fields = row.get("fields")
        if not isinstance(fields, dict):
            raise MutationPostconditionMismatchError(
                "a synchronized mutation note returned invalid fields"
            )
        raw_note_key = fields.get(condition.note_key_field)
        raw_note_key_value = (
            raw_note_key.get("value") if isinstance(raw_note_key, dict) else None
        )
        note_key = (
            raw_note_key_value.strip()
            if isinstance(raw_note_key_value, str)
            else ""
        )
        if (
            row.get("modelName") != condition.model_name
            or not note_key
            or not hmac.compare_digest(
                note_key_sha256(note_key),
                target.note_key_sha256,
            )
        ):
            raise MutationPostconditionMismatchError(
                "a synchronized mutation note changed identity"
            )
        for managed_field in target.managed_fields:
            raw_field = fields.get(managed_field.field_name)
            field_value = (
                raw_field.get("value") if isinstance(raw_field, dict) else None
            )
            if not isinstance(field_value, str) or not hmac.compare_digest(
                managed_field_value_sha256(field_value),
                managed_field.value_sha256,
            ):
                raise MutationPostconditionMismatchError(
                    "a synchronized mutation note changed managed content"
                )
        raw_cards = row.get("cards")
        if not isinstance(raw_cards, list) or any(
            type(card_id) is not int or card_id <= 0 for card_id in raw_cards
        ) or len(raw_cards) != len(set(raw_cards)):
            raise MutationPostconditionMismatchError(
                "a synchronized mutation note returned invalid cards"
            )
        if target.cards_required and not raw_cards:
            raise MutationPostconditionMismatchError(
                "a synchronized mutation note has no generated cards"
            )
        if any(card_id in expected_deck_by_card_id for card_id in raw_cards):
            raise MutationPostconditionMismatchError(
                "a synchronized mutation card belongs to multiple notes"
            )
        expected_deck_by_card_id.update(
            (card_id, target.expected_deck_name) for card_id in raw_cards
        )
        if target.expected_suspended is not None:
            expected_suspension_by_card_id.update(
                (card_id, target.expected_suspended) for card_id in raw_cards
            )
        required_card_ids.extend(raw_cards)

    if not required_card_ids:
        return
    card_rows = reader.cards_info(sorted(required_card_ids))
    if not isinstance(card_rows, list) or any(
        not isinstance(row, dict) for row in card_rows
    ):
        raise MutationPostconditionMismatchError(
            "the synchronized mutation cards could not be verified"
        )
    returned_card_ids = [row.get("cardId") for row in card_rows]
    if (
        any(type(card_id) is not int or card_id <= 0 for card_id in returned_card_ids)
        or len(returned_card_ids) != len(set(returned_card_ids))
        or set(returned_card_ids) != set(required_card_ids)
        or any(
            expected_deck_by_card_id[row["cardId"]] is not None
            and row.get("deckName") != expected_deck_by_card_id[row["cardId"]]
            for row in card_rows
            if type(row.get("cardId")) is int
            and row["cardId"] in expected_deck_by_card_id
        )
    ):
        raise MutationPostconditionMismatchError(
            "a synchronized mutation card is missing or outside the target deck"
        )

    if not expected_suspension_by_card_id:
        return
    requested_suspension_ids = sorted(expected_suspension_by_card_id)
    suspension_states = reader.are_cards_suspended(requested_suspension_ids)
    if (
        not isinstance(suspension_states, dict)
        or set(suspension_states) != set(requested_suspension_ids)
        or any(
            type(card_id) is not int
            or type(is_suspended) is not bool
            or is_suspended is not expected_suspension_by_card_id.get(card_id)
            for card_id, is_suspended in suspension_states.items()
        )
    ):
        raise MutationPostconditionMismatchError(
            "a synchronized mutation card changed suspension state"
        )
