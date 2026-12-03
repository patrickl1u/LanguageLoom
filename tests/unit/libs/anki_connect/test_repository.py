"""Tests for the profile-scoped Anki repository."""

from __future__ import annotations

import base64
import hashlib
import time
import unittest

from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.observability.audit import AuditContext
from anki_builder_app.external.calls import ExternalCallFailureKind
from anki_builder_app.libs.anki_connect.client import AnkiConnectError
from anki_builder_app.libs.anki_connect.models import ExistingNote, MediaStoreReceipt
from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository
from anki_builder_app.study_profiles.models import StudyProfile


REQUIRED_FIELDS = ("Expression", "Meaning")
NOTE_KEY_FIELD = "Key"


class FakeClient:
    """Minimal fake Anki client used by repository tests."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.note_fields_by_id: dict[int, dict[str, str]] = {}
        self.note_tags_by_id: dict[int, list[str]] = {}
        self.find_notes_response: list[int] = []
        self.media_by_filename: dict[str, str | bool] = {}
        self.deck_name_by_note_id: dict[int, str] = {}
        self.can_add_results: list[bool] = []
        self.next_note_id = 100
        self.add_notes_error_before_write: AnkiConnectError | None = None
        self.add_notes_error_after_write: AnkiConnectError | None = None
        self.add_notes_commit_count_before_error: int | None = None
        self.fail_remove_tags_call: int | None = None
        self.remove_tags_calls = 0
        self.suspended_card_ids: set[int] = set()
        self.note_cards_by_id: dict[int, list[int]] = {}
        self.ensure_note_cards_result: object | None = None
        self.cards_info_result: object | None = None

    def invoke(self, action, params=None):
        self.calls.append((action, params or {}))
        if action == "version":
            return 5
        if action == "findNotes":
            query = str((params or {}).get("query") or "")
            if query.startswith("tag:"):
                tag = query.removeprefix("tag:")
                return [
                    note_id
                    for note_id, tags in self.note_tags_by_id.items()
                    if tag in tags
                ]
            if "tag:anki_builder_op_*" in query:
                return [
                    note_id
                    for note_id, tags in self.note_tags_by_id.items()
                    if any(tag.startswith("anki_builder_op_") for tag in tags)
                ]
            if f'{NOTE_KEY_FIELD}:"' in query:
                return list(self.note_fields_by_id)
            return list(self.find_notes_response)
        if action == "notesInfo":
            return [
                {
                    "noteId": note_id,
                    "fields": {
                        field_name: {"value": value}
                        for field_name, value in self.note_fields_by_id.get(note_id, {}).items()
                    },
                    "tags": list(self.note_tags_by_id.get(note_id, [])),
                    "cards": list(
                        self.note_cards_by_id.get(note_id, [note_id + 1_000])
                    ),
                    "modelName": "Chinese Model",
                }
                for note_id in (params or {}).get("notes", [])
                if note_id in self.note_fields_by_id
            ]
        if action == "retrieveMediaFile":
            return self.media_by_filename.get(str((params or {}).get("filename")), False)
        return None

    def ensure_ready(self, deck_name, model_name, required_fields):
        self.calls.append(
            (
                "ensure_ready",
                {
                    "deck_name": deck_name,
                    "model_name": model_name,
                    "required_fields": tuple(required_fields),
                },
            )
        )

    def build_note_index(self, deck_name, model_name, note_key_field):
        self.calls.append(
            (
                "build_note_index",
                {
                    "deck_name": deck_name,
                    "model_name": model_name,
                    "note_key_field": note_key_field,
                },
            )
        )
        return {
            "existing-key": ExistingNote(note_id=99, card_ids=[1099]),
            **{
                fields[note_key_field]: ExistingNote(
                    note_id=note_id,
                    card_ids=[note_id + 1_000],
                )
                for note_id, fields in self.note_fields_by_id.items()
                if fields.get(note_key_field)
            },
        }
    def note_card_ids(self, note_id):
        self.calls.append(("note_card_ids", {"note_id": note_id}))
        return [201, 202]

    def ensure_note_cards(
        self,
        note_id,
        *,
        expected_model_name,
        note_key_field,
        expected_note_key,
    ):
        self.calls.append(
            (
                "ensure_note_cards",
                {
                    "note_id": note_id,
                    "expected_model_name": expected_model_name,
                    "note_key_field": note_key_field,
                    "expected_note_key": expected_note_key,
                },
            )
        )
        if self.ensure_note_cards_result is not None:
            return self.ensure_note_cards_result
        return list(self.note_cards_by_id.get(note_id, [note_id + 1_000]))

    def cards_info(self, card_ids):
        self.calls.append(("cards_info", {"card_ids": list(card_ids)}))
        if self.cards_info_result is not None:
            return self.cards_info_result
        return [
            {
                "cardId": card_id,
                "reps": 1,
                "deckName": self.deck_name_by_note_id.get(
                    card_id - 1_000,
                    "Chinese::Profile 1",
                ),
            }
            for card_id in card_ids
        ]

    def find_cards(self, query):
        self.calls.append(("find_cards", {"query": query}))
        return [301, 302]

    def set_card_due_values(self, due_by_card_id):
        self.calls.append(("set_card_due_values", {"due_by_card_id": dict(due_by_card_id)}))
        return len(due_by_card_id)

    def suspend_cards(self, card_ids):
        self.calls.append(("suspend_cards", {"card_ids": list(card_ids)}))
        self.suspended_card_ids.update(card_ids)
        return len(card_ids)

    def unsuspend_cards(self, card_ids):
        self.calls.append(("unsuspend_cards", {"card_ids": list(card_ids)}))
        self.suspended_card_ids.difference_update(card_ids)
        return len(card_ids)

    def are_cards_suspended(self, card_ids):
        self.calls.append(("are_cards_suspended", {"card_ids": list(card_ids)}))
        return {
            card_id: card_id in self.suspended_card_ids for card_id in card_ids
        }

    def change_deck(self, card_ids, deck_name):
        self.calls.append(("change_deck", {"card_ids": card_ids, "deck_name": deck_name}))

    def update_note_fields(self, note_id, fields):
        self.calls.append(("update_note_fields", {"note_id": note_id, "fields": fields}))
        self.note_fields_by_id.setdefault(note_id, {}).update(fields)

    def store_media_path(self, path, filename=None):
        self.calls.append(("store_media_path", {"path": path, "filename": filename}))
        content = path.read_bytes()
        return MediaStoreReceipt(
            filename=filename or path.name,
            size=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            absent_at_preflight=True,
        )

    def store_media_data(self, filename, data):
        self.calls.append(("store_media_data", {"filename": filename, "data": data}))
        content = base64.b64decode(data, validate=True)
        return MediaStoreReceipt(
            filename=filename,
            size=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            absent_at_preflight=True,
        )

    def retrieve_media_file(self, filename):
        self.calls.append(("retrieve_media_file", {"filename": filename}))
        payload = self.media_by_filename.get(filename)
        return base64.b64decode(payload) if isinstance(payload, str) else None

    def add_tags(self, note_id, tags):
        self.calls.append(("add_tags", {"note_id": note_id, "tags": list(tags)}))
        existing = self.note_tags_by_id.setdefault(note_id, [])
        existing.extend(tag for tag in tags if tag not in existing)

    def remove_tags(self, note_ids, tags):
        note_ids = list(note_ids)
        tags = list(tags)
        self.calls.append(("remove_tags", {"note_ids": note_ids, "tags": tags}))
        self.remove_tags_calls += 1
        if self.fail_remove_tags_call == self.remove_tags_calls:
            raise RuntimeError("removeTags failed")
        for note_id in note_ids:
            self.note_tags_by_id[note_id] = [
                tag
                for tag in self.note_tags_by_id.get(note_id, [])
                if tag not in tags
            ]

    def can_add_notes(self, notes):
        self.calls.append(("can_add_notes", {"notes": notes}))
        if self.can_add_results:
            return list(self.can_add_results)
        return [True] * len(notes)

    def add_notes(self, notes):
        self.calls.append(("add_notes", {"notes": notes}))
        if self.add_notes_error_before_write is not None:
            raise self.add_notes_error_before_write
        note_ids = []
        committed_notes = (
            notes[: self.add_notes_commit_count_before_error]
            if self.add_notes_error_after_write is not None
            and self.add_notes_commit_count_before_error is not None
            else notes
        )
        for note in committed_notes:
            note_id = self.next_note_id
            self.next_note_id += 1
            self.note_fields_by_id[note_id] = dict(note.get("fields") or {})
            self.note_tags_by_id[note_id] = list(note.get("tags") or [])
            note_ids.append(note_id)
        if self.add_notes_error_after_write is not None:
            raise self.add_notes_error_after_write
        return note_ids

    def delete_notes(self, note_ids):
        self.calls.append(("delete_notes", {"note_ids": list(note_ids)}))

    def sync_full(self):
        self.calls.append(("sync", {}))


class _LargeDeckTargetedClient(FakeClient):
    """Model server-side filtering without allocating the resident collection."""

    def __init__(self, *, collection_note_count: int) -> None:
        super().__init__()
        self.collection_note_count = collection_note_count

    def invoke(self, action, params=None):
        self.calls.append((action, params or {}))
        if action == "findNotes":
            return [self.collection_note_count]
        if action == "notesInfo":
            return [
                {
                    "noteId": self.collection_note_count,
                    "fields": {"Key": {"value": "target-key"}},
                    "tags": [],
                    "cards": [self.collection_note_count + 10_000],
                    "modelName": "Chinese Model",
                }
            ]
        return None


class FakeAuditLogger:
    """Recording audit logger for repository tests."""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def record(self, event_type, *, context, details=None) -> None:
        self.events.append(
            {
                "event_type": event_type,
                "context": context,
                "details": dict(details or {}),
            }
        )


def _repository(
    profile: StudyProfile,
    client: FakeClient,
    audit_logger: FakeAuditLogger | None = None,
    *,
    sync_after_write: bool = True,
    operation_id: str = "test-operation",
) -> AnkiNoteRepository:
    return AnkiNoteRepository(
        profile=profile,
        client=client,
        required_fields=REQUIRED_FIELDS,
        note_key_field=NOTE_KEY_FIELD,
        audit_logger=audit_logger or FakeAuditLogger(),
        audit_context=AuditContext(operation_id="test-operation", profile_id=profile.profile_id, actor_user_id=123),
        operation_id=operation_id,
        sync_after_write=sync_after_write,
    )


def _anki_connect_error(*, retryable: bool) -> AnkiConnectError:
    return AnkiConnectError(
        action="addNotes",
        kind=(
            ExternalCallFailureKind.UNAVAILABLE
            if retryable
            else ExternalCallFailureKind.REJECTED
        ),
        message="ambiguous addNotes failure",
        retryable=retryable,
    )


def _legacy_operation_tag(digit: str) -> str:
    return "anki_builder_op_" + digit * 64


class AnkiNoteRepositoryTests(unittest.TestCase):
    """Verify repository methods use the resolved profile."""

    def test_repository_uses_profile_write_deck_for_ready_and_lookup_deck_for_index(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
            lookup_deck_name="Chinese",
        )
        repository = _repository(profile, client)

        repository.ensure_ready()
        index = repository.build_note_index()

        self.assertIn("existing-key", index)
        self.assertEqual(client.calls[0][0], "ensure_ready")
        self.assertEqual(client.calls[0][1]["deck_name"], "Chinese::Profile 1")
        self.assertEqual(client.calls[0][1]["model_name"], "Chinese Model")
        self.assertEqual(client.calls[1][0], "ensure_ready")
        self.assertEqual(client.calls[1][1]["deck_name"], "Chinese")
        self.assertEqual(client.calls[1][1]["model_name"], "Chinese Model")
        self.assertEqual(
            client.calls[2],
            (
                "build_note_index",
                {
                    "deck_name": "Chinese",
                    "model_name": "Chinese Model",
                    "note_key_field": NOTE_KEY_FIELD,
                },
            ),
        )

    def test_repository_skips_second_ready_check_when_lookup_deck_matches_write_deck(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)

        repository.ensure_ready()

        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0][0], "ensure_ready")
        self.assertEqual(client.calls[0][1]["deck_name"], "Chinese::Profile 1")

    def test_recovery_tag_search_covers_write_and_distinct_lookup_decks(self) -> None:
        client = FakeClient()
        client.find_notes_response = [42, 42, 43]
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Write",
            lookup_deck_name="Chinese::Lookup",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)

        self.assertEqual(repository.find_note_ids_by_tag("recovery-tag"), [42, 43])

        queries = [
            params["query"]
            for action, params in client.calls
            if action == "findNotes"
        ]
        self.assertEqual(len(queries), 2)
        self.assertIn('deck:"Chinese::Write"', queries[0])
        self.assertIn('deck:"Chinese::Lookup"', queries[1])

    def test_version_invokes_profile_client(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)

        version = repository.version()

        self.assertEqual(version, 5)
        self.assertEqual(client.calls, [("version", {})])

    def test_repository_uses_the_injected_gateway_session_without_profile_switching(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Japanese::Profile 1",
            model_name="Japanese Model",
            owner_user_id=123,
        )
        repository = _repository(profile, client)

        repository.deck_names()

        self.assertEqual(client.calls, [("deckNames", {})])

    def test_build_add_note_payload_targets_profile_deck_and_model(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)

        payload = repository.build_add_note_payload({"Traditional": "測試"}, ["anki_builder"])

        self.assertEqual(
            payload,
            {
                "deckName": "Chinese::Profile 1",
                "modelName": "Chinese Model",
                "fields": {"Traditional": "測試"},
                "tags": ["anki_builder"],
            },
        )

    def test_profile_new_card_query_uses_write_deck_and_model(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name='Chinese::Profile "1"',
            model_name="Chinese Model",
            lookup_deck_name="Chinese",
        )
        repository = _repository(profile, client)

        card_ids = repository.find_profile_new_card_ids()

        self.assertEqual(card_ids, [301, 302])
        self.assertEqual(
            client.calls,
            [
                (
                    "find_cards",
                    {
                        "query": 'deck:"Chinese::Profile \\"1\\"" note:"Chinese Model" is:new',
                    },
                )
            ],
        )

    def test_set_card_due_values_audits_update(self) -> None:
        client = FakeClient()
        audit_logger = FakeAuditLogger()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client, audit_logger)

        updated = repository.set_card_due_values({201: 0, 202: 1})

        self.assertEqual(updated, 2)
        self.assertEqual(
            client.calls,
            [("set_card_due_values", {"due_by_card_id": {201: 0, 202: 1}})],
        )
        self.assertEqual(audit_logger.events[0]["event_type"], "anki.card_due_values_updated")
        self.assertEqual(audit_logger.events[0]["details"]["card_ids"], [201, 202])

    def test_delete_notes_deduplicates_ids_and_audits_mutation(self) -> None:
        client = FakeClient()
        audit_logger = FakeAuditLogger()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client, audit_logger)

        repository.delete_notes([101, 101, 0, 102])

        self.assertEqual(
            client.calls,
            [("delete_notes", {"note_ids": [101, 102]})],
        )
        self.assertEqual(audit_logger.events[0]["event_type"], "anki.notes_deleted")
        self.assertEqual(audit_logger.events[0]["details"]["note_ids"], [101, 102])

    def test_suspend_and_unsuspend_verify_and_audit_exact_postconditions(self) -> None:
        client = FakeClient()
        audit_logger = FakeAuditLogger()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client, audit_logger)

        self.assertEqual(
            repository.suspend_cards([201, 201, 0, 202], reason="auto_split"),
            2,
        )
        self.assertEqual(
            repository.unsuspend_cards([202], reason="auto_split_resolved"),
            1,
        )

        self.assertEqual(
            [event["event_type"] for event in audit_logger.events],
            ["anki.cards_suspended", "anki.cards_unsuspended"],
        )
        self.assertEqual(audit_logger.events[0]["details"]["card_ids"], [201, 202])
        self.assertEqual(audit_logger.events[1]["details"]["card_ids"], [202])

    def test_sync_full_delegates_and_audits_when_enabled(self) -> None:
        client = FakeClient()
        audit_logger = FakeAuditLogger()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client, audit_logger)

        repository.sync_full()

        self.assertEqual(client.calls, [("sync", {})])
        self.assertEqual(audit_logger.events[0]["event_type"], "anki.sync_full")

    def test_sync_full_records_skip_without_opening_client_when_disabled(self) -> None:
        client = FakeClient()
        audit_logger = FakeAuditLogger()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Japanese",
            model_name="Japanese JSON Vocab",
        )
        repository = _repository(
            profile,
            client,
            audit_logger,
            sync_after_write=False,
        )

        repository.sync_full()

        self.assertEqual(client.calls, [])
        self.assertEqual(audit_logger.events[0]["event_type"], "anki.sync_skipped")
        self.assertEqual(
            audit_logger.events[0]["details"]["reason"],
            "disabled_by_config",
        )

    def test_note_field_value_reads_existing_note_field(self) -> None:
        client = FakeClient()
        client.note_fields_by_id[42] = {"AltForms": "裏脊"}
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)

        value = repository.note_field_value(42, "AltForms")

        self.assertEqual(value, "裏脊")
        self.assertEqual(client.calls, [("notesInfo", {"notes": [42]})])

    def test_schedule_helpers_delegate_to_profile_client(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)

        card_ids = repository.note_card_ids(42)
        cards_info = repository.cards_info(card_ids)

        self.assertEqual(card_ids, [201, 202])
        self.assertEqual(
            cards_info,
            [
                {"cardId": 201, "reps": 1, "deckName": "Chinese::Profile 1"},
                {"cardId": 202, "reps": 1, "deckName": "Chinese::Profile 1"},
            ],
        )
        self.assertEqual(
            client.calls[-2:],
            [
                ("note_card_ids", {"note_id": 42}),
                ("cards_info", {"card_ids": [201, 202]}),
            ],
        )

    def test_ensure_note_cards_requeries_moves_and_audits_exact_cards(self) -> None:
        client = FakeClient()
        client.note_fields_by_id[42] = {"Key": "note-key-1"}
        client.ensure_note_cards_result = [1042, 2042]
        client.note_cards_by_id[42] = [2042, 1042]
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        audit_logger = FakeAuditLogger()
        repository = _repository(profile, client, audit_logger)

        card_ids = repository.ensure_note_cards(42, "note-key-1")

        self.assertEqual(card_ids, [2042, 1042])
        self.assertEqual(
            client.calls,
            [
                (
                    "ensure_note_cards",
                    {
                        "note_id": 42,
                        "expected_model_name": "Chinese Model",
                        "note_key_field": "Key",
                        "expected_note_key": "note-key-1",
                    },
                ),
                ("notesInfo", {"notes": [42]}),
                (
                    "change_deck",
                    {
                        "card_ids": [2042, 1042],
                        "deck_name": "Chinese::Profile 1",
                    },
                ),
                ("cards_info", {"card_ids": [2042, 1042]}),
            ],
        )
        self.assertEqual(
            audit_logger.events,
            [
                {
                    "event_type": "anki.note_cards_recreated",
                    "context": AuditContext(
                        operation_id="test-operation",
                        profile_id="p1",
                        actor_user_id=123,
                    ),
                    "details": {
                        "deck_name": "Chinese::Profile 1",
                        "model_name": "Chinese Model",
                        "note_id": 42,
                        "card_ids": [1042, 2042],
                    },
                }
            ],
        )

    def test_ensure_note_cards_rejects_invalid_generated_ids_before_requery(self) -> None:
        invalid_results = ([], [0], [True], [1042, 1042])
        for invalid_result in invalid_results:
            with self.subTest(invalid_result=invalid_result):
                client = FakeClient()
                client.ensure_note_cards_result = invalid_result
                profile = StudyProfile(
                    profile_id="p1",
                    display_name="Profile 1",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Profile 1",
                    model_name="Chinese Model",
                )
                repository = _repository(profile, client)

                with self.assertRaisesRegex(
                    AnkiConflictError,
                    "returned invalid card ids",
                ):
                    repository.ensure_note_cards(42, "note-key-1")

                self.assertEqual(
                    [action for action, _params in client.calls],
                    ["ensure_note_cards"],
                )

    def test_ensure_note_cards_rejects_duplicate_or_mismatched_requery_ids(self) -> None:
        for requery_ids in ([1042, 1042], [1043]):
            with self.subTest(requery_ids=requery_ids):
                client = FakeClient()
                client.note_fields_by_id[42] = {"Key": "note-key-1"}
                client.ensure_note_cards_result = [1042]
                client.note_cards_by_id[42] = requery_ids
                profile = StudyProfile(
                    profile_id="p1",
                    display_name="Profile 1",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Profile 1",
                    model_name="Chinese Model",
                )
                repository = _repository(profile, client)

                with self.assertRaisesRegex(
                    AnkiConflictError,
                    "no verifiable cards",
                ):
                    repository.ensure_note_cards(42, "note-key-1")

                self.assertNotIn(
                    "change_deck",
                    [action for action, _params in client.calls],
                )

    def test_ensure_note_cards_rejects_duplicate_card_info_rows(self) -> None:
        client = FakeClient()
        client.note_fields_by_id[42] = {"Key": "note-key-1"}
        client.ensure_note_cards_result = [1042, 2042]
        client.note_cards_by_id[42] = [1042, 2042]
        client.cards_info_result = [
            {"cardId": 1042, "deckName": "Chinese::Profile 1"},
            {"cardId": 1042, "deckName": "Chinese::Profile 1"},
        ]
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)

        with self.assertRaisesRegex(
            AnkiConflictError,
            "could not be verified in the target deck",
        ):
            repository.ensure_note_cards(42, "note-key-1")

    def test_find_note_ids_by_model_field_scopes_query_to_profile_deck_and_model(self) -> None:
        client = FakeClient()
        client.find_notes_response = [42]
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)

        note_ids = repository.find_note_ids_by_model_field("Traditional", "\u6e2c\u8a66")

        self.assertEqual(note_ids, [42])
        self.assertEqual(len(client.calls), 1)
        action, params = client.calls[0]
        self.assertEqual(action, "findNotes")
        self.assertIn('deck:"Chinese::Profile 1"', params["query"])
        self.assertIn('note:"Chinese Model"', params["query"])
        self.assertIn('Traditional:"\u6e2c\u8a66"', params["query"])

    def test_targeted_existing_note_lookup_scopes_and_filters_exact_family_rows(
        self,
    ) -> None:
        client = FakeClient()
        client.note_fields_by_id = {
            1: {"Key": "base"},
            2: {"Key": "base\u241fs1"},
            3: {"Key": "unrelated"},
        }
        client.note_cards_by_id = {1: [], 2: [2002], 3: [2003]}
        repository = _repository(
            StudyProfile(
                profile_id="p1",
                display_name="Profile 1",
                anki_runtime_id="primary",
                deck_name="Chinese::Profile 1",
                model_name="Chinese Model",
            ),
            client,
        )

        index = repository.find_existing_notes(
            note_keys=("base",),
            note_key_prefixes=("base\u241fs",),
        )

        self.assertEqual(
            index,
            {
                "base": ExistingNote(note_id=1, card_ids=[]),
                "base\u241fs1": ExistingNote(note_id=2, card_ids=[2002]),
            },
        )
        find_calls = [call for call in client.calls if call[0] == "findNotes"]
        info_calls = [call for call in client.calls if call[0] == "notesInfo"]
        self.assertEqual(len(find_calls), 1)
        self.assertEqual(len(info_calls), 1)
        query = find_calls[0][1]["query"]
        self.assertIn('deck:"Chinese::Profile 1"', query)
        self.assertIn('note:"Chinese Model"', query)
        self.assertIn('Key:"re:^base$"', query)
        self.assertIn('Key:"re:^base\u241fs.*$"', query)

    def test_targeted_lookup_call_volume_is_independent_of_large_deck_size(
        self,
    ) -> None:
        client = _LargeDeckTargetedClient(collection_note_count=12_001)
        repository = _repository(
            StudyProfile(
                profile_id="large",
                display_name="Large",
                anki_runtime_id="recovery-destination",
                deck_name="Large Deck",
                model_name="Chinese Model",
            ),
            client,
        )

        started_at = time.monotonic()
        index = repository.find_existing_notes(note_keys=("target-key",))
        elapsed_seconds = time.monotonic() - started_at

        self.assertEqual(
            index,
            {"target-key": ExistingNote(note_id=12_001, card_ids=[22_001])},
        )
        self.assertEqual(client.collection_note_count, 12_001)
        self.assertEqual(
            [action for action, _params in client.calls],
            ["findNotes", "notesInfo"],
        )
        self.assertLess(elapsed_seconds, 10.0)

    def test_targeted_lookup_rejects_duplicate_persisted_note_key(self) -> None:
        client = FakeClient()
        client.note_fields_by_id = {
            1: {"Key": "duplicate"},
            2: {"Key": "duplicate"},
        }
        repository = _repository(
            StudyProfile(
                profile_id="p1",
                display_name="Profile 1",
                anki_runtime_id="primary",
                deck_name="Deck",
                model_name="Chinese Model",
            ),
            client,
        )

        with self.assertRaisesRegex(
            AnkiConflictError,
            "multiple existing Anki notes",
        ):
            repository.find_existing_notes(note_keys=("duplicate",))

    def test_find_note_ids_by_model_field_uses_lookup_deck_when_configured(self) -> None:
        client = FakeClient()
        client.find_notes_response = [42]
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
            lookup_deck_name="Chinese",
        )
        repository = _repository(profile, client)

        note_ids = repository.find_note_ids_by_model_field("Traditional", "\u6e2c\u8a66")

        self.assertEqual(note_ids, [42])
        action, params = client.calls[0]
        self.assertEqual(action, "findNotes")
        self.assertIn('deck:"Chinese"', params["query"])
        self.assertNotIn('deck:"Chinese::Profile 1"', params["query"])
        self.assertIn('note:"Chinese Model"', params["query"])
        self.assertIn('Traditional:"\u6e2c\u8a66"', params["query"])

    def test_find_note_ids_by_model_field_can_search_across_decks_explicitly(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)

        repository.find_note_ids_by_model_field("Traditional", "\u6e2c\u8a66", cross_deck=True)

        _action, params = client.calls[0]
        self.assertNotIn('deck:"Chinese::Profile 1"', params["query"])
        self.assertIn('note:"Chinese Model"', params["query"])
        self.assertIn('Traditional:"\u6e2c\u8a66"', params["query"])

    def test_notes_info_delegates_note_ids(self) -> None:
        client = FakeClient()
        client.note_fields_by_id[42] = {"Traditional": "\u6e2c\u8a66"}
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)

        info = repository.notes_info([42])

        self.assertEqual(info[0]["fields"]["Traditional"]["value"], "\u6e2c\u8a66")
        self.assertEqual(client.calls, [("notesInfo", {"notes": [42]})])

    def test_notes_info_batches_collection_sized_reads(self) -> None:
        client = FakeClient()
        note_ids = list(range(1, 602))
        client.note_fields_by_id = {
            note_id: {"Traditional": str(note_id)} for note_id in note_ids
        }
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)

        info = repository.notes_info(note_ids)

        self.assertEqual([row["noteId"] for row in info], note_ids)
        self.assertEqual(
            [len(params["notes"]) for action, params in client.calls if action == "notesInfo"],
            [250, 250, 101],
        )

    def test_deck_note_queries_include_exact_deck_model_and_optional_note_id(self) -> None:
        client = FakeClient()
        client.find_notes_response = [43, "invalid", True, 42]
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name='Chinese::Profile "1"',
            model_name='Chinese "Model"',
        )
        repository = _repository(profile, client)

        note_ids = repository.find_note_ids_in_deck(' Chinese::Profile "1" ')
        owned = repository.note_id_in_deck(42, ' Chinese::Profile "1" ')

        self.assertEqual(note_ids, [43, 42])
        self.assertTrue(owned)
        self.assertEqual(
            client.calls,
            [
                (
                    "findNotes",
                    {
                        "query": 'deck:"Chinese::Profile \\"1\\"" '
                        'note:"Chinese \\"Model\\""'
                    },
                ),
                (
                    "findNotes",
                    {
                        "query": 'deck:"Chinese::Profile \\"1\\"" '
                        'note:"Chinese \\"Model\\"" nid:42'
                    },
                ),
            ],
        )

    def test_deck_note_queries_reject_blank_or_invalid_identifiers_without_a_client(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
        )
        repository = _repository(profile, client)

        self.assertEqual(repository.find_note_ids_in_deck(" "), [])
        self.assertFalse(repository.note_id_in_deck(0, "Deck"))
        self.assertFalse(repository.note_id_in_deck(42, " "))
        self.assertEqual(client.calls, [])

    def test_notes_info_skips_empty_note_ids(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)

        info = repository.notes_info([])

        self.assertEqual(info, [])
        self.assertEqual(client.calls, [])

    def test_store_media_data_delegates_to_safe_client_contract(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        audit_logger = FakeAuditLogger()
        repository = _repository(profile, client, audit_logger)

        receipt = repository.store_media_data("cover.png", "aW1hZ2U=")

        self.assertEqual(
            client.calls,
            [
                (
                    "store_media_data",
                    {"filename": "cover.png", "data": "aW1hZ2U="},
                )
            ],
        )
        self.assertEqual(receipt.filename, "cover.png")
        self.assertTrue(receipt.absent_at_preflight)
        self.assertEqual(audit_logger.events[0]["event_type"], "anki.media_stored")
        self.assertEqual(audit_logger.events[0]["context"].profile_id, "p1")
        self.assertEqual(audit_logger.events[0]["details"]["filename"], "cover.png")
        self.assertEqual(
            audit_logger.events[0]["details"]["outcome"],
            "absent_at_preflight",
        )

    def test_retrieve_media_file_delegates_to_profile_client(self) -> None:
        client = FakeClient()
        client.media_by_filename["word.mp3"] = base64.b64encode(b"mp3").decode("ascii")
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)

        data = repository.retrieve_media_file("word.mp3")

        self.assertEqual(data, b"mp3")
        self.assertEqual(client.calls, [("retrieve_media_file", {"filename": "word.mp3"})])

    def test_update_note_fields_records_audit_event(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        audit_logger = FakeAuditLogger()
        repository = _repository(profile, client, audit_logger)

        repository.update_note_fields(42, {"Meaning": "updated", "Audio": "[sound:test.mp3]"})

        self.assertEqual(
            client.calls,
            [
                (
                    "update_note_fields",
                    {"note_id": 42, "fields": {"Meaning": "updated", "Audio": "[sound:test.mp3]"}},
                )
            ],
        )
        self.assertEqual(audit_logger.events[0]["event_type"], "anki.note_fields_updated")
        self.assertEqual(
            audit_logger.events[0]["context"].actor_user_id,
            123,
        )
        self.assertEqual(audit_logger.events[0]["details"]["field_names"], ["Audio", "Meaning"])

    def test_add_notes_rejects_preexisting_note_key_without_making_it_undoable(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
            lookup_deck_name="Chinese::Legacy",
        )
        repository = _repository(profile, client)
        payload = repository.build_add_note_payload(
            {"Key": "stable-key", "Traditional": "\u6e2c\u8a66"},
            ["anki_builder"],
        )

        repository.add_notes([payload])

        with self.assertRaisesRegex(AnkiConflictError, "stable identity already exists"):
            _repository(
                profile,
                client,
                operation_id="different-operation",
            ).add_notes([payload])

        add_calls = [call for call in client.calls if call[0] == "add_notes"]
        self.assertEqual(len(add_calls), 1)
        second_baseline = [
            params
            for action, params in client.calls
            if action == "findNotes"
        ][-1]
        self.assertIn('deck:"Chinese::Profile 1"', second_baseline["query"])
        self.assertIn('Key:"re:^stable\\-key$"', second_baseline["query"])
        self.assertNotIn(
            "build_note_index",
            [action for action, _params in client.calls],
        )
        self.assertNotIn("delete_notes", [action for action, _params in client.calls])

    def test_can_add_notes_delegates_sanitized_payload_without_identity_queries(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)
        payload = repository.build_add_note_payload(
            {"Key": "stable-key", "Traditional": "\u6e2c\u8a66"},
            [],
        )
        client.can_add_results = [False]

        can_add = repository.can_add_notes([payload])

        self.assertEqual(can_add, [False])
        self.assertEqual(
            [action for action, _params in client.calls],
            ["can_add_notes"],
        )

    def test_add_notes_strips_legacy_operation_tags_from_new_payloads(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)
        payload = repository.build_add_note_payload(
            {"Key": "stable-key", "Traditional": "\u6e2c\u8a66"},
            [
                "anki_builder",
                "anki_builder_op_" + "a" * 64,
                "anki_builder_op_user-label",
            ],
        )

        self.assertEqual(repository.add_notes([payload]), [100])

        add_call = next(call for call in client.calls if call[0] == "add_notes")
        self.assertEqual(
            add_call[1]["notes"][0]["tags"],
            ["anki_builder", "anki_builder_op_user-label"],
        )

    def test_add_notes_rejects_missing_note_key(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)
        payload = repository.build_add_note_payload({"Traditional": "\u6e2c\u8a66"}, [])

        with self.assertRaisesRegex(ValueError, "missing required identity field"):
            repository.add_notes([payload])

        self.assertNotIn("add_notes", [action for action, _params in client.calls])

    def test_add_notes_rejects_duplicate_note_keys_in_one_batch(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)
        payload = repository.build_add_note_payload(
            {"Key": "stable-key", "Traditional": "\u6e2c\u8a66"},
            ["anki_builder"],
        )

        with self.assertRaisesRegex(AnkiConflictError, "duplicate payloads"):
            repository.add_notes([payload, payload])

        self.assertNotIn("add_notes", [action for action, _params in client.calls])

    def test_add_notes_rejects_conflicting_payloads_for_one_note_key(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)
        first = repository.build_add_note_payload(
            {"Key": "stable-key", "Traditional": "first"},
            [],
        )
        second = repository.build_add_note_payload(
            {"Key": "stable-key", "Traditional": "second"},
            [],
        )

        with self.assertRaisesRegex(AnkiConflictError, "conflicting payloads"):
            repository.add_notes([first, second])

        self.assertNotIn("add_notes", [action for action, _params in client.calls])

    def test_add_notes_rejects_existing_note_key(self) -> None:
        client = FakeClient()
        client.note_fields_by_id = {
            100: {"Key": "stable-key"},
            101: {"Key": "stable-key"},
        }
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)
        payload = repository.build_add_note_payload({"Key": "stable-key"}, [])

        with self.assertRaisesRegex(AnkiConflictError, "multiple existing Anki notes"):
            repository.add_notes([payload])

        self.assertNotIn("add_notes", [action for action, _params in client.calls])

    def test_add_notes_uses_escaped_targeted_query_for_special_note_keys(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)
        payload = repository.build_add_note_payload(
            {"Key": 'special:*_:&<>"\\key'},
            [],
        )

        self.assertEqual(repository.add_notes([payload]), [100])
        find_queries = [
            params["query"]
            for action, params in client.calls
            if action == "findNotes"
        ]
        self.assertEqual(len(find_queries), 1)
        self.assertIn('Key:"re:^special', find_queries[0])
        self.assertIn("\\*", find_queries[0])
        self.assertIn("_:", find_queries[0])
        self.assertEqual(
            [action for action, _params in client.calls].count("build_note_index"),
            0,
        )

    def test_add_notes_recovers_only_a_note_created_by_an_ambiguous_write(self) -> None:
        client = FakeClient()
        client.add_notes_error_after_write = _anki_connect_error(retryable=True)
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        audit_logger = FakeAuditLogger()
        repository = _repository(profile, client, audit_logger)
        payload = repository.build_add_note_payload({"Key": "stable-key"}, [])

        self.assertEqual(repository.add_notes([payload]), [100])
        self.assertEqual(
            [action for action, _params in client.calls].count("findNotes"),
            2,
        )
        self.assertTrue(
            audit_logger.events[-1]["details"]["recovered_after_ambiguous_write"]
        )

    def test_add_notes_reraises_ambiguous_failure_when_no_note_was_created(self) -> None:
        client = FakeClient()
        error = _anki_connect_error(retryable=True)
        client.add_notes_error_before_write = error
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)
        payload = repository.build_add_note_payload({"Key": "stable-key"}, [])

        with self.assertRaises(AnkiConnectError) as raised:
            repository.add_notes([payload])

        self.assertIs(raised.exception, error)
        self.assertEqual(
            [action for action, _params in client.calls].count("findNotes"),
            2,
        )

    def test_add_notes_reports_partial_ambiguous_write_without_retrying_add(self) -> None:
        client = FakeClient()
        client.add_notes_error_after_write = _anki_connect_error(retryable=True)
        client.add_notes_commit_count_before_error = 1
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)
        first = repository.build_add_note_payload({"Key": "first"}, [])
        second = repository.build_add_note_payload({"Key": "second"}, [])

        self.assertEqual(repository.add_notes([first, second]), [100, None])
        self.assertEqual(
            [action for action, _params in client.calls].count("add_notes"),
            1,
        )

    def test_remove_legacy_operation_tags_preserves_user_tags(self) -> None:
        client = FakeClient()
        client.note_fields_by_id = {
            100: {"Key": "first"},
            101: {"Key": "second"},
            102: {"Key": "other-target"},
        }
        client.note_tags_by_id = {
            100: ["anki_builder", _legacy_operation_tag("a")],
            101: [_legacy_operation_tag("b"), "favorite", "anki_builder_op_keep-me"],
            102: [_legacy_operation_tag("c")],
        }
        client.deck_name_by_note_id[102] = "Chinese::Profile 1::Other Target"
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        audit_logger = FakeAuditLogger()
        repository = _repository(profile, client, audit_logger)

        result = repository.remove_legacy_operation_tags()

        self.assertEqual(result.notes_changed, 2)
        self.assertEqual(result.tags_removed, 2)
        self.assertEqual(client.note_tags_by_id[100], ["anki_builder"])
        self.assertEqual(
            client.note_tags_by_id[101],
            ["favorite", "anki_builder_op_keep-me"],
        )
        self.assertEqual(client.note_tags_by_id[102], [_legacy_operation_tag("c")])
        self.assertEqual(
            [call for call in client.calls if call[0] == "remove_tags"],
            [
                (
                    "remove_tags",
                    {
                        "note_ids": [100, 101],
                        "tags": [_legacy_operation_tag("a"), _legacy_operation_tag("b")],
                    },
                )
            ],
        )
        self.assertEqual(
            audit_logger.events[-1]["event_type"],
            "anki.legacy_operation_tags_removed",
        )

    def test_remove_legacy_operation_tags_uses_bounded_batches(self) -> None:
        client = FakeClient()
        client.note_fields_by_id = {
            note_id: {"Key": f"key-{note_id}"} for note_id in range(1, 102)
        }
        client.note_tags_by_id = {
            note_id: [_legacy_operation_tag(f"{note_id:x}"[-1])]
            for note_id in range(1, 102)
        }
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)

        result = repository.remove_legacy_operation_tags()

        self.assertEqual(result.notes_changed, 101)
        self.assertEqual(result.tags_removed, 101)
        remove_calls = [call for call in client.calls if call[0] == "remove_tags"]
        self.assertEqual([len(call[1]["note_ids"]) for call in remove_calls], [100, 1])

    def test_remove_legacy_operation_tags_exposes_partial_batch_failure(self) -> None:
        client = FakeClient()
        client.note_fields_by_id = {
            note_id: {"Key": f"key-{note_id}"} for note_id in range(1, 102)
        }
        client.note_tags_by_id = {
            note_id: [_legacy_operation_tag(f"{note_id:x}"[-1])]
            for note_id in range(1, 102)
        }
        client.fail_remove_tags_call = 2
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)

        with self.assertRaisesRegex(RuntimeError, "removeTags failed"):
            repository.remove_legacy_operation_tags()

        self.assertEqual(client.note_tags_by_id[1], [])
        self.assertEqual(client.note_tags_by_id[100], [])
        self.assertEqual(client.note_tags_by_id[101], [_legacy_operation_tag("5")])

    def test_revision_guard_rejects_stale_note_update(self) -> None:
        client = FakeClient()
        client.note_fields_by_id[42] = {"Meaning": "first"}
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)
        revision = repository.note_revision(42)
        client.note_fields_by_id[42]["Meaning"] = "changed elsewhere"

        with self.assertRaisesRegex(AnkiConflictError, "changed after this edit"):
            repository.update_note_fields_if_revision(
                42,
                {"Meaning": "stale write"},
                expected_revision=revision,
            )

        self.assertEqual(client.note_fields_by_id[42]["Meaning"], "changed elsewhere")

    def test_revision_guard_returns_revision_after_update(self) -> None:
        client = FakeClient()
        client.note_fields_by_id[42] = {"Meaning": "first"}
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)
        revision = repository.note_revision(42)

        updated_revision = repository.update_note_fields_if_revision(
            42,
            {"Meaning": "second"},
            expected_revision=revision,
        )

        self.assertNotEqual(updated_revision, revision)
        self.assertEqual(repository.note_revision(42), updated_revision)

    def test_replace_tags_requires_revision_and_restores_exact_set(self) -> None:
        client = FakeClient()
        client.note_fields_by_id[42] = {"Meaning": "first"}
        client.note_tags_by_id[42] = ["old", "shared"]
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        repository = _repository(profile, client)
        revision = repository.note_revision(42)

        updated = repository.replace_tags_if_revision(
            42,
            ("shared", "new"),
            expected_revision=revision,
        )

        self.assertEqual(set(client.note_tags_by_id[42]), {"shared", "new"})
        self.assertEqual(repository.note_revision(42), updated)
        with self.assertRaisesRegex(AnkiConflictError, "changed after this edit"):
            repository.replace_tags_if_revision(
                42,
                ("stale",),
                expected_revision=revision,
            )

    def test_change_deck_targets_profile_deck(self) -> None:
        client = FakeClient()
        profile = StudyProfile(
            profile_id="p1",
            display_name="Profile 1",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile 1",
            model_name="Chinese Model",
        )
        audit_logger = FakeAuditLogger()
        repository = _repository(profile, client, audit_logger)

        repository.change_deck([10, 11])

        self.assertEqual(
            client.calls,
            [("change_deck", {"card_ids": [10, 11], "deck_name": "Chinese::Profile 1"})],
        )
        self.assertEqual(audit_logger.events[0]["event_type"], "anki.deck_changed")
        self.assertEqual(audit_logger.events[0]["details"]["card_ids"], [10, 11])
        self.assertEqual(audit_logger.events[0]["details"]["deck_name"], "Chinese::Profile 1")


if __name__ == "__main__":
    unittest.main()
