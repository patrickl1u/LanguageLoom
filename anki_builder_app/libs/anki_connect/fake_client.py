"""In-memory AnkiConnect test double for dry-run tests."""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from anki_builder_app.deck_content.models import MediaAsset
from anki_builder_app.deck_content.schema import DEFAULT_REQUIRED_MODEL_FIELDS
from .media import (
    require_no_casefold_media_collisions,
    require_syncable_media_content,
    require_syncable_media_size,
)
from .models import CARD_DUE_BATCH_SIZE, ExistingNote, MediaStoreReceipt, card_due_update_batches

if TYPE_CHECKING:
    from anki_builder_app.anki_runtime.models import AnkiSyncResult

JAPANESE_REQUIRED_MODEL_FIELDS = (
    "Expression",
    "Kana",
    "ExampleTranslation",
    "ExampleFlag",
    "ExampleSource",
    "DefinitionFlag",
    "DefinitionSource",
    "CharacterBreakdown",
    "Source",
)


@dataclass
class FakeAnkiConnectClient:
    """Record AnkiConnect-style calls without contacting Anki."""

    url: str = "fake://ankiconnect"
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    fields_by_note: dict[int, dict[str, str]] = field(default_factory=dict)
    tags_by_note: dict[int, list[str]] = field(default_factory=dict)
    cards_by_note: dict[int, list[int]] = field(default_factory=dict)
    deck_by_card: dict[int, str] = field(default_factory=dict)
    model_by_note: dict[int, str] = field(default_factory=dict)
    media_by_filename: dict[str, bytes] = field(default_factory=dict)
    current_profile: str = "User 1"
    profiles: tuple[str, ...] = ("User 1", "AnkiBuilderUser-123")
    next_note_id: int = 1
    suspended_card_ids: set[int] = field(default_factory=set)

    def invoke(
        self,
        action: str,
        params: Mapping[str, object] | None = None,
        *,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ) -> Any:
        """Record an action and return a safe default result."""
        del timeout_seconds, deadline_monotonic
        payload = dict(params) if params is not None else {}
        self.calls.append((action, payload))
        if action == "version":
            return 5
        if action == "deckNames":
            return ["Chinese Test::Imported", "Chinese", "Japanese::Test"]
        if action == "modelNames":
            return ["Chinese JSON Vocab+++", "Japanese JSON Vocab"]
        if action == "getDeckStats":
            raw_decks = payload.get("decks")
            decks = raw_decks if isinstance(raw_decks, list) else []
            return {
                str(index): {
                    "name": str(deck_name),
                    "new_count": index,
                    "learn_count": index + 1,
                    "review_count": index + 2,
                    "total_in_deck": index + 3,
                }
                for index, deck_name in enumerate(decks, start=1)
            }
        if action == "modelFieldNames":
            return sorted(
                set(DEFAULT_REQUIRED_MODEL_FIELDS) | set(JAPANESE_REQUIRED_MODEL_FIELDS)
            )
        if action == "modelTemplates":
            return {
                "Card 1": {
                    "Front": "{{Expression}}",
                    "Back": (
                        "{{FrontSide}}"
                        "{{#ExampleTranslation}}{{ExampleTranslation}}"
                        "{{/ExampleTranslation}}"
                    ),
                }
            }
        if action == "createDeck":
            return None
        if action == "ankiBuilderExportSyncState":
            return {
                "syncKey": "fake-sync-key",
                "syncUser": "fake-user",
                "hostNum": 1,
                "syncMedia": True,
            }
        if action == "ankiBuilderListProfiles":
            return {
                "current_profile": self.current_profile,
                "profiles": list(self.profiles),
            }
        if action == "ankiBuilderProfileSwitchStatus":
            return {
                "ready": True,
                "background_operations": 0,
                "media_syncing": False,
            }
        if action == "ankiBuilderLoadExistingProfile":
            profile_name = str(payload.get("profileName") or "").strip()
            if profile_name not in self.profiles:
                raise RuntimeError(f"Anki profile not found: {profile_name}")
            self.current_profile = profile_name
            return {"profile": profile_name}
        if action == "ankiBuilderLoadUserProfile":
            profile_name = str(payload.get("profileName") or "").strip()
            if profile_name and profile_name not in self.profiles:
                self.profiles = (*self.profiles, profile_name)
            if profile_name:
                self.current_profile = profile_name
            return {"profile": profile_name}
        if action == "ankiBuilderUnloadToIdle":
            profile_name = str(payload.get("profileName") or "").strip()
            if not profile_name:
                raise RuntimeError("profileName is required")
            if profile_name not in self.profiles:
                self.profiles = (*self.profiles, profile_name)
            self.current_profile = profile_name
            return {"profile": profile_name}
        if action == "ankiBuilderResetRegistration":
            return None
        if action == "ankiBuilderEnsureNoteCards":
            note_id = payload.get("noteId")
            if type(note_id) is not int or note_id <= 0:
                raise RuntimeError("noteId must be a positive integer")
            fields = self.fields_by_note.get(note_id)
            if fields is None:
                raise RuntimeError(f"note not found: {note_id}")
            expected_model = str(payload.get("expectedModelName") or "").strip()
            note_key_field = str(payload.get("noteKeyField") or "").strip()
            expected_note_key = str(payload.get("expectedNoteKey") or "").strip()
            if not expected_model or not note_key_field or not expected_note_key:
                raise RuntimeError("expected note identity is required")
            if self.model_by_note.get(note_id, "") != expected_model:
                raise RuntimeError("note model changed before card recreation")
            if note_key_field not in fields:
                raise RuntimeError("note key field is missing before card recreation")
            if str(fields[note_key_field]).strip() != expected_note_key:
                raise RuntimeError("note identity changed before card recreation")
            card_ids = self.cards_by_note.setdefault(note_id, [])
            created = not card_ids
            if created:
                card_id = note_id + 10_000
                card_ids.append(card_id)
                self.deck_by_card.setdefault(card_id, "")
            verified_card_ids = _require_generated_card_ids(card_ids)
            return {
                "note_id": note_id,
                "card_ids": verified_card_ids,
                "created": created,
            }
        if action == "areSuspended":
            raw_cards = payload.get("cards")
            cards = raw_cards if isinstance(raw_cards, list) else []
            return [card_id in self.suspended_card_ids for card_id in cards]
        if action == "suspend":
            raw_cards = payload.get("cards")
            cards = raw_cards if isinstance(raw_cards, list) else []
            self.suspended_card_ids.update(
                card_id for card_id in cards if isinstance(card_id, int)
            )
            return True
        if action == "unsuspend":
            raw_cards = payload.get("cards")
            cards = raw_cards if isinstance(raw_cards, list) else []
            self.suspended_card_ids.difference_update(
                card_id for card_id in cards if isinstance(card_id, int)
            )
            return True
        if action == "findNotes":
            query = str(payload.get("query") or "")
            if query.startswith("tag:"):
                tag = query.removeprefix("tag:")
                return [
                    note_id
                    for note_id, tags in self.tags_by_note.items()
                    if tag in tags
                ]
            return []
        if action == "notesInfo":
            raw_note_ids = payload.get("notes")
            note_ids = raw_note_ids if isinstance(raw_note_ids, list) else []
            return [
                {
                    "noteId": note_id,
                    "modelName": self.model_by_note.get(note_id, ""),
                    "fields": {
                        name: {"value": value}
                        for name, value in self.fields_by_note[note_id].items()
                    },
                    "tags": list(self.tags_by_note.get(note_id, [])),
                    "cards": list(self.cards_by_note.get(note_id, [])),
                }
                for note_id in note_ids
                if isinstance(note_id, int) and note_id in self.fields_by_note
            ]
        if action == "retrieveMediaFile":
            data = self.media_by_filename.get(str(payload.get("filename", "")))
            return base64.b64encode(data).decode("ascii") if data is not None else False
        if action == "getMediaFilesNames":
            pattern = str(payload.get("pattern") or "")
            return [name for name in self.media_by_filename if name == pattern]
        if action == "storeMediaFile":
            filename = str(payload.get("filename") or "")
            encoded = payload.get("data")
            if not filename or not isinstance(encoded, str):
                raise RuntimeError("filename and base64 media data are required")
            content = base64.b64decode(encoded, validate=True)
            existing = self.media_by_filename.get(filename)
            if (
                existing is not None
                and existing != content
                and payload.get("deleteExisting") is False
            ):
                stem, separator, suffix = filename.rpartition(".")
                base = stem if separator else filename
                extension = f".{suffix}" if separator else ""
                filename = f"{base}_1{extension}"
            self.media_by_filename[filename] = content
            return filename
        if action == "canAddNotes":
            raw_notes = payload.get("notes")
            notes = raw_notes if isinstance(raw_notes, list) else []
            return [True for _ in notes]
        if action == "addNotes":
            raw_notes = payload.get("notes")
            notes = raw_notes if isinstance(raw_notes, list) else []
            added_note_ids: list[int] = []
            for note in notes:
                if not isinstance(note, Mapping):
                    continue
                while self.next_note_id in self.fields_by_note:
                    self.next_note_id += 1
                note_id = self.next_note_id
                self.next_note_id += 1
                raw_fields = note.get("fields")
                raw_tags = note.get("tags")
                self.fields_by_note[note_id] = {
                    str(name): str(value)
                    for name, value in (
                        raw_fields.items() if isinstance(raw_fields, Mapping) else ()
                    )
                }
                self.tags_by_note[note_id] = (
                    [str(tag) for tag in raw_tags] if isinstance(raw_tags, list) else []
                )
                self.cards_by_note[note_id] = [note_id + 10_000]
                self.deck_by_card[note_id + 10_000] = str(note.get("deckName") or "")
                self.model_by_note[note_id] = str(note.get("modelName") or "")
                added_note_ids.append(note_id)
            return added_note_ids
        return None

    def find_cards(self, query: str) -> list[int]:
        """Return no cards for dry-run queries by default."""

        self.invoke("findCards", {"query": query})
        return []

    def set_card_due_values(
        self, due_by_card_id: dict[int, int], *, batch_size: int = CARD_DUE_BATCH_SIZE
    ) -> int:
        """Record strict due updates without changing Anki."""

        for batch in card_due_update_batches(due_by_card_id, batch_size):
            self.invoke("ankiBuilderSetNewCardDueValues", {"updates": batch})
        return len(due_by_card_id)

    def ensure_ready(
        self,
        deck_name: str,
        model_name: str,
        required_fields: Iterable[str],
    ) -> None:
        """Pretend AnkiConnect, deck, model, and fields are available."""
        self.invoke(
            "ensureReady",
            {
                "deckName": deck_name,
                "modelName": model_name,
                "requiredFields": list(required_fields),
            },
        )

    def store_media_file(self, asset: MediaAsset) -> MediaStoreReceipt:
        """Record collision-safe media storage."""

        return self.store_media_path(asset.path, asset.filename)

    def store_media_path(
        self,
        path: Path,
        filename: str | None = None,
    ) -> MediaStoreReceipt:
        """Record collision-safe media path storage."""

        if not path.exists():
            raise RuntimeError(f"media file does not exist: {path}")
        try:
            require_syncable_media_size(path.stat().st_size)
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        content = path.read_bytes()
        return self.store_media_batch([(filename or path.name, content)])[0]

    def store_media_data(self, filename: str, data: str) -> MediaStoreReceipt:
        """Record collision-safe storage for base64-encoded media."""

        return self.store_media_batch(
            [(filename, base64.b64decode(data, validate=True))]
        )[0]

    def store_media_batch(
        self,
        entries: Iterable[tuple[str, bytes]],
    ) -> list[MediaStoreReceipt]:
        """Apply the real facade's non-overwrite contract in memory."""

        payloads = list(entries)
        try:
            require_no_casefold_media_collisions(
                filename for filename, _content in payloads
            )
            for _filename, content in payloads:
                require_syncable_media_content(content)
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        for filename, content in payloads:
            existing = self.media_by_filename.get(filename)
            if existing is not None and existing != content:
                raise RuntimeError(
                    f"refusing to overwrite existing Anki media: {filename}"
                )
        receipts: list[MediaStoreReceipt] = []
        for filename, content in payloads:
            absent_at_preflight = filename not in self.media_by_filename
            if absent_at_preflight:
                result = self.invoke(
                    "storeMediaFile",
                    {
                        "filename": filename,
                        "data": base64.b64encode(content).decode("ascii"),
                        "deleteExisting": False,
                    },
                )
                if result != filename:
                    raise RuntimeError("fake Anki renamed a media file")
            if self.media_by_filename.get(filename) != content:
                raise RuntimeError("fake Anki media verification failed")
            receipts.append(
                MediaStoreReceipt(
                    filename=filename,
                    size=len(content),
                    sha256=hashlib.sha256(content).hexdigest(),
                    absent_at_preflight=absent_at_preflight,
                )
            )
        return receipts

    def retrieve_media_file(self, filename: str) -> bytes | None:
        """Return fake media data by filename."""
        result = self.invoke("retrieveMediaFile", {"filename": filename})
        return base64.b64decode(result) if isinstance(result, str) else None

    def build_note_index(
        self,
        deck_name: str,
        model_name: str,
        note_key_field: str,
    ) -> dict[str, ExistingNote]:
        """Return an empty note index for dry-run add flows."""
        self.invoke(
            "buildNoteIndex",
            {
                "deckName": deck_name,
                "modelName": model_name,
                "noteKeyField": note_key_field,
            },
        )
        return {}

    def update_note_fields(self, note_id: int, fields: dict[str, str]) -> None:
        """Update in-memory note fields."""
        self.fields_by_note.setdefault(note_id, {}).update(fields)
        self.invoke("updateNoteFields", {"note": {"id": note_id, "fields": fields}})

    def ensure_note_cards(
        self,
        note_id: int,
        *,
        expected_model_name: str,
        note_key_field: str,
        expected_note_key: str,
    ) -> list[int]:
        """Generate deterministic cards after validating the exact fake note."""

        result = self.invoke(
            "ankiBuilderEnsureNoteCards",
            {
                "noteId": note_id,
                "expectedModelName": expected_model_name,
                "noteKeyField": note_key_field,
                "expectedNoteKey": expected_note_key,
            },
        )
        if not isinstance(result, Mapping):
            raise RuntimeError("fake card recreation returned an invalid result")
        returned_note_id = result.get("note_id")
        if (
            type(returned_note_id) is not int
            or returned_note_id <= 0
            or returned_note_id != note_id
        ):
            raise RuntimeError("fake card recreation returned an invalid note id")
        raw_card_ids = result.get("card_ids")
        return _require_generated_card_ids(raw_card_ids)

    def note_card_ids(self, note_id: int) -> list[int]:
        """Return deterministic cards for dry-run notes."""
        self.invoke("notesInfo", {"notes": [note_id]})
        return list(self.cards_by_note.get(note_id, []))

    def notes_info(self, note_ids: list[int]) -> list[dict[str, Any]]:
        """Return structured fake note rows through the public client contract."""

        result = self.invoke("notesInfo", {"notes": note_ids})
        return list(result) if isinstance(result, list) else []

    def cards_info(self, card_ids: list[int]) -> list[dict[str, Any]]:
        """Return deterministic identity/deck rows for fake cards."""
        self.invoke("cardsInfo", {"cards": card_ids})
        return [
            {"cardId": card_id, "deckName": self.deck_by_card.get(card_id, "")}
            for card_id in card_ids
            if card_id in self.deck_by_card
        ]

    def add_tags(self, note_id: int, tags: Iterable[str]) -> None:
        """Record tag updates."""
        tag_list = list(tags)
        existing = self.tags_by_note.setdefault(note_id, [])
        existing.extend(tag for tag in tag_list if tag not in existing)
        self.invoke("addTags", {"notes": [note_id], "tags": " ".join(tag_list)})

    def remove_tags(self, note_ids: Iterable[int], tags: Iterable[str]) -> None:
        """Record tag removals."""

        cleaned_note_ids = list(
            dict.fromkeys(note_id for note_id in note_ids if note_id > 0)
        )
        cleaned_tags = list(dict.fromkeys(str(tag) for tag in tags if str(tag)))
        for note_id in cleaned_note_ids:
            existing = self.tags_by_note.setdefault(note_id, [])
            self.tags_by_note[note_id] = [
                tag for tag in existing if tag not in cleaned_tags
            ]
        if cleaned_note_ids and cleaned_tags:
            self.invoke(
                "removeTags",
                {"notes": cleaned_note_ids, "tags": " ".join(cleaned_tags)},
            )

    def change_deck(self, card_ids: list[int], deck_name: str) -> None:
        """Record deck changes."""
        for card_id in card_ids:
            self.deck_by_card[card_id] = deck_name
        self.invoke("changeDeck", {"cards": card_ids, "deck": deck_name})

    def suspend_cards(self, card_ids: list[int]) -> int:
        """Record suspension of unique positive card ids."""

        cleaned = _clean_positive_ids(card_ids)
        if not cleaned:
            return 0
        if self.invoke("suspend", {"cards": cleaned}) is not True:
            raise RuntimeError("fake Anki did not confirm suspension")
        return len(cleaned)

    def unsuspend_cards(self, card_ids: list[int]) -> int:
        """Record restoration of unique positive card ids."""

        cleaned = _clean_positive_ids(card_ids)
        if not cleaned:
            return 0
        if self.invoke("unsuspend", {"cards": cleaned}) is not True:
            raise RuntimeError("fake Anki did not confirm unsuspension")
        return len(cleaned)

    def are_cards_suspended(self, card_ids: list[int]) -> dict[int, bool]:
        """Return deterministic in-memory suspension state."""

        cleaned = _clean_positive_ids(card_ids)
        result = self.invoke("areSuspended", {"cards": cleaned})
        if not isinstance(result, list) or len(result) != len(cleaned):
            raise RuntimeError("fake Anki returned invalid suspension state")
        return dict(zip(cleaned, (bool(value) for value in result), strict=True))

    def can_add_notes(self, notes: list[dict[str, Any]]) -> list[bool]:
        """Return that all notes can be added."""
        self.invoke("canAddNotes", {"notes": notes})
        return [True for _ in notes]

    def add_notes(self, notes: list[dict[str, Any]]) -> list[int | None]:
        """Return deterministic fake note ids."""
        result = self.invoke("addNotes", {"notes": notes})
        if not isinstance(result, list) or len(result) != len(notes):
            raise RuntimeError("fake Anki returned invalid add-note ids")
        note_ids = [item for item in result if item is not None]
        if any(type(item) is not int or item <= 0 for item in note_ids) or len(
            note_ids
        ) != len(set(note_ids)):
            raise RuntimeError("fake Anki returned invalid add-note ids")
        return list(result)

    def delete_notes(self, note_ids: list[int]) -> None:
        """Delete deterministic fake notes."""

        cleaned = list(dict.fromkeys(note_id for note_id in note_ids if note_id > 0))
        if not cleaned:
            return
        for note_id in cleaned:
            self.fields_by_note.pop(note_id, None)
            self.tags_by_note.pop(note_id, None)
            self.cards_by_note.pop(note_id, None)
            self.model_by_note.pop(note_id, None)
        self.invoke("deleteNotes", {"notes": cleaned})

    def sync_full(self) -> None:
        """Record a sync request."""
        self.invoke("sync")

    def sync_collection(
        self,
        *,
        include_media: bool,
        timeout_seconds: float,
    ) -> None:
        """Record no remote side effect in the deterministic fake."""

        del include_media, timeout_seconds

    def reset_registration(self) -> object:
        """Reset deterministic registration state through the typed surface."""

        return self.invoke("ankiBuilderResetRegistration")

    def sync_media(self, *, timeout_seconds: float) -> None:
        """Represent successful bounded media synchronization without networking."""

        del timeout_seconds

    def download_full_sync(self, *, timeout_seconds: float) -> None:
        """Represent a successful server-authoritative dry-run download."""

        del timeout_seconds

    def download_recovery_collection(
        self,
        *,
        timeout_seconds: float,
    ) -> AnkiSyncResult:
        """Represent the isolated recovery collection-download capability."""

        from anki_builder_app.anki_runtime.models import AnkiSyncMode, AnkiSyncResult

        del timeout_seconds
        return AnkiSyncResult(
            job_id="fake-recovery-collection",
            mode=AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION,
            result={
                "mode": AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION.value,
                "sync_output": {
                    "collection_blocked_upload_request_count": 0,
                    "collection_download_request_count": 1,
                    "collection_transport_transcript_sha256": "0" * 64,
                    "collection_upload_request_count": 0,
                    "download_only_transport": (
                        "loopback-collection-route-allowlist-v1"
                    ),
                    "full_download_completed": True,
                    "ordinary_sync": False,
                    "upload": False,
                },
            },
        )

    def download_recovery_media(
        self,
        *,
        timeout_seconds: float,
    ) -> AnkiSyncResult:
        """Represent the isolated recovery media-download capability."""

        from anki_builder_app.anki_runtime.models import AnkiSyncMode, AnkiSyncResult

        del timeout_seconds
        return AnkiSyncResult(
            job_id="fake-recovery-media",
            mode=AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
            result={
                "mode": AnkiSyncMode.SERVER_DOWNLOAD_MEDIA.value,
                "sync_output": {
                    "download_only_transport": ("loopback-media-route-allowlist-v1"),
                    "local_media_empty_before_sync": False,
                    "local_media_reset": False,
                    "local_pending_upload_count": 0,
                    "media_begin_request_count": 1,
                    "media_blocked_upload_request_count": 0,
                    "media_changes_request_count": 1,
                    "media_download_completed": True,
                    "media_download_request_count": 0,
                    "media_sanity_request_count": 0,
                    "media_transport_transcript_sha256": "0" * 64,
                    "media_upload_request_count": 0,
                    "ordinary_sync": False,
                    "terminal_media_progress": {
                        "added": "",
                        "checked": "",
                        "removed": "",
                    },
                    "upload": False,
                },
            },
        )

    def reset_recovery_media(self) -> object:
        """Represent a successful local-only recovery media reset."""

        return {
            "local_media_empty": True,
            "local_media_reset": True,
            "media_database_removed": True,
            "network_accessed": False,
        }


def _clean_positive_ids(values: Iterable[int]) -> list[int]:
    return list(
        dict.fromkeys(
            value
            for value in values
            if isinstance(value, int) and not isinstance(value, bool) and value > 0
        )
    )


def _require_generated_card_ids(value: object) -> list[int]:
    if not isinstance(value, list) or not value:
        raise RuntimeError("fake card recreation returned invalid card ids")
    if any(type(card_id) is not int or card_id <= 0 for card_id in value):
        raise RuntimeError("fake card recreation returned invalid card ids")
    if len(set(value)) != len(value):
        raise RuntimeError("fake card recreation returned duplicate card ids")
    return list(value)
