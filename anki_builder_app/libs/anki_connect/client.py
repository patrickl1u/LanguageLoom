"""Facade over raw AnkiConnect HTTP actions."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import math
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from anki_builder_app.deck_content.models import MediaAsset
from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureKind,
)
from anki_builder_app.external.http import ExternalHttpClient, ExternalHttpRequest

from .media import (
    require_no_casefold_media_collisions,
    require_normalized_media_filename,
    require_syncable_media_content,
    require_syncable_media_size,
)
from .models import (
    CARD_DUE_BATCH_SIZE,
    card_due_update_batches,
    ExistingNote,
    MediaStoreAttemptOutcome,
    MediaStoreAttemptStatus,
    MediaStoreReceipt,
)


ANKI_CONNECT_PROVIDER_ID = "anki_connect"
REPLAY_SAFE_MAX_ATTEMPTS = 3
REPLAY_SAFE_RETRY_DELAY_SECONDS = 0.1
ANKI_INFO_BATCH_SIZE = 250
MEDIA_STORE_BATCH_SIZE = 25
MEDIA_STORE_BATCH_MAX_REQUEST_BYTES = 8 * 1024 * 1024
READ_ONLY_ACTIONS = frozenset(
    {
        "ankiBuilderExportSyncState",
        "ankiBuilderListProfiles",
        "ankiBuilderProfileSwitchStatus",
        "areSuspended",
        "canAddNotes",
        "cardsInfo",
        "deckNames",
        "deckNamesAndIds",
        "findCards",
        "findNotes",
        "getDeckConfig",
        "getDeckStats",
        "getMediaFilesNames",
        "modelFieldNames",
        "modelNames",
        "modelStyling",
        "modelTemplates",
        "notesInfo",
        "retrieveMediaFile",
        "version",
    }
)
IDEMPOTENT_WRITE_ACTIONS = frozenset(
    {
        "ankiBuilderEnsureNoteCards",
        "addTags",
        "changeDeck",
        "createDeck",
        "deleteMediaFile",
        "deleteNotes",
        "removeTags",
        "setSpecificValueOfCard",
        "updateModelTemplates",
        "updateNoteFields",
    }
)
# Generic multi requests are safe only when every nested action is a read or assignment.
REPLAY_SAFE_MULTI_ACTIONS = frozenset({"setSpecificValueOfCard"})

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AnkiConnectSettings:
    """Validated transport settings for one AnkiConnect endpoint."""

    url: str
    timeout_seconds: float

    def __post_init__(self) -> None:
        cleaned_url = self.url.strip()
        parsed = urlsplit(cleaned_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("AnkiConnect URL must be an absolute HTTP(S) URL")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("AnkiConnect timeout_seconds must be positive and finite")
        object.__setattr__(self, "url", cleaned_url)
        object.__setattr__(self, "timeout_seconds", float(self.timeout_seconds))


class AnkiConnectError(ExternalCallError):
    """Raised when AnkiConnect cannot complete a requested action."""

    def __init__(
        self,
        *,
        action: str,
        kind: ExternalCallFailureKind,
        message: str,
        retryable: bool,
        status_code: int | None = None,
    ) -> None:
        super().__init__(
            provider_id=ANKI_CONNECT_PROVIDER_ID,
            operation=action,
            kind=kind,
            message=message,
            retryable=retryable,
            status_code=status_code,
        )


class MediaStoreRecoveryRequiredError(AnkiConnectError):
    """A safe media batch had partial, renamed, or unverifiable outcomes."""

    def __init__(
        self,
        *,
        message: str,
        outcomes: tuple[MediaStoreAttemptOutcome, ...],
    ) -> None:
        self.outcomes = outcomes
        self.safe_to_retry = bool(outcomes) and all(
            outcome.status == "verified" for outcome in outcomes
        )
        super().__init__(
            action="storeMediaFile",
            kind=ExternalCallFailureKind.INVALID_RESPONSE,
            message=message,
            retryable=False,
        )


def invoke_info_rows_in_batches(
    invoke: Callable[..., Any],
    *,
    action: str,
    parameter: str,
    item_ids: list[int],
) -> list[dict[str, Any]]:
    """Read collection-sized Anki rows without one unbounded response."""

    rows: list[dict[str, Any]] = []
    for start in range(0, len(item_ids), ANKI_INFO_BATCH_SIZE):
        batch = item_ids[start : start + ANKI_INFO_BATCH_SIZE]
        rows.extend(
            _require_object_rows(
                action,
                invoke(action, {parameter: batch}),
            )
        )
    return rows


def escape_anki_query_value(value: str) -> str:
    """Return a safely escaped value for an Anki browser query."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


class AnkiConnectClient:
    """High-level facade for AnkiConnect actions used by the Discord bot."""

    def __init__(
        self,
        settings: AnkiConnectSettings,
        http_client: ExternalHttpClient,
    ) -> None:
        self.settings = settings
        self.url = settings.url
        self.http_client = http_client

    def invoke(
        self,
        action: str,
        params: Mapping[str, object] | None = None,
        *,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ) -> Any:
        """Invoke a raw AnkiConnect action and return its result."""
        cleaned_action = action.strip()
        if not cleaned_action:
            raise ValueError("AnkiConnect action is required")
        payload = {
            "action": cleaned_action,
            "version": 5,
            "params": dict(params) if params is not None else {},
        }
        max_attempts = (
            REPLAY_SAFE_MAX_ATTEMPTS
            if _is_replay_safe_action(cleaned_action, payload["params"])
            else 1
        )
        for attempt in range(1, max_attempts + 1):
            try:
                response = self.http_client.execute(
                    ExternalHttpRequest(
                        provider_id=ANKI_CONNECT_PROVIDER_ID,
                        operation=cleaned_action,
                        method="POST",
                        url=self.url,
                        timeout_seconds=(
                            self.settings.timeout_seconds
                            if timeout_seconds is None
                            else timeout_seconds
                        ),
                        deadline_monotonic=deadline_monotonic,
                        accepted_statuses=frozenset({200}),
                        json_body=payload,
                        # Loading another Anki profile invalidates keep-alive sockets.
                        headers={
                            "Content-Type": "application/json",
                            "Connection": "close",
                        },
                    )
                )
                break
            except ExternalCallError as exc:
                delay = _replay_safe_retry_delay(
                    replay_safe=max_attempts > 1,
                    failure=exc,
                    attempt=attempt,
                    deadline_monotonic=deadline_monotonic,
                )
                if delay is None:
                    raise AnkiConnectError(
                        action=cleaned_action,
                        kind=exc.kind,
                        message=str(exc),
                        retryable=exc.retryable,
                        status_code=exc.status_code,
                    ) from exc
                logger.warning(
                    "Retrying replay-safe AnkiConnect action",
                    extra={
                        "anki_action": cleaned_action,
                        "attempt": attempt,
                        "max_attempts": max_attempts,
                    },
                )
                time.sleep(delay)
        else:
            raise AssertionError("AnkiConnect retry loop did not return or raise")

        try:
            data = response.json()
        except ValueError as exc:
            raise AnkiConnectError(
                action=cleaned_action,
                kind=ExternalCallFailureKind.INVALID_RESPONSE,
                message="AnkiConnect returned non-JSON output",
                retryable=False,
            ) from exc

        if not isinstance(data, dict) or "error" not in data or "result" not in data:
            raise AnkiConnectError(
                action=cleaned_action,
                kind=ExternalCallFailureKind.INVALID_RESPONSE,
                message="AnkiConnect returned an invalid response envelope",
                retryable=False,
            )
        error = data["error"]
        if error is not None and (not isinstance(error, str) or not error.strip()):
            raise AnkiConnectError(
                action=cleaned_action,
                kind=ExternalCallFailureKind.INVALID_RESPONSE,
                message="AnkiConnect returned an invalid response envelope",
                retryable=False,
            )
        if error is not None:
            raise AnkiConnectError(
                action=cleaned_action,
                kind=ExternalCallFailureKind.REJECTED,
                message=error,
                retryable=False,
            )
        return data["result"]

    def find_cards(self, query: str) -> list[int]:
        """Return Anki card ids matching a browser query."""

        return _require_int_list(
            "findCards", self.invoke("findCards", {"query": query})
        )

    def set_card_due_values(
        self, due_by_card_id: dict[int, int], *, batch_size: int = CARD_DUE_BATCH_SIZE
    ) -> int:
        """Set protected new-card due values, raising when Anki rejects the update."""

        updated = 0
        for batch in card_due_update_batches(due_by_card_id, batch_size):
            result = self.invoke(
                "ankiBuilderSetNewCardDueValues", {"updates": batch},
            )
            if (
                not isinstance(result, dict)
                or set(result) != {"updated_count"}
                or type(result["updated_count"]) is not int
                or result["updated_count"] != len(batch)
            ):
                raise _invalid_response(
                    "ankiBuilderSetNewCardDueValues", "due update count did not match batch",
                )
            updated += len(batch)
        return updated

    def ensure_ready(
        self,
        deck_name: str,
        model_name: str,
        required_fields: Iterable[str],
    ) -> None:
        """Raise if AnkiConnect, deck, note type, or fields are unavailable."""
        version = self.invoke("version")
        if not isinstance(version, int) or version < 5:
            raise AnkiConnectError(
                action="ensure_ready",
                kind=ExternalCallFailureKind.REJECTED,
                message=f"AnkiConnect API v5 required, got {version!r}",
                retryable=False,
            )

        decks = _require_string_list("deckNames", self.invoke("deckNames"))
        if deck_name not in decks:
            raise AnkiConnectError(
                action="ensure_ready",
                kind=ExternalCallFailureKind.REJECTED,
                message=f"deck not found in Anki: {deck_name!r}",
                retryable=False,
            )

        models = _require_string_list("modelNames", self.invoke("modelNames"))
        if model_name not in models:
            raise AnkiConnectError(
                action="ensure_ready",
                kind=ExternalCallFailureKind.REJECTED,
                message=f"note type not found in Anki: {model_name!r}",
                retryable=False,
            )

        actual_fields = _require_string_list(
            "modelFieldNames",
            self.invoke("modelFieldNames", {"modelName": model_name}),
        )
        missing = [field for field in required_fields if field not in actual_fields]
        if missing:
            raise AnkiConnectError(
                action="ensure_ready",
                kind=ExternalCallFailureKind.REJECTED,
                message=f"note type {model_name!r} is missing required fields: {', '.join(missing)}",
                retryable=False,
            )

    def store_media_file(self, asset: MediaAsset) -> MediaStoreReceipt:
        """Store a media asset without replacing an existing Anki file."""

        return self.store_media_path(asset.path, asset.filename)

    def store_media_path(
        self,
        path: Path,
        filename: str | None = None,
    ) -> MediaStoreReceipt:
        """Store a local file without replacing an existing Anki file."""

        requested_filename = _require_media_filename(filename or path.name)
        if not path.exists():
            raise AnkiConnectError(
                action="storeMediaFile",
                kind=ExternalCallFailureKind.REJECTED,
                message=f"media file does not exist: {path}",
                retryable=False,
            )
        try:
            require_syncable_media_size(path.stat().st_size)
        except ValueError as exc:
            raise AnkiConnectError(
                action="storeMediaFile",
                kind=ExternalCallFailureKind.REJECTED,
                message=f"invalid media file size for {requested_filename!r}: {exc}",
                retryable=False,
            ) from exc
        return self.store_media_bytes(requested_filename, path.read_bytes())

    def store_media_data(self, filename: str, data: str) -> MediaStoreReceipt:
        """Store one base64-encoded payload through the safe media contract."""

        requested_filename = _require_media_filename(filename)
        try:
            content = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise AnkiConnectError(
                action="storeMediaFile",
                kind=ExternalCallFailureKind.REJECTED,
                message=f"invalid base64 media payload for {filename!r}",
                retryable=False,
            ) from exc
        return self.store_media_bytes(requested_filename, content)

    def store_media_bytes(
        self,
        filename: str,
        content: bytes,
    ) -> MediaStoreReceipt:
        """Store raw media bytes and return their verified receipt."""

        return self.store_media_batch([(filename, content)])[0]

    def store_media_batch(
        self,
        entries: Iterable[tuple[str, bytes]],
    ) -> list[MediaStoreReceipt]:
        """Store without overwrites, validating every resulting byte.

        Stock AnkiConnect cannot make the preflight and write atomic. A concurrent
        collision or interrupted batch raises MediaStoreRecoveryRequiredError with
        per-file outcomes; any filename Anki created by renaming is left untouched.
        """

        payloads = list(entries)
        if not payloads:
            return []
        _require_media_batch_names(filename for filename, _content in payloads)
        for filename, content in payloads:
            try:
                require_syncable_media_content(content)
            except ValueError as exc:
                raise AnkiConnectError(
                    action="storeMediaFile",
                    kind=ExternalCallFailureKind.REJECTED,
                    message=f"invalid media payload for {filename!r}: {exc}",
                    retryable=False,
                ) from exc

        filenames = [filename for filename, _content in payloads]
        exact_existing_names = self._exact_existing_media_names(filenames)
        existing = {
            filename: (
                self.retrieve_media_file(filename)
                if filename in exact_existing_names
                else None
            )
            for filename in filenames
        }
        vanished = [
            filename
            for filename in exact_existing_names
            if existing[filename] is None
        ]
        if vanished:
            raise AnkiConnectError(
                action="storeMediaFile",
                kind=ExternalCallFailureKind.INVALID_RESPONSE,
                message=(
                    "Anki media changed during collision preflight: "
                    f"{', '.join(repr(filename) for filename in vanished)}"
                ),
                retryable=False,
            )

        for filename, content in payloads:
            current = existing[filename]
            if current is not None and current != content:
                raise AnkiConnectError(
                    action="storeMediaFile",
                    kind=ExternalCallFailureKind.REJECTED,
                    message=(
                        "refusing to overwrite existing Anki media with different "
                        f"content: {filename!r}"
                    ),
                    retryable=False,
                )

        missing = [
            (filename, content)
            for filename, content in payloads
            if existing[filename] is None
        ]
        for batch in _media_store_write_batches(missing):
            self._store_missing_media_batch(batch)

        return [
            MediaStoreReceipt(
                filename=filename,
                size=len(content),
                sha256=hashlib.sha256(content).hexdigest(),
                absent_at_preflight=existing[filename] is None,
            )
            for filename, content in payloads
        ]

    def _store_missing_media_batch(
        self,
        payloads: list[tuple[str, bytes]],
    ) -> None:
        action_params: list[dict[str, object]] = [
            {
                "filename": filename,
                "data": base64.b64encode(content).decode("ascii"),
                "deleteExisting": False,
            }
            for filename, content in payloads
        ]
        actions: list[dict[str, object]] = [
            {
                "action": "storeMediaFile",
                "params": params,
            }
            for params in action_params
        ]
        returned_names: list[object] | None
        try:
            if len(actions) == 1:
                result = self.invoke("storeMediaFile", action_params[0])
                returned_names = [result]
            else:
                result = self.invoke("multi", {"actions": actions})
                returned_names = result if isinstance(result, list) else None
        except RuntimeError as exc:
            outcomes = self._media_attempt_outcomes(payloads, returned_names=None)
            if all(outcome.status == "verified" for outcome in outcomes):
                return
            raise MediaStoreRecoveryRequiredError(
                message=(
                    "Anki media storage was interrupted with partial or unknown "
                    "outcomes; inspect the attached outcomes before retrying"
                ),
                outcomes=outcomes,
            ) from exc

        expected_names = [filename for filename, _content in payloads]
        response_is_exact = returned_names == expected_names
        outcomes = self._media_attempt_outcomes(payloads, returned_names)
        if response_is_exact and all(
            outcome.status == "verified" for outcome in outcomes
        ):
            return
        raise MediaStoreRecoveryRequiredError(
            message=(
                "Anki returned a renamed or invalid media-store result, or stored "
                "content did not match; inspect the attached recovery outcomes"
            ),
            outcomes=outcomes,
        )

    def _media_attempt_outcomes(
        self,
        payloads: list[tuple[str, bytes]],
        returned_names: list[object] | None,
    ) -> tuple[MediaStoreAttemptOutcome, ...]:
        try:
            actual = self._retrieve_media_batch(
                [filename for filename, _content in payloads]
            )
        except RuntimeError:
            actual = None

        outcomes: list[MediaStoreAttemptOutcome] = []
        for index, (filename, content) in enumerate(payloads):
            raw_returned = (
                returned_names[index]
                if returned_names is not None and index < len(returned_names)
                else None
            )
            returned = raw_returned if isinstance(raw_returned, str) else None
            status: MediaStoreAttemptStatus
            if returned is not None and returned != filename:
                status = "orphaned_rename"
            elif actual is None:
                status = "unknown"
            elif actual[filename] == content:
                status = "verified"
            elif actual[filename] is None:
                status = "unknown"
            else:
                status = "requested_conflict"
            outcomes.append(
                MediaStoreAttemptOutcome(
                    requested_filename=filename,
                    expected_size=len(content),
                    expected_sha256=hashlib.sha256(content).hexdigest(),
                    status=status,
                    returned_filename=returned,
                )
            )
        return tuple(outcomes)

    def _retrieve_media_batch(
        self,
        filenames: list[str],
    ) -> dict[str, bytes | None]:
        return {
            filename: self.retrieve_media_file(filename) for filename in filenames
        }

    def _exact_existing_media_names(self, filenames: list[str]) -> frozenset[str]:
        exact_names: set[str] = set()
        for start in range(0, len(filenames), MEDIA_STORE_BATCH_SIZE):
            batch = filenames[start : start + MEDIA_STORE_BATCH_SIZE]
            actions = [
                {
                    "action": "getMediaFilesNames",
                    "params": {"pattern": filename},
                }
                for filename in batch
            ]
            if len(actions) == 1:
                raw_results: object = [
                    self.invoke(
                        "getMediaFilesNames",
                        {"pattern": batch[0]},
                    )
                ]
            else:
                raw_results = self.invoke("multi", {"actions": actions})
            if not isinstance(raw_results, list) or len(raw_results) != len(batch):
                raise AnkiConnectError(
                    action="getMediaFilesNames",
                    kind=ExternalCallFailureKind.INVALID_RESPONSE,
                    message="Anki returned invalid media-name collision evidence",
                    retryable=False,
                )
            for requested, raw_matches in zip(batch, raw_results, strict=True):
                if (
                    not isinstance(raw_matches, list)
                    or len(raw_matches) > 1
                    or any(not isinstance(match, str) for match in raw_matches)
                ):
                    raise AnkiConnectError(
                        action="getMediaFilesNames",
                        kind=ExternalCallFailureKind.INVALID_RESPONSE,
                        message="Anki returned invalid media-name collision evidence",
                        retryable=False,
                    )
                if not raw_matches:
                    continue
                actual = raw_matches[0]
                if actual != requested:
                    if actual.casefold() == requested.casefold():
                        raise AnkiConnectError(
                            action="storeMediaFile",
                            kind=ExternalCallFailureKind.REJECTED,
                            message=(
                                "refusing case-insensitive Anki media collision: "
                                f"requested {requested!r}, existing {actual!r}"
                            ),
                            retryable=False,
                        )
                    raise AnkiConnectError(
                        action="getMediaFilesNames",
                        kind=ExternalCallFailureKind.INVALID_RESPONSE,
                        message=(
                            "Anki returned an unrelated media filename for exact "
                            f"pattern {requested!r}: {actual!r}"
                        ),
                        retryable=False,
                    )
                exact_names.add(requested)
        return frozenset(exact_names)

    def retrieve_media_file(self, filename: str) -> bytes | None:
        """Return one media file from Anki, or None when Anki does not have it."""

        result = self.invoke("retrieveMediaFile", {"filename": filename})
        return _decode_media_result(filename, result)

    def build_note_index(
        self,
        deck_name: str,
        model_name: str,
        note_key_field: str,
    ) -> dict[str, ExistingNote]:
        """Return existing notes keyed by the template note-key field."""
        deck_part = f'deck:"{escape_anki_query_value(deck_name)}" ' if deck_name else ""
        query = f'{deck_part}note:"{escape_anki_query_value(model_name)}"'
        note_ids = _require_int_list(
            "findNotes", self.invoke("findNotes", {"query": query})
        )
        if not note_ids:
            return {}

        info = self.notes_info(note_ids)
        index: dict[str, ExistingNote] = {}
        for row in info:
            fields = row.get("fields")
            if not isinstance(fields, dict):
                raise _invalid_response("notesInfo", "note fields must be objects")
            raw_note_key = fields.get(note_key_field)
            if raw_note_key is None:
                raw_note_key = {}
            if not isinstance(raw_note_key, dict):
                raise _invalid_response(
                    "notesInfo", "note field values must be objects"
                )
            note_key = str(raw_note_key.get("value") or "").strip()
            note_id = row.get("noteId")
            if not isinstance(note_id, int) or isinstance(note_id, bool):
                raise _invalid_response("notesInfo", "noteId values must be integers")
            card_ids = _require_int_list("notesInfo", row.get("cards"))
            if note_key and isinstance(note_id, int):
                previous = index.get(note_key)
                if previous is not None:
                    raise _invalid_response(
                        "notesInfo",
                        f"duplicate {note_key_field} value {note_key!r} on note ids "
                        f"{previous.note_id} and {note_id}",
                    )
                index[note_key] = ExistingNote(note_id=note_id, card_ids=card_ids)
        return index

    def update_note_fields(self, note_id: int, fields: dict[str, str]) -> None:
        """Update fields on an existing Anki note."""
        self.invoke("updateNoteFields", {"note": {"id": note_id, "fields": fields}})

    def ensure_note_cards(
        self,
        note_id: int,
        *,
        expected_model_name: str,
        note_key_field: str,
        expected_note_key: str,
    ) -> list[int]:
        """Idempotently generate cards for one exact existing note."""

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
            raise _invalid_response(
                "ankiBuilderEnsureNoteCards", "expected an object result"
            )
        returned_note_id = result.get("note_id")
        raw_card_ids = result.get("card_ids")
        if (
            type(returned_note_id) is not int
            or returned_note_id <= 0
            or returned_note_id != note_id
        ):
            raise _invalid_response(
                "ankiBuilderEnsureNoteCards", "returned a different note id"
            )
        return _require_positive_unique_int_list(
            "ankiBuilderEnsureNoteCards",
            raw_card_ids,
        )

    def note_card_ids(self, note_id: int) -> list[int]:
        """Return card ids for one Anki note."""
        info = self.notes_info([note_id])
        if not info:
            return []
        return _require_int_list("notesInfo", info[0].get("cards"))

    def notes_info(self, note_ids: list[int]) -> list[dict[str, Any]]:
        """Return note rows using bounded AnkiConnect response batches."""

        return invoke_info_rows_in_batches(
            self.invoke,
            action="notesInfo",
            parameter="notes",
            item_ids=note_ids,
        )

    def cards_info(self, card_ids: list[int]) -> list[dict[str, Any]]:
        """Return card rows using bounded AnkiConnect response batches."""

        return invoke_info_rows_in_batches(
            self.invoke,
            action="cardsInfo",
            parameter="cards",
            item_ids=card_ids,
        )

    def add_tags(self, note_id: int, tags: Iterable[str]) -> None:
        """Add tags to an Anki note."""
        cleaned = [tag.strip() for tag in tags if str(tag).strip()]
        if cleaned:
            self.invoke("addTags", {"notes": [note_id], "tags": " ".join(cleaned)})

    def remove_tags(self, note_ids: Iterable[int], tags: Iterable[str]) -> None:
        """Remove the selected tags from a bounded set of Anki notes."""

        cleaned_note_ids = list(
            dict.fromkeys(
                note_id
                for note_id in note_ids
                if isinstance(note_id, int)
                and not isinstance(note_id, bool)
                and note_id > 0
            )
        )
        cleaned_tags = list(
            dict.fromkeys(str(tag).strip() for tag in tags if str(tag).strip())
        )
        if cleaned_note_ids and cleaned_tags:
            self.invoke(
                "removeTags",
                {"notes": cleaned_note_ids, "tags": " ".join(cleaned_tags)},
            )

    def change_deck(self, card_ids: list[int], deck_name: str) -> None:
        """Move cards to a target deck."""
        if card_ids:
            self.invoke("changeDeck", {"cards": card_ids, "deck": deck_name})

    def suspend_cards(self, card_ids: list[int]) -> int:
        """Suspend unique positive card ids and require exact confirmation."""

        return self._set_cards_suspended("suspend", card_ids)

    def unsuspend_cards(self, card_ids: list[int]) -> int:
        """Unsuspend unique positive card ids and require exact confirmation."""

        return self._set_cards_suspended("unsuspend", card_ids)

    def are_cards_suspended(self, card_ids: list[int]) -> dict[int, bool]:
        """Return one exact suspension state for every unique positive card id."""

        cleaned = _clean_positive_ids(card_ids)
        if not cleaned:
            return {}
        result = _require_list(
            "areSuspended",
            self.invoke("areSuspended", {"cards": cleaned}),
        )
        if len(result) != len(cleaned) or any(
            type(value) is not bool for value in result
        ):
            raise _invalid_response(
                "areSuspended",
                "expected one boolean per requested card",
            )
        return dict(zip(cleaned, result, strict=True))

    def _set_cards_suspended(self, action: str, card_ids: list[int]) -> int:
        cleaned = _clean_positive_ids(card_ids)
        if not cleaned:
            return 0
        desired = action == "suspend"
        states = self.are_cards_suspended(cleaned)
        pending = [card_id for card_id in cleaned if states[card_id] != desired]
        if not pending:
            return len(cleaned)
        # The pinned AnkiConnect unsuspend method has no return statement.
        # Boolean acknowledgements (including an idempotent false) or that
        # specific null result still require exact state readback. A transport
        # failure propagates without replaying a possibly committed write.
        acknowledgement = self.invoke(action, {"cards": pending})
        if type(acknowledgement) is not bool and not (
            action == "unsuspend" and acknowledgement is None
        ):
            raise _invalid_response(action, "unsupported suspension acknowledgement")
        if self.are_cards_suspended(cleaned) != {card_id: desired for card_id in cleaned}:
            raise _invalid_response(action, "suspension state did not match after mutation")
        return len(cleaned)

    def can_add_notes(self, notes: list[dict[str, Any]]) -> list[bool]:
        """Return whether each note payload can be added."""
        if not notes:
            return []
        result = _require_list(
            "canAddNotes", self.invoke("canAddNotes", {"notes": notes})
        )
        if len(result) != len(notes) or any(
            not isinstance(item, bool) for item in result
        ):
            raise _invalid_response("canAddNotes", "expected one boolean per note")
        return result

    def add_notes(self, notes: list[dict[str, Any]]) -> list[int | None]:
        """Add note payloads and return note ids or None values."""
        if not notes:
            return []
        result = _require_list("addNotes", self.invoke("addNotes", {"notes": notes}))
        note_ids = [item for item in result if item is not None]
        valid = all(type(item) is int and item > 0 for item in note_ids)
        if (
            len(result) != len(notes)
            or not valid
            or len(note_ids) != len(set(note_ids))
        ):
            raise _invalid_response(
                "addNotes",
                "expected one unique positive integer or null per note",
            )
        return result

    def delete_notes(self, note_ids: list[int]) -> None:
        """Delete notes and every Anki card generated from them."""

        cleaned = list(dict.fromkeys(note_id for note_id in note_ids if note_id > 0))
        if cleaned:
            self.invoke("deleteNotes", {"notes": cleaned})

    def sync_full(self) -> None:
        """Run an Anki sync."""
        self.invoke("sync")


def _is_replay_safe_action(action: str, params: object) -> bool:
    if action in READ_ONLY_ACTIONS or action in IDEMPOTENT_WRITE_ACTIONS:
        return True
    if action != "multi" or not isinstance(params, Mapping):
        return False
    actions = params.get("actions")
    if not isinstance(actions, list) or not actions:
        return False
    return all(
        isinstance(item, Mapping)
        and item.get("action") in READ_ONLY_ACTIONS | REPLAY_SAFE_MULTI_ACTIONS
        for item in actions
    )


def _decode_media_result(filename: str, result: object) -> bytes | None:
    if result is False or result is None:
        return None
    if not isinstance(result, str):
        raise AnkiConnectError(
            action="retrieveMediaFile",
            kind=ExternalCallFailureKind.INVALID_RESPONSE,
            message=f"unexpected retrieveMediaFile result for {filename!r}",
            retryable=False,
        )
    try:
        return base64.b64decode(result, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AnkiConnectError(
            action="retrieveMediaFile",
            kind=ExternalCallFailureKind.INVALID_RESPONSE,
            message=f"invalid base64 media payload for {filename!r}",
            retryable=False,
        ) from exc


def _media_store_write_batches(
    payloads: list[tuple[str, bytes]],
) -> Iterable[list[tuple[str, bytes]]]:
    """Bound multi writes by count and encoded JSON request-body size.

    A valid item larger than the multi-request budget is yielded alone so the
    caller sends it through the single-file action.
    """

    batch: list[tuple[str, bytes]] = []
    for payload in payloads:
        candidate = [*batch, payload]
        if batch and (
            len(candidate) > MEDIA_STORE_BATCH_SIZE
            or _media_store_request_body_size(candidate)
            > MEDIA_STORE_BATCH_MAX_REQUEST_BYTES
        ):
            yield batch
            batch = [payload]
        else:
            batch = candidate
    if batch:
        yield batch


def _media_store_request_body_size(payloads: list[tuple[str, bytes]]) -> int:
    """Return exact default-JSON body bytes without materializing base64 data."""

    actions = [
        {
            "action": "storeMediaFile",
            "params": {
                "filename": filename,
                "data": "",
                "deleteExisting": False,
            },
        }
        for filename, _content in payloads
    ]
    body = {
        "action": "multi",
        "version": 5,
        "params": {"actions": actions},
    }
    empty_payload_bytes = len(json.dumps(body).encode("utf-8"))
    encoded_content_bytes = sum(
        4 * ((len(content) + 2) // 3) for _filename, content in payloads
    )
    return empty_payload_bytes + encoded_content_bytes


def _require_media_filename(value: object) -> str:
    try:
        return require_normalized_media_filename(value)
    except ValueError as exc:
        raise AnkiConnectError(
            action="storeMediaFile",
            kind=ExternalCallFailureKind.REJECTED,
            message=str(exc),
            retryable=False,
        ) from exc


def _require_media_batch_names(values: Iterable[str]) -> tuple[str, ...]:
    try:
        return require_no_casefold_media_collisions(values)
    except ValueError as exc:
        raise AnkiConnectError(
            action="storeMediaFile",
            kind=ExternalCallFailureKind.REJECTED,
            message=str(exc),
            retryable=False,
        ) from exc


def _clean_positive_ids(values: Iterable[int]) -> list[int]:
    return list(
        dict.fromkeys(
            value
            for value in values
            if isinstance(value, int) and not isinstance(value, bool) and value > 0
        )
    )


def _replay_safe_retry_delay(
    *,
    replay_safe: bool,
    failure: ExternalCallError,
    attempt: int,
    deadline_monotonic: float | None,
) -> float | None:
    if not replay_safe or not failure.retryable or attempt >= REPLAY_SAFE_MAX_ATTEMPTS:
        return None
    if deadline_monotonic is not None:
        remaining = deadline_monotonic - time.monotonic()
        if remaining <= REPLAY_SAFE_RETRY_DELAY_SECONDS:
            return None
    return REPLAY_SAFE_RETRY_DELAY_SECONDS


def _require_list(action: str, result: object) -> list[Any]:
    if not isinstance(result, list):
        raise _invalid_response(action, "expected a list result")
    return result


def _require_int_list(action: str, result: object) -> list[int]:
    items = _require_list(action, result)
    if any(not isinstance(item, int) or isinstance(item, bool) for item in items):
        raise _invalid_response(action, "expected integer values")
    return items


def _require_positive_unique_int_list(action: str, result: object) -> list[int]:
    items = _require_int_list(action, result)
    if not items:
        raise _invalid_response(action, "expected at least one card id")
    if any(item <= 0 for item in items):
        raise _invalid_response(action, "expected positive card ids")
    if len(set(items)) != len(items):
        raise _invalid_response(action, "expected unique card ids")
    return items


def _require_string_list(action: str, result: object) -> list[str]:
    items = _require_list(action, result)
    if any(not isinstance(item, str) for item in items):
        raise _invalid_response(action, "expected string values")
    return items


def _require_object_rows(action: str, result: object) -> list[dict[str, Any]]:
    items = _require_list(action, result)
    if any(not isinstance(item, dict) for item in items):
        raise _invalid_response(action, "expected object rows")
    return items


def _invalid_response(action: str, detail: str) -> AnkiConnectError:
    return AnkiConnectError(
        action=action,
        kind=ExternalCallFailureKind.INVALID_RESPONSE,
        message=f"AnkiConnect {action} returned an invalid response: {detail}",
        retryable=False,
    )
