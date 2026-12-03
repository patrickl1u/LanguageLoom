"""Profile-scoped Anki repository used by dependency-injected workflows."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Mapping, cast

from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.anki_runtime.models import AnkiOperationContext
from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.deck_content.models import MediaAsset
from anki_builder_app.external.calls import ExternalCallError
from anki_builder_app.study_profiles.models import StudyProfile

from .client import (
    escape_anki_query_value,
    invoke_info_rows_in_batches,
)
from .factory import AnkiClientProtocol
from .models import ExistingNote, MediaStoreReceipt
from .revision import note_revision_from_info

_LEGACY_OPERATION_TAG_PREFIX = "anki_builder_op_"
_LEGACY_OPERATION_TAG_PATTERN = re.compile(r"anki_builder_op_[0-9a-f]{64}\Z")
_LEGACY_TAG_CLEANUP_BATCH_SIZE = 100
MAX_TARGETED_NOTE_KEY_TERMS = 128
MAX_TARGETED_EXISTING_NOTES = 128

if TYPE_CHECKING:
    from anki_builder_app.anki_runtime.ports import AnkiGatewaySyncClient


def _positive_unique_card_ids(value: object) -> list[int] | None:
    if not isinstance(value, list) or not value:
        return None
    if any(type(card_id) is not int or card_id <= 0 for card_id in value):
        return None
    if len(set(value)) != len(value):
        return None
    return list(value)


@dataclass(frozen=True, slots=True)
class _NoteIdentity:
    deck_name: str
    model_name: str
    note_key: str


@dataclass(frozen=True, slots=True)
class LegacyOperationTagCleanupResult:
    """Summary of obsolete internal tags removed from one study profile."""

    notes_changed: int
    tags_removed: int


@dataclass(frozen=True)
class AnkiNoteRepository:
    """Workflow-facing Anki operations for one resolved study profile."""

    profile: StudyProfile
    client: AnkiClientProtocol
    required_fields: tuple[str, ...]
    note_key_field: str
    audit_logger: AuditEventSink
    audit_context: AuditContext
    operation_id: str
    sync_after_write: bool = True
    operation_context: AnkiOperationContext | None = None

    def __post_init__(self) -> None:
        if not self.operation_id.strip():
            raise ValueError("operation_id must not be empty")

    def ensure_ready(self) -> None:
        """Verify that the profile's Anki endpoint, decks, model, and fields exist."""

        client = self.client
        client.ensure_ready(
            deck_name=self.profile.deck_name,
            model_name=self.profile.model_name,
            required_fields=self.required_fields,
        )
        if self.profile.resolved_lookup_deck_name != self.profile.deck_name:
            client.ensure_ready(
                deck_name=self.profile.resolved_lookup_deck_name,
                model_name=self.profile.model_name,
                required_fields=self.required_fields,
            )

    def version(self) -> object:
        """Return the AnkiConnect version for this profile's endpoint."""

        return self.client.invoke("version")

    def deck_names(self) -> list[str]:
        """Return deck names visible to this profile's AnkiConnect endpoint."""

        return [str(name) for name in (self.client.invoke("deckNames") or [])]

    def model_names(self) -> list[str]:
        """Return note model names visible to this profile's AnkiConnect endpoint."""

        return [str(name) for name in (self.client.invoke("modelNames") or [])]

    def deck_stats(self, deck_names: Iterable[str]) -> list[dict]:
        """Return deck statistics for the requested deck names."""

        cleaned = [name for name in (str(value).strip() for value in deck_names) if name]
        if not cleaned:
            return []
        raw = self.client.invoke("getDeckStats", {"decks": cleaned}) or {}
        if not isinstance(raw, dict):
            return []
        return [value for value in raw.values() if isinstance(value, dict)]

    def find_note_ids_in_deck(self, deck_name: str) -> list[int]:
        """Return note ids in one deck for this profile's model."""

        cleaned_deck = deck_name.strip()
        if not cleaned_deck:
            return []
        query = (
            f'deck:"{escape_anki_query_value(cleaned_deck)}" '
            f'note:"{escape_anki_query_value(self.profile.model_name)}"'
        )
        note_ids = self.client.invoke("findNotes", {"query": query}) or []
        return [
            int(note_id)
            for note_id in note_ids
            if isinstance(note_id, int) and not isinstance(note_id, bool)
        ]

    def find_note_ids_by_tag(self, tag: str) -> list[int]:
        """Return write- or lookup-deck notes carrying one exact recovery tag."""

        cleaned = tag.strip()
        if not cleaned:
            raise ValueError("recovery tag is required")
        raw: list[object] = []
        for deck_name in dict.fromkeys(
            (self.profile.deck_name, self.profile.resolved_lookup_deck_name)
        ):
            query = (
                f'deck:"{escape_anki_query_value(deck_name)}" '
                f'note:"{escape_anki_query_value(self.profile.model_name)}" '
                f'tag:"{escape_anki_query_value(cleaned)}"'
            )
            result = self.client.invoke("findNotes", {"query": query}) or []
            if isinstance(result, list):
                raw.extend(result)
        return list(
            dict.fromkeys(
                note_id
                for note_id in raw
                if isinstance(note_id, int)
                and not isinstance(note_id, bool)
                and note_id > 0
            )
        )

    def note_id_in_deck(self, note_id: int, deck_name: str) -> bool:
        """Return whether one note belongs to the selected deck and profile model."""

        cleaned_deck = deck_name.strip()
        if note_id <= 0 or not cleaned_deck:
            return False
        query = (
            f'deck:"{escape_anki_query_value(cleaned_deck)}" '
            f'note:"{escape_anki_query_value(self.profile.model_name)}" '
            f"nid:{note_id}"
        )
        note_ids = self.client.invoke("findNotes", {"query": query}) or []
        return any(
            candidate == note_id
            for candidate in note_ids
            if isinstance(candidate, int) and not isinstance(candidate, bool)
        )

    def build_note_index(self) -> dict[str, ExistingNote]:
        """Enumerate the profile for explicit administrative integrity work.

        Interactive card workflows must use :meth:`find_existing_notes`.
        """

        client = self.client
        return client.build_note_index(
            deck_name=self.profile.resolved_lookup_deck_name,
            model_name=self.profile.model_name,
            note_key_field=self.note_key_field,
        )

    def find_existing_notes(
        self,
        *,
        note_keys: Iterable[str] = (),
        note_key_prefixes: Iterable[str] = (),
        deck_name: str | None = None,
    ) -> dict[str, ExistingNote]:
        """Return a bounded index for exact keys and split-family prefixes.

        Interactive workflows must use this targeted boundary instead of
        materializing every note in a user's lookup deck. Returned rows are
        checked against the requested values because Anki field searches may
        tokenize or otherwise broaden a query.
        """

        exact = tuple(
            dict.fromkeys(
                value
                for raw in note_keys
                if (value := str(raw or "").strip())
            )
        )
        prefixes = tuple(
            dict.fromkeys(
                value
                for raw in note_key_prefixes
                if (value := str(raw or "").strip())
            )
        )
        term_count = len(exact) + len(prefixes)
        if term_count == 0:
            return {}
        if term_count > MAX_TARGETED_NOTE_KEY_TERMS:
            raise ValueError(
                "targeted Anki note lookup exceeds the supported identity bound"
            )

        field_terms = [
            _note_key_regex_query(
                self.note_key_field,
                note_key,
                prefix=False,
            )
            for note_key in exact
        ]
        field_terms.extend(
            _note_key_regex_query(
                self.note_key_field,
                prefix,
                prefix=True,
            )
            for prefix in prefixes
        )
        lookup_deck_name = (
            self.profile.resolved_lookup_deck_name
            if deck_name is None
            else str(deck_name).strip()
        )
        if not lookup_deck_name:
            raise ValueError("targeted Anki note lookup requires a deck")
        query = (
            f'deck:"{escape_anki_query_value(lookup_deck_name)}" '
            f'note:"{escape_anki_query_value(self.profile.model_name)}" '
            f"({' or '.join(field_terms)})"
        )
        raw_note_ids = self.client.invoke("findNotes", {"query": query})
        if not isinstance(raw_note_ids, list) or any(
            type(note_id) is not int or note_id <= 0
            for note_id in raw_note_ids
        ):
            raise AnkiConflictError(
                "targeted Anki note lookup returned invalid note identities"
            )
        note_ids = list(dict.fromkeys(raw_note_ids))
        if len(note_ids) != len(raw_note_ids):
            raise AnkiConflictError(
                "targeted Anki note lookup returned duplicate note identities"
            )
        if len(note_ids) > MAX_TARGETED_EXISTING_NOTES:
            raise AnkiConflictError(
                "too many existing Anki notes match the requested card families; "
                "resolve duplicate or malformed NoteKey values before retrying"
            )

        exact_set = set(exact)
        index: dict[str, ExistingNote] = {}
        for row in self.notes_info(note_ids):
            fields = row.get("fields")
            note_id = row.get("noteId")
            raw_cards = row.get("cards")
            if (
                not isinstance(fields, dict)
                or type(note_id) is not int
                or note_id <= 0
                or not isinstance(raw_cards, list)
                or any(type(card_id) is not int or card_id <= 0 for card_id in raw_cards)
                or len(set(raw_cards)) != len(raw_cards)
            ):
                raise AnkiConflictError(
                    "targeted Anki note lookup returned malformed note data"
                )
            raw_note_key = fields.get(self.note_key_field, {})
            if not isinstance(raw_note_key, dict):
                raise AnkiConflictError(
                    "targeted Anki note lookup returned a malformed NoteKey field"
                )
            note_key = str(raw_note_key.get("value") or "").strip()
            if not note_key or not (
                note_key in exact_set
                or any(note_key.startswith(prefix) for prefix in prefixes)
            ):
                continue
            previous = index.get(note_key)
            if previous is not None and previous.note_id != note_id:
                raise AnkiConflictError(
                    "multiple existing Anki notes match equivalent note keys for "
                    f"{note_key!r}; resolve the duplicate notes before retrying"
                )
            index[note_key] = ExistingNote(
                note_id=note_id,
                card_ids=list(raw_cards),
            )
        return index

    def find_note_ids_by_model_field(
        self,
        field_name: str,
        value: str,
        *,
        cross_deck: bool = False,
    ) -> list[int]:
        """Return note ids matching one field in this profile's lookup deck and model."""

        deck_part = (
            ""
            if cross_deck
            else f'deck:"{escape_anki_query_value(self.profile.resolved_lookup_deck_name)}" '
        )
        query = deck_part + (
            f'note:"{escape_anki_query_value(self.profile.model_name)}" '
            f'{field_name}:"{escape_anki_query_value(value)}"'
        )
        return self.client.invoke("findNotes", {"query": query}) or []

    def notes_info(self, note_ids: list[int]) -> list[dict]:
        """Return raw Anki note info rows for note ids."""

        return invoke_info_rows_in_batches(
            self.client.invoke,
            action="notesInfo",
            parameter="notes",
            item_ids=note_ids,
        )

    def note_revision(self, note_id: int) -> str:
        """Return the current revision for one note or raise a conflict."""

        rows = self.notes_info([note_id])
        row = next(
            (
                candidate
                for candidate in rows
                if candidate.get("noteId") == note_id
            ),
            None,
        )
        if row is None:
            raise AnkiConflictError(f"note {note_id} no longer exists")
        return note_revision_from_info(row)

    def ensure_note_revision(self, note_id: int, expected_revision: str) -> None:
        """Reject a delayed mutation when its note snapshot is stale."""

        if not expected_revision:
            raise ValueError("expected_revision must not be empty")
        actual_revision = self.note_revision(note_id)
        if actual_revision != expected_revision:
            raise AnkiConflictError(
                f"note {note_id} changed after this edit was opened; "
                "reload the note and try again"
            )

    def update_note_fields_if_revision(
        self,
        note_id: int,
        fields: dict[str, str],
        *,
        expected_revision: str,
    ) -> str:
        """Update fields after an optimistic revision check."""

        self.ensure_note_revision(note_id, expected_revision)
        return self.update_note_fields_after_revision_check(
            note_id,
            fields,
            expected_revision=expected_revision,
        )

    def update_note_fields_after_revision_check(
        self,
        note_id: int,
        fields: dict[str, str],
        *,
        expected_revision: str,
    ) -> str:
        """Write fields after the caller proved revision safety before arming."""

        self.update_note_fields(note_id, fields)
        revision = self.note_revision(note_id)
        self._audit(
            "anki.note_revision_advanced",
            {
                "note_id": note_id,
                "expected_revision": expected_revision,
                "revision": revision,
            },
        )
        return revision

    def add_tags_if_revision(
        self,
        note_id: int,
        tags: Iterable[str],
        *,
        expected_revision: str,
    ) -> str:
        """Add tags after an optimistic revision check."""

        self.ensure_note_revision(note_id, expected_revision)
        return self.add_tags_after_revision_check(
            note_id,
            tags,
            expected_revision=expected_revision,
        )

    def add_tags_after_revision_check(
        self,
        note_id: int,
        tags: Iterable[str],
        *,
        expected_revision: str,
    ) -> str:
        """Write tags after the caller proved revision safety before arming."""

        self.add_tags(note_id, tags)
        return self.note_revision(note_id)

    def replace_tags_if_revision(
        self,
        note_id: int,
        tags: Iterable[str],
        *,
        expected_revision: str,
    ) -> str:
        """Replace one note's tags after an optimistic revision check."""

        self.ensure_note_revision(note_id, expected_revision)
        rows = self.notes_info([note_id])
        if len(rows) != 1 or rows[0].get("noteId") != note_id:
            raise AnkiConflictError(f"note {note_id} no longer exists")
        current = {
            str(tag).strip()
            for tag in rows[0].get("tags", [])
            if str(tag).strip()
        }
        desired = {str(tag).strip() for tag in tags if str(tag).strip()}
        removed = sorted(current - desired)
        added = sorted(desired - current)
        if removed:
            self.client.remove_tags([note_id], removed)
        if added:
            self.client.add_tags(note_id, added)
        revision = self.note_revision(note_id)
        self._audit(
            "anki.note_tags_replaced",
            {
                "note_id": note_id,
                "removed_tags": removed,
                "added_tags": added,
                "revision": revision,
            },
        )
        return revision

    def build_add_note_payload(self, fields: dict[str, str], tags: Iterable[str]) -> dict:
        """Return an add-note payload scoped to this profile's deck and model."""

        return {
            "deckName": self.profile.deck_name,
            "modelName": self.profile.model_name,
            "fields": fields,
            "tags": list(tags),
        }

    def note_field_value(self, note_id: int, field_name: str) -> str:
        """Return one field value from an existing note, or an empty string."""

        info = self.client.invoke("notesInfo", {"notes": [note_id]}) or []
        if not info:
            return ""
        raw = info[0].get("fields", {}).get(field_name, {})
        return raw.get("value", "") if isinstance(raw, dict) else str(raw)

    def note_card_ids(self, note_id: int) -> list[int]:
        """Return Anki card ids for one existing note."""

        return self.client.note_card_ids(note_id)

    def ensure_note_cards(self, note_id: int, expected_note_key: str) -> list[int]:
        """Generate and verify cards in place for one exact existing note."""

        card_ids = self.client.ensure_note_cards(
            note_id,
            expected_model_name=self.profile.model_name,
            note_key_field=self.note_key_field,
            expected_note_key=expected_note_key,
        )
        generated_card_ids = _positive_unique_card_ids(card_ids)
        if generated_card_ids is None:
            raise AnkiConflictError(
                f"note {note_id} returned invalid card ids after recreation"
            )
        rows = self.notes_info([note_id])
        if len(rows) != 1 or rows[0].get("noteId") != note_id:
            raise AnkiConflictError(
                f"note {note_id} disappeared while its cards were recreated"
            )
        row = rows[0]
        fields = row.get("fields")
        raw_note_key = fields.get(self.note_key_field) if isinstance(fields, dict) else None
        actual_note_key = (
            str(raw_note_key.get("value") or "").strip()
            if isinstance(raw_note_key, dict)
            else ""
        )
        if row.get("modelName") != self.profile.model_name or actual_note_key != expected_note_key:
            raise AnkiConflictError(
                f"note {note_id} changed identity while its cards were recreated"
            )
        raw_cards = row.get("cards")
        verified_card_ids = _positive_unique_card_ids(raw_cards)
        if (
            verified_card_ids is None
            or set(verified_card_ids) != set(generated_card_ids)
        ):
            raise AnkiConflictError(
                f"note {note_id} still has no verifiable cards after recreation"
            )
        self.client.change_deck(verified_card_ids, self.profile.deck_name)
        card_rows = self.cards_info(verified_card_ids)
        returned_card_ids = (
            _positive_unique_card_ids(
                [row.get("cardId") for row in card_rows]
            )
            if isinstance(card_rows, list)
            and all(isinstance(row, dict) for row in card_rows)
            else None
        )
        if (
            returned_card_ids is None
            or set(returned_card_ids) != set(verified_card_ids)
        ):
            raise AnkiConflictError(
                f"note {note_id} cards could not be verified in the target deck"
            )
        cards_by_id = {row["cardId"]: row for row in card_rows}
        if any(
            str(cards_by_id[card_id].get("deckName") or "")
            != self.profile.deck_name
            for card_id in verified_card_ids
        ):
            raise AnkiConflictError(
                f"note {note_id} cards could not be verified in the target deck"
            )
        self._audit(
            "anki.note_cards_recreated",
            {
                "note_id": note_id,
                "card_ids": sorted(verified_card_ids),
            },
        )
        return verified_card_ids

    def cards_info(self, card_ids: list[int]) -> list[dict]:
        """Return raw Anki cardsInfo rows for card ids."""

        return self.client.cards_info(card_ids)

    def find_profile_new_card_ids(self) -> list[int]:
        """Return new-card ids in this profile's write deck and model."""

        deck = escape_anki_query_value(self.profile.deck_name)
        model = escape_anki_query_value(self.profile.model_name)
        query = f'deck:"{deck}" note:"{model}" is:new'
        return self.client.find_cards(query)

    def set_card_due_values(self, due_by_card_id: dict[int, int]) -> int:
        """Set new-card due slots through AnkiConnect and audit the mutation."""

        updated = self.client.set_card_due_values(due_by_card_id)
        if due_by_card_id:
            self._audit(
                "anki.card_due_values_updated",
                {
                    "card_ids": sorted(due_by_card_id),
                    "updated_count": updated,
                },
            )
        return updated

    def suspend_cards(self, card_ids: list[int], *, reason: str) -> int:
        """Suspend cards, verify every postcondition, and audit the reason."""

        cleaned = _clean_positive_ids(card_ids)
        suspended = self.client.suspend_cards(cleaned)
        if suspended != len(cleaned):
            raise ValueError("Anki did not suspend every requested card")
        states = self.client.are_cards_suspended(cleaned)
        if states != {card_id: True for card_id in cleaned}:
            raise ValueError("Anki suspension postcondition did not match")
        if cleaned:
            self._audit(
                "anki.cards_suspended",
                {
                    "card_ids": cleaned,
                    "reason": reason,
                    "suspended_count": suspended,
                },
            )
        return suspended

    def unsuspend_cards(self, card_ids: list[int], *, reason: str) -> int:
        """Unsuspend cards, verify every postcondition, and audit the reason."""

        cleaned = _clean_positive_ids(card_ids)
        unsuspended = self.client.unsuspend_cards(cleaned)
        if unsuspended != len(cleaned):
            raise ValueError("Anki did not unsuspend every requested card")
        states = self.client.are_cards_suspended(cleaned)
        if states != {card_id: False for card_id in cleaned}:
            raise ValueError("Anki unsuspension postcondition did not match")
        if cleaned:
            self._audit(
                "anki.cards_unsuspended",
                {
                    "card_ids": cleaned,
                    "reason": reason,
                    "unsuspended_count": unsuspended,
                },
            )
        return unsuspended

    def card_suspension_states(self, card_ids: list[int]) -> dict[int, bool]:
        """Read exact suspension states for transaction snapshots and recovery."""

        return self.are_cards_suspended(card_ids)

    def are_cards_suspended(self, card_ids: list[int]) -> dict[int, bool]:
        """Return exact suspension states for post-sync mutation proofs."""

        return self.client.are_cards_suspended(_clean_positive_ids(card_ids))

    def update_note_fields(self, note_id: int, fields: dict[str, str]) -> None:
        """Update fields on an existing note."""

        self.client.update_note_fields(note_id, fields)
        self._audit(
            "anki.note_fields_updated",
            {
                "note_id": note_id,
                "field_names": sorted(fields),
            },
        )

    def store_media_file(self, asset: MediaAsset) -> MediaStoreReceipt:
        """Store one generated media asset in Anki."""

        receipt = self.client.store_media_file(asset)
        self._audit(
            "anki.media_stored",
            {
                "filename": asset.filename,
                "path": asset.path,
                "sha256": receipt.sha256,
                "size": receipt.size,
                "outcome": (
                    "absent_at_preflight"
                    if receipt.absent_at_preflight
                    else "present_at_preflight"
                ),
            },
        )
        return receipt

    def store_media_path(
        self,
        path: Path,
        filename: str | None = None,
    ) -> MediaStoreReceipt:
        """Store one local media file in Anki."""

        receipt = self.client.store_media_path(path, filename=filename)
        self._audit(
            "anki.media_stored",
            {
                "filename": filename or path.name,
                "path": path,
                "sha256": receipt.sha256,
                "size": receipt.size,
                "outcome": (
                    "absent_at_preflight"
                    if receipt.absent_at_preflight
                    else "present_at_preflight"
                ),
            },
        )
        return receipt

    def store_media_data(self, filename: str, data: str) -> MediaStoreReceipt:
        """Store one already-encoded media payload in Anki."""

        receipt = self.client.store_media_data(filename, data)
        self._audit(
            "anki.media_stored",
            {
                "filename": filename,
                "source": "encoded-data",
                "sha256": receipt.sha256,
                "size": receipt.size,
                "outcome": (
                    "absent_at_preflight"
                    if receipt.absent_at_preflight
                    else "present_at_preflight"
                ),
            },
        )
        return receipt

    def retrieve_media_file(self, filename: str) -> bytes | None:
        """Return one Anki media file for read-only preview playback."""

        cleaned = filename.strip()
        if not cleaned:
            return None
        return self.client.retrieve_media_file(cleaned)

    def add_tags(self, note_id: int, tags: Iterable[str]) -> None:
        """Add tags to one note."""

        tag_list = list(tags)
        self.client.add_tags(note_id, tag_list)
        self._audit("anki.tags_added", {"note_id": note_id, "tags": tag_list})

    def remove_legacy_operation_tags(self) -> LegacyOperationTagCleanupResult:
        """Remove obsolete request-id tags from this profile's Anki notes."""

        tags_by_note_id = self._legacy_operation_tags_by_note_id()
        changed_note_ids = list(tags_by_note_id)
        for start in range(0, len(changed_note_ids), _LEGACY_TAG_CLEANUP_BATCH_SIZE):
            batch_note_ids = changed_note_ids[
                start : start + _LEGACY_TAG_CLEANUP_BATCH_SIZE
            ]
            batch_tags = list(
                dict.fromkeys(
                    tag
                    for note_id in batch_note_ids
                    for tag in tags_by_note_id[note_id]
                )
            )
            self.client.remove_tags(batch_note_ids, batch_tags)

        result = _legacy_tag_cleanup_result(tags_by_note_id)
        self._audit(
            "anki.legacy_operation_tags_removed",
            {
                "notes_changed": result.notes_changed,
                "tags_removed": result.tags_removed,
            },
        )
        return result

    def legacy_operation_tag_inventory(self) -> LegacyOperationTagCleanupResult:
        """Return the obsolete internal-tag count without mutating Anki."""

        return _legacy_tag_cleanup_result(self._legacy_operation_tags_by_note_id())

    def _legacy_operation_tags_by_note_id(self) -> dict[int, tuple[str, ...]]:
        note_ids: list[int] = []
        for deck_name in dict.fromkeys(
            (self.profile.deck_name, self.profile.resolved_lookup_deck_name)
        ):
            query = (
                f'deck:"{escape_anki_query_value(deck_name)}" '
                f'note:"{escape_anki_query_value(self.profile.model_name)}" '
                f"tag:{_LEGACY_OPERATION_TAG_PREFIX}*"
            )
            raw_ids = self.client.invoke("findNotes", {"query": query}) or []
            note_ids.extend(
                note_id
                for note_id in raw_ids
                if isinstance(note_id, int)
                and not isinstance(note_id, bool)
                and note_id > 0
            )
        unique_note_ids = list(dict.fromkeys(note_ids))
        note_rows = self.notes_info(unique_note_ids)
        card_ids_by_note_id = {
            note_id: [
                card_id
                for card_id in (row.get("cards") or [])
                if isinstance(card_id, int)
                and not isinstance(card_id, bool)
                and card_id > 0
            ]
            for row in note_rows
            if isinstance((note_id := row.get("noteId")), int)
            and not isinstance(note_id, bool)
            and note_id > 0
        }
        exact_deck_names = {
            self.profile.deck_name,
            self.profile.resolved_lookup_deck_name,
        }
        exact_deck_card_ids = {
            card_id
            for row in self.client.cards_info(
                list(
                    dict.fromkeys(
                        card_id
                        for card_ids in card_ids_by_note_id.values()
                        for card_id in card_ids
                    )
                )
            )
            if isinstance((card_id := row.get("cardId")), int)
            and not isinstance(card_id, bool)
            and str(row.get("deckName") or "") in exact_deck_names
        }
        tags_by_note_id: dict[int, tuple[str, ...]] = {}
        for row in note_rows:
            note_id = row.get("noteId")
            if (
                not isinstance(note_id, int)
                or isinstance(note_id, bool)
                or note_id <= 0
            ):
                continue
            if not any(
                card_id in exact_deck_card_ids
                for card_id in card_ids_by_note_id.get(note_id, ())
            ):
                continue
            tags = tuple(
                dict.fromkeys(
                    str(tag)
                    for tag in (row.get("tags") or [])
                    if _is_legacy_operation_tag(str(tag))
                )
            )
            if tags:
                tags_by_note_id[note_id] = tags
        return tags_by_note_id

    def change_deck(self, card_ids: list[int]) -> None:
        """Move cards into this profile's deck."""

        self.client.change_deck(card_ids, self.profile.deck_name)
        self._audit(
            "anki.deck_changed",
            {
                "card_ids": card_ids,
                "deck_name": self.profile.deck_name,
            },
        )

    def can_add_notes(self, notes: list[dict]) -> list[bool]:
        """Return whether each sanitized payload can be added."""

        payloads = [self._without_legacy_operation_tags(note) for note in notes]
        for note in payloads:
            self._note_identity(note)
        return self.client.can_add_notes(payloads)

    def add_notes(
        self,
        notes: list[dict],
        *,
        baseline_note_index: Mapping[str, ExistingNote] | None = None,
    ) -> list[int | None]:
        """Add notes once per stable note identity and return Anki note ids."""

        payloads = [self._without_legacy_operation_tags(note) for note in notes]
        note_ids: list[int | None] = [None] * len(payloads)
        pending_by_identity: dict[_NoteIdentity, tuple[dict, list[int]]] = {}
        for index, note in enumerate(payloads):
            identity = self._note_identity(note)
            pending = pending_by_identity.get(identity)
            if pending is None:
                pending_by_identity[identity] = (note, [index])
            else:
                conflict = (
                    "duplicate payloads"
                    if _equivalent_note_payloads(pending[0], note)
                    else "conflicting payloads"
                )
                raise AnkiConflictError(
                    f"one add operation contains {conflict} for "
                    f"{self.note_key_field} {identity.note_key!r}"
                )

        pending_items = list(pending_by_identity.values())
        pending_note_keys = tuple(
            identity.note_key for identity in pending_by_identity
        )
        baseline = (
            dict(baseline_note_index)
            if baseline_note_index is not None
            else self.find_existing_notes(
                note_keys=pending_note_keys,
                deck_name=self.profile.deck_name,
            )
        ) if pending_items else {}
        preexisting = [
            identity.note_key
            for identity in pending_by_identity
            if identity.note_key in baseline
        ]
        if preexisting:
            raise AnkiConflictError(
                "refusing to add a note whose stable identity already exists in "
                f"deck {self.profile.deck_name!r}: {preexisting!r}"
            )

        recovered_after_ambiguous_write = False
        added_ids: list[int | None]
        try:
            added_ids = (
                self.client.add_notes([item[0] for item in pending_items])
                if pending_items
                else []
            )
        except ExternalCallError as exc:
            if not exc.retryable:
                raise
            after = self.find_existing_notes(
                note_keys=pending_note_keys,
                deck_name=self.profile.deck_name,
            )
            recovered_ids: list[int | None] = [
                after[identity.note_key].note_id
                if identity.note_key in after
                else None
                for identity in pending_by_identity
            ]
            if not any(note_id is not None for note_id in recovered_ids):
                raise
            added_ids = recovered_ids
            recovered_after_ambiguous_write = True

        for (_, indexes), note_id in zip(pending_items, added_ids, strict=True):
            for index in indexes:
                note_ids[index] = note_id
        self._audit(
            "anki.notes_added",
            {
                "note_count": len(notes),
                "note_ids": note_ids,
                "recovered_after_ambiguous_write": recovered_after_ambiguous_write,
                "operation_id": self.operation_id,
            },
        )
        return note_ids

    def delete_notes(self, note_ids: list[int]) -> None:
        """Delete notes created by a reversible add operation."""

        cleaned = list(dict.fromkeys(note_id for note_id in note_ids if note_id > 0))
        if not cleaned:
            return
        self.client.delete_notes(cleaned)
        self._audit(
            "anki.notes_deleted",
            {
                "note_count": len(cleaned),
                "note_ids": cleaned,
            },
        )

    def sync_full(self) -> None:
        """Run an Anki sync."""

        if not self.sync_after_write:
            self._audit("anki.sync_skipped", {"reason": "disabled_by_config"})
            return
        self.client.sync_full()
        self._audit("anki.sync_full", {})

    def sync_media(self, *, timeout_seconds: float) -> None:
        """Continue media through the same explicitly owned gateway session."""

        cast("AnkiGatewaySyncClient", self.client).sync_media(
            timeout_seconds=timeout_seconds
        )
        self._audit("anki.sync_media", {})

    def _audit(self, event_type: str, details: dict[str, object]) -> None:
        audit_details = {
            "deck_name": self.profile.deck_name,
            "model_name": self.profile.model_name,
            **details,
        }
        self.audit_logger.record(event_type, context=self.audit_context, details=audit_details)

    def _without_legacy_operation_tags(self, note: dict) -> dict:
        """Return a detached note payload without obsolete internal tags."""

        return {
            **note,
            "fields": dict(note.get("fields") or {}),
            "tags": [
                str(tag)
                for tag in (note.get("tags") or [])
                if not _is_legacy_operation_tag(str(tag))
            ],
        }

    def _note_identity(self, note: dict) -> _NoteIdentity:
        deck_name = str(note.get("deckName") or "").strip()
        model_name = str(note.get("modelName") or "").strip()
        if deck_name != self.profile.deck_name:
            raise ValueError("add-note payload deck does not match the repository profile")
        if model_name != self.profile.model_name:
            raise ValueError("add-note payload model does not match the repository profile")
        fields = note.get("fields")
        if not isinstance(fields, dict):
            raise ValueError("add-note payload fields must be a mapping")
        note_key = str(fields.get(self.note_key_field) or "").strip()
        if not note_key:
            raise ValueError(
                f"add-note payload is missing required identity field {self.note_key_field!r}"
            )
        return _NoteIdentity(
            deck_name=deck_name,
            model_name=model_name,
            note_key=note_key,
        )

def _equivalent_note_payloads(first: dict, second: dict) -> bool:
    return (
        str(first.get("deckName") or "") == str(second.get("deckName") or "")
        and str(first.get("modelName") or "") == str(second.get("modelName") or "")
        and dict(first.get("fields") or {}) == dict(second.get("fields") or {})
        and set(str(tag) for tag in (first.get("tags") or []))
        == set(str(tag) for tag in (second.get("tags") or []))
        and dict(first.get("options") or {}) == dict(second.get("options") or {})
    )


def _note_key_regex_query(
    field_name: str,
    value: str,
    *,
    prefix: bool,
) -> str:
    pattern = f"^{re.escape(value)}{'.*' if prefix else ''}$"
    # Anki's ``re:`` terms are raw input: regex backslashes must reach the
    # regex engine unchanged. Only the surrounding query quote is escaped.
    raw_query_pattern = pattern.replace('"', '\\"')
    return f'{field_name}:"re:{raw_query_pattern}"'


def _legacy_tag_cleanup_result(
    tags_by_note_id: dict[int, tuple[str, ...]],
) -> LegacyOperationTagCleanupResult:
    return LegacyOperationTagCleanupResult(
        notes_changed=len(tags_by_note_id),
        tags_removed=sum(len(tags) for tags in tags_by_note_id.values()),
    )


def _is_legacy_operation_tag(tag: str) -> bool:
    return _LEGACY_OPERATION_TAG_PATTERN.fullmatch(tag) is not None


def _clean_positive_ids(values: Iterable[int]) -> list[int]:
    return list(
        dict.fromkeys(
            value
            for value in values
            if isinstance(value, int) and not isinstance(value, bool) and value > 0
        )
    )
