"""Tests for AnkiConnect facade helpers."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from anki_builder_app.deck_content.models import MediaAsset
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpResponse
from anki_builder_app.libs.anki_connect import DEFAULT_REQUIRED_MODEL_FIELDS, escape_anki_query_value
from anki_builder_app.libs.anki_connect.client import (
    AnkiConnectClient,
    AnkiConnectError,
    AnkiConnectSettings,
    MediaStoreRecoveryRequiredError,
)
from anki_builder_app.libs.anki_connect.media import MAX_SYNCABLE_MEDIA_BYTES


class RecordingAnkiConnectClient(AnkiConnectClient):
    """Anki client that records facade invocations without HTTP."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict | None]] = []
        self.media_by_filename: dict[str, bytes] = {"word.mp3": b"mp3"}

    def invoke(self, action: str, params: dict | None = None):
        self.calls.append((action, params))
        if action == "findNotes":
            return [101]
        if action == "notesInfo":
            return [
                {
                    "noteId": 101,
                    "cards": [201],
                    "fields": {"CustomKey": {"value": "note-key-1"}},
                }
            ]
        if action == "retrieveMediaFile":
            content = self.media_by_filename.get(str((params or {}).get("filename")))
            return (
                base64.b64encode(content).decode("ascii")
                if content is not None
                else False
            )
        if action == "getMediaFilesNames":
            pattern = str((params or {}).get("pattern") or "")
            return [name for name in self.media_by_filename if name == pattern]
        if action == "storeMediaFile":
            values = params or {}
            filename = str(values["filename"])
            content = base64.b64decode(str(values["data"]), validate=True)
            existing = self.media_by_filename.get(filename)
            if (
                existing is not None
                and existing != content
                and values.get("deleteExisting") is False
            ):
                return f"{filename}_renamed"
            self.media_by_filename[filename] = content
            return filename
        if action == "cardsInfo":
            return [{"cardId": card_id, "reps": 2} for card_id in (params or {}).get("cards", [])]
        if action == "ankiBuilderSetNewCardDueValues":
            return {"updated_count": len(params["updates"])}
        if action == "multi":
            results: list[object] = []
            for nested in (params or {}).get("actions", []):
                nested_action = nested["action"]
                nested_params = nested["params"]
                if nested_action == "retrieveMediaFile":
                    content = self.media_by_filename.get(nested_params["filename"])
                    results.append(
                        False
                        if content is None
                        else base64.b64encode(content).decode("ascii")
                    )
                elif nested_action == "getMediaFilesNames":
                    pattern = nested_params["pattern"]
                    results.append(
                        [
                            name
                            for name in self.media_by_filename
                            if name == pattern
                        ]
                    )
                elif nested_action == "storeMediaFile":
                    filename = nested_params["filename"]
                    content = base64.b64decode(
                        nested_params["data"], validate=True
                    )
                    self.media_by_filename[filename] = content
                    results.append(filename)
                else:
                    results.append([True])
            return results
        return None


class EmptyAnkiConnectClient(RecordingAnkiConnectClient):
    """Anki client that has no notes for the requested query."""

    def invoke(self, action: str, params: dict | None = None):
        self.calls.append((action, params))
        if action == "findNotes":
            return []
        return super().invoke(action, params)


class WindowsLikeRecordingAnkiConnectClient(RecordingAnkiConnectClient):
    """Resolve media names and reads case-insensitively like Windows."""

    def invoke(self, action: str, params: dict | None = None):
        if action in {"getMediaFilesNames", "retrieveMediaFile"}:
            self.calls.append((action, params))
            parameter = "pattern" if action == "getMediaFilesNames" else "filename"
            requested = str((params or {}).get(parameter) or "")
            actual = next(
                (
                    name
                    for name in self.media_by_filename
                    if name.casefold() == requested.casefold()
                ),
                None,
            )
            if action == "getMediaFilesNames":
                return [] if actual is None else [actual]
            content = None if actual is None else self.media_by_filename[actual]
            return (
                False
                if content is None
                else base64.b64encode(content).decode("ascii")
            )
        return super().invoke(action, params)


class SuspensionRecordingClient(RecordingAnkiConnectClient):
    """Return exact state for suspension facade tests."""

    def __init__(self) -> None:
        super().__init__()
        self.suspended: set[int] = set()

    def invoke(self, action: str, params: dict | None = None):
        self.calls.append((action, params))
        cards = list((params or {}).get("cards", []))
        if action == "suspend":
            self.suspended.update(cards)
            return True
        if action == "unsuspend":
            self.suspended.difference_update(cards)
            return True
        if action == "areSuspended":
            return [card_id in self.suspended for card_id in cards]
        return None


class CollectionSizedAnkiConnectClient(RecordingAnkiConnectClient):
    """Anki client returning every requested note for batch-boundary tests."""

    def __init__(self, note_ids: list[int]) -> None:
        super().__init__()
        self.note_ids = note_ids

    def invoke(self, action: str, params: dict | None = None):
        self.calls.append((action, params))
        if action == "findNotes":
            return list(self.note_ids)
        if action == "notesInfo":
            return [
                {
                    "noteId": note_id,
                    "cards": [note_id + 10_000],
                    "fields": {"CustomKey": {"value": f"key-{note_id}"}},
                }
                for note_id in (params or {}).get("notes", [])
            ]
        if action == "cardsInfo":
            return [
                {"cardId": card_id, "reps": 0}
                for card_id in (params or {}).get("cards", [])
            ]
        return None


def _response(
    payload: object = None,
    *,
    invalid_json: bool = False,
) -> ExternalHttpResponse:
    return ExternalHttpResponse(
        status_code=200,
        body=b"not json" if invalid_json else json.dumps(payload).encode("utf-8"),
        encoding="utf-8",
        headers=(),
    )


class FakeHttpClient:
    """Record typed AnkiConnect HTTP requests without network access."""

    def __init__(self, response: ExternalHttpResponse | Exception) -> None:
        self.response = response
        self.requests: list[object] = []

    def execute(self, request):
        self.requests.append(request)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class SequencedHttpClient:
    """Return or raise one configured response per request."""

    def __init__(self, responses: list[ExternalHttpResponse | Exception]) -> None:
        self.responses = responses
        self.requests: list[object] = []

    def execute(self, request):
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class AnkiFacadeTests(unittest.TestCase):
    """Verify Anki facade helper behavior that does not require AnkiConnect."""

    def test_escape_anki_query_value_escapes_quotes_and_backslashes(self) -> None:
        self.assertEqual(
            escape_anki_query_value(r'a\b"c'),
            r'a\\b\"c',
        )

    def test_default_required_fields_has_19_fields(self) -> None:
        self.assertEqual(len(DEFAULT_REQUIRED_MODEL_FIELDS), 19)
        self.assertIn("SentenceAudio", DEFAULT_REQUIRED_MODEL_FIELDS)

    def test_build_note_index_scopes_find_notes_by_deck_and_model(self) -> None:
        client = RecordingAnkiConnectClient()

        index = client.build_note_index(
            deck_name='Chinese::Discord "Additions"',
            model_name='Chinese JSON Vocab+++',
            note_key_field="CustomKey",
        )

        self.assertEqual(index["note-key-1"].note_id, 101)
        self.assertEqual(index["note-key-1"].card_ids, [201])
        self.assertEqual(
            client.calls[0],
            (
                "findNotes",
                {
                    "query": 'deck:"Chinese::Discord \\"Additions\\"" '
                    'note:"Chinese JSON Vocab+++"'
                },
            ),
        )

    def test_build_note_index_skips_notes_info_when_no_notes_match(self) -> None:
        client = EmptyAnkiConnectClient()

        index = client.build_note_index(
            deck_name="Chinese::Discord Additions",
            model_name="Chinese JSON Vocab+++",
            note_key_field="CustomKey",
        )

        self.assertEqual(index, {})
        self.assertEqual([action for action, _params in client.calls], ["findNotes"])

    def test_build_note_index_rejects_duplicate_stable_note_keys(self) -> None:
        client = RecordingAnkiConnectClient()

        def invoke(action: str, params: dict | None = None):
            if action == "findNotes":
                return [101, 102]
            if action == "notesInfo":
                return [
                    {
                        "noteId": note_id,
                        "cards": [note_id + 100],
                        "fields": {"CustomKey": {"value": "duplicate-key"}},
                    }
                    for note_id in (params or {})["notes"]
                ]
            raise AssertionError(action)

        with (
            mock.patch.object(client, "invoke", side_effect=invoke),
            self.assertRaisesRegex(
                AnkiConnectError,
                "duplicate CustomKey value 'duplicate-key' on note ids 101 and 102",
            ) as raised,
        ):
            client.build_note_index("Chinese", "Model", "CustomKey")

        self.assertEqual(raised.exception.kind, ExternalCallFailureKind.INVALID_RESPONSE)

    def test_schedule_helpers_wrap_notes_and_cards_info(self) -> None:
        client = RecordingAnkiConnectClient()

        card_ids = client.note_card_ids(101)
        cards_info = client.cards_info(card_ids)

        self.assertEqual(card_ids, [201])
        self.assertEqual(cards_info, [{"cardId": 201, "reps": 2}])
        self.assertEqual(
            client.calls[-2:],
            [
                ("notesInfo", {"notes": [101]}),
                ("cardsInfo", {"cards": [201]}),
            ],
        )

    def test_ensure_note_cards_pins_identity_and_returns_verified_ids(self) -> None:
        client = RecordingAnkiConnectClient()
        client.invoke = mock.Mock(
            return_value={
                "note_id": 101,
                "card_ids": [201, 202],
                "created": True,
            }
        )

        card_ids = client.ensure_note_cards(
            101,
            expected_model_name="Chinese Model",
            note_key_field="CustomKey",
            expected_note_key="note-key-1",
        )

        self.assertEqual(card_ids, [201, 202])
        client.invoke.assert_called_once_with(
            "ankiBuilderEnsureNoteCards",
            {
                "noteId": 101,
                "expectedModelName": "Chinese Model",
                "noteKeyField": "CustomKey",
                "expectedNoteKey": "note-key-1",
            },
        )

    def test_ensure_note_cards_rejects_unverifiable_response_ids(self) -> None:
        cases = (
            (None, "expected an object result"),
            ({"note_id": True, "card_ids": [201]}, "different note id"),
            ({"note_id": 102, "card_ids": [201]}, "different note id"),
            ({"note_id": 101, "card_ids": []}, "at least one card id"),
            ({"note_id": 101, "card_ids": [0]}, "positive card ids"),
            ({"note_id": 101, "card_ids": [True]}, "integer values"),
            ({"note_id": 101, "card_ids": [201, 201]}, "unique card ids"),
        )
        for result, expected in cases:
            with self.subTest(result=result):
                client = RecordingAnkiConnectClient()
                client.invoke = mock.Mock(return_value=result)

                with self.assertRaisesRegex(AnkiConnectError, expected) as raised:
                    client.ensure_note_cards(
                        101,
                        expected_model_name="Chinese Model",
                        note_key_field="CustomKey",
                        expected_note_key="note-key-1",
                    )

                self.assertEqual(
                    raised.exception.kind,
                    ExternalCallFailureKind.INVALID_RESPONSE,
                )

    def test_notes_info_batches_collection_sized_reads_in_order(self) -> None:
        note_ids = list(range(1, 602))
        client = CollectionSizedAnkiConnectClient(note_ids)

        rows = client.notes_info(note_ids)

        self.assertEqual([row["noteId"] for row in rows], note_ids)
        calls = [params for action, params in client.calls if action == "notesInfo"]
        self.assertEqual([len((params or {})["notes"]) for params in calls], [250, 250, 101])

    def test_cards_info_batches_collection_sized_reads_in_order(self) -> None:
        card_ids = list(range(10_001, 10_602))
        client = CollectionSizedAnkiConnectClient([])

        rows = client.cards_info(card_ids)

        self.assertEqual([row["cardId"] for row in rows], card_ids)
        calls = [params for action, params in client.calls if action == "cardsInfo"]
        self.assertEqual([len((params or {})["cards"]) for params in calls], [250, 250, 101])

    def test_empty_info_reads_do_not_invoke_anki_connect(self) -> None:
        client = CollectionSizedAnkiConnectClient([])

        self.assertEqual(client.notes_info([]), [])
        self.assertEqual(client.cards_info([]), [])
        self.assertEqual(client.calls, [])

    def test_build_note_index_batches_collection_sized_note_info(self) -> None:
        note_ids = list(range(1, 602))
        client = CollectionSizedAnkiConnectClient(note_ids)

        index = client.build_note_index("Chinese", "Model", "CustomKey")

        self.assertEqual(len(index), 601)
        self.assertEqual(index["key-601"].card_ids, [10_601])
        calls = [params for action, params in client.calls if action == "notesInfo"]
        self.assertEqual([len((params or {})["notes"]) for params in calls], [250, 250, 101])

    def test_invoke_posts_ankiconnect_payload_and_returns_result(self) -> None:
        http_client = FakeHttpClient(_response({"result": {"ok": True}, "error": None}))
        client = AnkiConnectClient(
            AnkiConnectSettings("http://anki.example", 60),
            http_client,
        )

        result = client.invoke("version", {"extra": 1})

        self.assertEqual(result, {"ok": True})
        request = http_client.requests[0]
        self.assertEqual(request.provider_id, "anki_connect")
        self.assertEqual(request.operation, "version")
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url, "http://anki.example")
        self.assertEqual(request.timeout_seconds, 60)
        self.assertEqual(
            request.json_body,
            {"action": "version", "version": 5, "params": {"extra": 1}},
        )
        self.assertEqual(
            request.headers,
            {
                "Content-Type": "application/json",
                "Connection": "close",
            },
        )

    def test_invoke_preserves_typed_transport_failure(self) -> None:
        transport_error = ExternalCallError(
            provider_id="anki_connect",
            operation="version",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="AnkiConnect unavailable",
            retryable=True,
            status_code=503,
        )
        http_client = FakeHttpClient(transport_error)
        client = AnkiConnectClient(
            AnkiConnectSettings("http://anki.example", 60),
            http_client,
        )

        with (
            mock.patch(
                "anki_builder_app.libs.anki_connect.client.time.sleep"
            ) as sleep,
            self.assertRaises(AnkiConnectError) as raised,
        ):
            client.invoke("version")

        self.assertEqual(raised.exception.operation, "version")
        self.assertEqual(raised.exception.kind, ExternalCallFailureKind.UNAVAILABLE)
        self.assertTrue(raised.exception.retryable)
        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(len(http_client.requests), 3)
        self.assertEqual(sleep.call_count, 2)

    def test_invoke_retries_retryable_read(self) -> None:
        transport_error = ExternalCallError(
            provider_id="anki_connect",
            operation="notesInfo",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="connection reset",
            retryable=True,
        )
        http_client = SequencedHttpClient(
            [
                transport_error,
                _response({"result": [], "error": None}),
            ]
        )
        client = AnkiConnectClient(
            AnkiConnectSettings("http://anki.example", 60),
            http_client,
        )

        with mock.patch(
            "anki_builder_app.libs.anki_connect.client.time.sleep"
        ) as sleep:
            result = client.invoke("notesInfo", {"notes": [1]})

        self.assertEqual(result, [])
        self.assertEqual(len(http_client.requests), 2)
        sleep.assert_called_once_with(0.1)

    def test_invoke_never_retries_raw_media_write(self) -> None:
        transport_error = ExternalCallError(
            provider_id="anki_connect",
            operation="storeMediaFile",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="connection reset",
            retryable=True,
        )
        http_client = SequencedHttpClient(
            [
                transport_error,
                _response({"result": "audio.mp3", "error": None}),
            ]
        )
        client = AnkiConnectClient(
            AnkiConnectSettings("http://anki.example", 60),
            http_client,
        )

        with (
            mock.patch(
                "anki_builder_app.libs.anki_connect.client.time.sleep"
            ) as sleep,
            self.assertRaises(AnkiConnectError),
        ):
            client.invoke(
                "storeMediaFile",
                {
                    "filename": "audio.mp3",
                    "data": "YXVkaW8=",
                    "deleteExisting": False,
                },
            )

        self.assertEqual(len(http_client.requests), 1)
        sleep.assert_not_called()

    def test_invoke_retries_idempotent_remove_tags_after_lost_response(self) -> None:
        transport_error = ExternalCallError(
            provider_id="anki_connect",
            operation="removeTags",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="connection reset after commit",
            retryable=True,
        )
        http_client = SequencedHttpClient(
            [
                transport_error,
                _response({"result": None, "error": None}),
            ]
        )
        client = AnkiConnectClient(
            AnkiConnectSettings("http://anki.example", 60),
            http_client,
        )

        with mock.patch(
            "anki_builder_app.libs.anki_connect.client.time.sleep"
        ) as sleep:
            client.remove_tags([101], ["anki_builder_op_" + "a" * 64])

        self.assertEqual(len(http_client.requests), 2)
        sleep.assert_called_once_with(0.1)

    def test_ensure_note_cards_retries_after_a_lost_response(self) -> None:
        transport_error = ExternalCallError(
            provider_id="anki_connect",
            operation="ankiBuilderEnsureNoteCards",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="connection reset after card generation",
            retryable=True,
        )
        http_client = SequencedHttpClient(
            [
                transport_error,
                _response(
                    {
                        "result": {
                            "note_id": 101,
                            "card_ids": [201],
                            "created": False,
                        },
                        "error": None,
                    }
                ),
            ]
        )
        client = AnkiConnectClient(
            AnkiConnectSettings("http://anki.example", 60),
            http_client,
        )

        with mock.patch(
            "anki_builder_app.libs.anki_connect.client.time.sleep"
        ) as sleep:
            card_ids = client.ensure_note_cards(
                101,
                expected_model_name="Chinese Model",
                note_key_field="CustomKey",
                expected_note_key="note-key-1",
            )

        self.assertEqual(card_ids, [201])
        self.assertEqual(len(http_client.requests), 2)
        self.assertTrue(
            all(
                request.json_body["action"] == "ankiBuilderEnsureNoteCards"
                for request in http_client.requests
            )
        )
        sleep.assert_called_once_with(0.1)

    def test_invoke_retries_multi_containing_only_due_assignments(self) -> None:
        transport_error = ExternalCallError(
            provider_id="anki_connect",
            operation="multi",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="connection reset",
            retryable=True,
        )
        http_client = SequencedHttpClient(
            [
                transport_error,
                _response({"result": [[True]], "error": None}),
            ]
        )
        client = AnkiConnectClient(
            AnkiConnectSettings("http://anki.example", 60),
            http_client,
        )
        params = {
            "actions": [
                {
                    "action": "setSpecificValueOfCard",
                    "params": {
                        "card": 1,
                        "keys": ["due"],
                        "newValues": [10],
                    },
                }
            ]
        }

        with mock.patch(
            "anki_builder_app.libs.anki_connect.client.time.sleep"
        ) as sleep:
            result = client.invoke("multi", params)

        self.assertEqual(result, [[True]])
        self.assertEqual(len(http_client.requests), 2)
        sleep.assert_called_once_with(0.1)

    def test_invoke_retries_multi_containing_only_media_reads(self) -> None:
        transport_error = ExternalCallError(
            provider_id="anki_connect",
            operation="multi",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="connection reset",
            retryable=True,
        )
        http_client = SequencedHttpClient(
            [
                transport_error,
                _response({"result": [False], "error": None}),
            ]
        )
        client = AnkiConnectClient(
            AnkiConnectSettings("http://anki.example", 60),
            http_client,
        )
        params = {
            "actions": [
                {
                    "action": "retrieveMediaFile",
                    "params": {"filename": "audio.mp3"},
                }
            ]
        }

        with mock.patch(
            "anki_builder_app.libs.anki_connect.client.time.sleep"
        ) as sleep:
            result = client.invoke("multi", params)

        self.assertEqual(result, [False])
        self.assertEqual(len(http_client.requests), 2)
        sleep.assert_called_once_with(0.1)

    def test_invoke_never_retries_non_replay_safe_action(self) -> None:
        transport_error = ExternalCallError(
            provider_id="anki_connect",
            operation="addNotes",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="connection reset",
            retryable=True,
        )
        http_client = SequencedHttpClient(
            [
                transport_error,
                _response({"result": [1], "error": None}),
            ]
        )
        client = AnkiConnectClient(
            AnkiConnectSettings("http://anki.example", 60),
            http_client,
        )

        with (
            mock.patch(
                "anki_builder_app.libs.anki_connect.client.time.sleep"
            ) as sleep,
            self.assertRaises(AnkiConnectError),
        ):
            client.invoke("addNotes", {"notes": []})

        self.assertEqual(len(http_client.requests), 1)
        sleep.assert_not_called()

    def test_invoke_never_retries_mixed_multi_action(self) -> None:
        transport_error = ExternalCallError(
            provider_id="anki_connect",
            operation="multi",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="connection reset",
            retryable=True,
        )
        http_client = SequencedHttpClient(
            [
                transport_error,
                _response({"result": [[1]], "error": None}),
            ]
        )
        client = AnkiConnectClient(
            AnkiConnectSettings("http://anki.example", 60),
            http_client,
        )
        params = {
            "actions": [
                {
                    "action": "setSpecificValueOfCard",
                    "params": {"card": 1, "keys": ["due"], "newValues": [10]},
                },
                {"action": "addNotes", "params": {"notes": []}},
            ]
        }

        with (
            mock.patch(
                "anki_builder_app.libs.anki_connect.client.time.sleep"
            ) as sleep,
            self.assertRaises(AnkiConnectError),
        ):
            client.invoke("multi", params)

        self.assertEqual(len(http_client.requests), 1)
        sleep.assert_not_called()

    def test_invoke_never_retries_multi_media_write(self) -> None:
        transport_error = ExternalCallError(
            provider_id="anki_connect",
            operation="multi",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="connection reset",
            retryable=True,
        )
        http_client = SequencedHttpClient(
            [
                transport_error,
                _response({"result": ["audio.mp3"], "error": None}),
            ]
        )
        client = AnkiConnectClient(
            AnkiConnectSettings("http://anki.example", 60),
            http_client,
        )
        params = {
            "actions": [
                {
                    "action": "storeMediaFile",
                    "params": {
                        "filename": "audio.mp3",
                        "data": "YXVkaW8=",
                        "deleteExisting": False,
                    },
                }
            ]
        }

        with (
            mock.patch(
                "anki_builder_app.libs.anki_connect.client.time.sleep"
            ) as sleep,
            self.assertRaises(AnkiConnectError),
        ):
            client.invoke("multi", params)

        self.assertEqual(len(http_client.requests), 1)
        sleep.assert_not_called()

    def test_invoke_does_not_retry_read_past_caller_deadline(self) -> None:
        transport_error = ExternalCallError(
            provider_id="anki_connect",
            operation="retrieveMediaFile",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="connection reset",
            retryable=True,
        )
        http_client = SequencedHttpClient(
            [
                transport_error,
                _response({"result": None, "error": None}),
            ]
        )
        client = AnkiConnectClient(
            AnkiConnectSettings("http://anki.example", 60),
            http_client,
        )

        with (
            mock.patch(
                "anki_builder_app.libs.anki_connect.client.time.monotonic",
                return_value=10.0,
            ),
            mock.patch(
                "anki_builder_app.libs.anki_connect.client.time.sleep"
            ) as sleep,
            self.assertRaises(AnkiConnectError),
        ):
            client.invoke("retrieveMediaFile", deadline_monotonic=10.05)

        self.assertEqual(len(http_client.requests), 1)
        sleep.assert_not_called()

    def test_invoke_forwards_timeout_override_and_caller_deadline(self) -> None:
        http_client = FakeHttpClient(_response({"result": None, "error": None}))
        client = AnkiConnectClient(
            AnkiConnectSettings("http://anki.example", 60),
            http_client,
        )

        client.invoke(
            "sync",
            timeout_seconds=12.5,
            deadline_monotonic=123.0,
        )

        request = http_client.requests[0]
        self.assertEqual(request.timeout_seconds, 12.5)
        self.assertEqual(request.deadline_monotonic, 123.0)

    def test_invoke_rejects_malformed_and_rejected_responses(self) -> None:
        cases = [
            (
                FakeHttpClient(_response(invalid_json=True)),
                "non-JSON",
                ExternalCallFailureKind.INVALID_RESPONSE,
            ),
            (
                FakeHttpClient(_response(["not", "an", "object"])),
                "invalid response envelope",
                ExternalCallFailureKind.INVALID_RESPONSE,
            ),
            (
                FakeHttpClient(_response({"result": None})),
                "invalid response envelope",
                ExternalCallFailureKind.INVALID_RESPONSE,
            ),
            (
                FakeHttpClient(_response({"result": None, "error": False})),
                "invalid response envelope",
                ExternalCallFailureKind.INVALID_RESPONSE,
            ),
            (
                FakeHttpClient(_response({"result": None, "error": "bad action"})),
                "bad action",
                ExternalCallFailureKind.REJECTED,
            ),
        ]
        for http_client, expected, kind in cases:
            with self.subTest(expected=expected, kind=kind):
                client = AnkiConnectClient(
                    AnkiConnectSettings("http://anki.example", 60),
                    http_client,
                )
                with self.assertRaisesRegex(AnkiConnectError, expected) as raised:
                    client.invoke("version")
                self.assertEqual(raised.exception.kind, kind)
                self.assertFalse(raised.exception.retryable)

    def test_settings_and_actions_are_validated(self) -> None:
        for url, timeout in (
            ("", 60),
            ("anki.local", 60),
            ("ftp://anki.local", 60),
            ("http://anki.example", 0),
            ("http://anki.example", float("inf")),
        ):
            with self.subTest(url=url, timeout=timeout), self.assertRaises(ValueError):
                AnkiConnectSettings(url, timeout)

        settings = AnkiConnectSettings("  http://anki.example:8765/path  ", 12)
        self.assertEqual(settings.url, "http://anki.example:8765/path")
        self.assertEqual(settings.timeout_seconds, 12.0)

        client = AnkiConnectClient(
            AnkiConnectSettings("http://anki.example", 60),
            FakeHttpClient(_response({"result": None, "error": None})),
        )
        with self.assertRaisesRegex(ValueError, "action"):
            client.invoke(" ")

    def test_ensure_ready_accepts_available_deck_model_and_fields(self) -> None:
        client = RecordingAnkiConnectClient()
        responses = {
            "version": 6,
            "deckNames": ["Chinese"],
            "modelNames": ["Model"],
            "modelFieldNames": ["Front", "Back"],
        }
        client.invoke = lambda action, params=None: responses[action]  # type: ignore[method-assign]

        client.ensure_ready("Chinese", "Model", ["Front", "Back"])

    def test_ensure_ready_reports_unavailable_dependencies(self) -> None:
        scenarios = [
            ({"version": 4}, "API v5 required"),
            ({"version": 6, "deckNames": []}, "deck not found"),
            ({"version": 6, "deckNames": ["Chinese"], "modelNames": []}, "note type not found"),
            (
                {
                    "version": 6,
                    "deckNames": ["Chinese"],
                    "modelNames": ["Model"],
                    "modelFieldNames": ["Front"],
                },
                "missing required fields: Back",
            ),
        ]
        for responses, expected in scenarios:
            with self.subTest(expected=expected):
                client = RecordingAnkiConnectClient()

                def fake_invoke(
                    action,
                    params=None,
                    responses=responses,
                ):
                    return responses.get(action, [])

                client.invoke = fake_invoke  # type: ignore[method-assign]
                with self.assertRaisesRegex(AnkiConnectError, expected):
                    client.ensure_ready("Chinese", "Model", ["Front", "Back"])

    def test_store_media_path_encodes_file_and_rejects_missing_file(self) -> None:
        client = RecordingAnkiConnectClient()
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "audio.mp3"
            path.write_bytes(b"sound")

            receipt = client.store_media_path(path, filename="custom.mp3")

            self.assertEqual(
                client.calls,
                [
                    ("getMediaFilesNames", {"pattern": "custom.mp3"}),
                    (
                        "storeMediaFile",
                        {
                            "filename": "custom.mp3",
                            "data": "c291bmQ=",
                            "deleteExisting": False,
                        },
                    ),
                    ("retrieveMediaFile", {"filename": "custom.mp3"}),
                ],
            )
            self.assertTrue(receipt.absent_at_preflight)
            self.assertEqual(receipt.filename, "custom.mp3")
            self.assertEqual(receipt.size, 5)
            with self.assertRaisesRegex(AnkiConnectError, "media file does not exist"):
                client.store_media_path(Path(temp_dir) / "missing.mp3")

    def test_store_media_path_rejects_oversized_sparse_file_without_io(self) -> None:
        client = RecordingAnkiConnectClient()
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "oversized.mp4"
            with path.open("wb") as handle:
                handle.truncate(MAX_SYNCABLE_MEDIA_BYTES + 1)

            with self.assertRaisesRegex(AnkiConnectError, "100 MiB inclusive"):
                client.store_media_path(path)

        self.assertEqual(client.calls, [])

    def test_store_media_file_uses_asset_path_and_filename(self) -> None:
        client = RecordingAnkiConnectClient()
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "image.png"
            path.write_bytes(b"image")

            receipt = client.store_media_file(
                MediaAsset(filename="asset.png", path=path)
            )

        self.assertEqual(
            client.calls,
            [
                ("getMediaFilesNames", {"pattern": "asset.png"}),
                (
                    "storeMediaFile",
                    {
                        "filename": "asset.png",
                        "data": "aW1hZ2U=",
                        "deleteExisting": False,
                    },
                ),
                ("retrieveMediaFile", {"filename": "asset.png"}),
            ],
        )
        self.assertTrue(receipt.absent_at_preflight)

    def test_store_media_is_idempotent_only_for_identical_content(self) -> None:
        client = RecordingAnkiConnectClient()
        client.media_by_filename["same.mp3"] = b"same"

        receipt = client.store_media_bytes("same.mp3", b"same")

        self.assertFalse(receipt.absent_at_preflight)
        self.assertEqual(
            client.calls,
            [
                ("getMediaFilesNames", {"pattern": "same.mp3"}),
                ("retrieveMediaFile", {"filename": "same.mp3"}),
            ],
        )

        client.calls.clear()
        with self.assertRaisesRegex(AnkiConnectError, "refusing to overwrite"):
            client.store_media_bytes("same.mp3", b"different")
        self.assertEqual(
            client.calls,
            [
                ("getMediaFilesNames", {"pattern": "same.mp3"}),
                ("retrieveMediaFile", {"filename": "same.mp3"}),
            ],
        )
        self.assertEqual(client.media_by_filename["same.mp3"], b"same")

    def test_store_media_rejects_unsafe_or_non_normalized_names_without_io(self) -> None:
        invalid_names = (
            "",
            ".",
            "..",
            "../audio.mp3",
            r"folder\audio.mp3",
            "audio.mp3.",
            "bad?.mp3",
            "bad[media].mp3",
            "bad^media.mp3",
            "line\nbreak.mp3",
            "con.mp3",
            "thumbs.db",
            "non\N{NO-BREAK SPACE}breaking.mp3",
            "cafe\u0301.mp3",
            f"{'a' * 121}.mp3",
        )
        for filename in invalid_names:
            with self.subTest(filename=filename):
                client = RecordingAnkiConnectClient()
                with self.assertRaisesRegex(
                    AnkiConnectError,
                    "unsafe|filename",
                ):
                    client.store_media_bytes(filename, b"audio")
                self.assertEqual(client.calls, [])

    def test_store_media_rejects_casefold_batch_collision_without_io(self) -> None:
        client = RecordingAnkiConnectClient()

        with self.assertRaisesRegex(AnkiConnectError, "case-insensitive collision"):
            client.store_media_batch(
                [("Audio.MP3", b"first"), ("audio.mp3", b"second")]
            )

        self.assertEqual(client.calls, [])

    def test_store_media_rejects_empty_content_without_io(self) -> None:
        client = RecordingAnkiConnectClient()

        with self.assertRaisesRegex(AnkiConnectError, "between 1 byte and 100 MiB"):
            client.store_media_bytes("audio.mp3", b"")

        self.assertEqual(client.calls, [])

    def test_store_media_batch_finds_every_collision_before_writing(self) -> None:
        client = RecordingAnkiConnectClient()
        client.media_by_filename["existing.mp3"] = b"old"

        with self.assertRaisesRegex(AnkiConnectError, "refusing to overwrite"):
            client.store_media_batch(
                [("new.mp3", b"new"), ("existing.mp3", b"different")]
            )

        self.assertNotIn("new.mp3", client.media_by_filename)
        self.assertEqual(
            [action for action, _params in client.calls],
            ["multi", "retrieveMediaFile"],
        )

    def test_store_media_batch_uses_non_overwriting_writes_and_verifies_all(self) -> None:
        client = RecordingAnkiConnectClient()

        receipts = client.store_media_batch(
            [("first.mp3", b"first"), ("second.mp3", b"second")]
        )

        self.assertEqual(
            [receipt.filename for receipt in receipts],
            ["first.mp3", "second.mp3"],
        )
        self.assertTrue(all(receipt.absent_at_preflight for receipt in receipts))
        self.assertEqual(
            [action for action, _params in client.calls],
            ["multi", "multi", "retrieveMediaFile", "retrieveMediaFile"],
        )
        store_actions = client.calls[1][1]["actions"]  # type: ignore[index]
        self.assertTrue(
            all(
                action["params"]["deleteExisting"] is False
                for action in store_actions
            )
        )
        self.assertEqual(client.media_by_filename["first.mp3"], b"first")
        self.assertEqual(client.media_by_filename["second.mp3"], b"second")

    def test_store_media_batch_retrieves_existing_files_individually(self) -> None:
        client = RecordingAnkiConnectClient()
        client.media_by_filename.update(
            {"first.mp3": b"first", "second.mp3": b"second"}
        )

        receipts = client.store_media_batch(
            [("first.mp3", b"first"), ("second.mp3", b"second")]
        )

        self.assertFalse(any(receipt.absent_at_preflight for receipt in receipts))
        self.assertEqual(
            [action for action, _params in client.calls],
            ["multi", "retrieveMediaFile", "retrieveMediaFile"],
        )
        name_actions = client.calls[0][1]["actions"]  # type: ignore[index]
        self.assertTrue(
            all(action["action"] == "getMediaFilesNames" for action in name_actions)
        )

    def test_store_media_batch_honors_exact_request_byte_budget(self) -> None:
        payloads = [("first.mp3", b"first"), ("second.mp3", b"second")]
        actions = [
            {
                "action": "storeMediaFile",
                "params": {
                    "filename": filename,
                    "data": base64.b64encode(content).decode("ascii"),
                    "deleteExisting": False,
                },
            }
            for filename, content in payloads
        ]
        exact_request_bytes = len(
            json.dumps(
                {
                    "action": "multi",
                    "version": 5,
                    "params": {"actions": actions},
                }
            ).encode("utf-8")
        )

        at_limit = RecordingAnkiConnectClient()
        with mock.patch(
            "anki_builder_app.libs.anki_connect.client."
            "MEDIA_STORE_BATCH_MAX_REQUEST_BYTES",
            exact_request_bytes,
        ):
            at_limit.store_media_batch(payloads)

        at_limit_write = at_limit.calls[1]
        self.assertEqual(at_limit_write[0], "multi")
        self.assertEqual(
            [
                action["params"]["filename"]
                for action in at_limit_write[1]["actions"]  # type: ignore[index]
            ],
            ["first.mp3", "second.mp3"],
        )

        over_limit = RecordingAnkiConnectClient()
        with mock.patch(
            "anki_builder_app.libs.anki_connect.client."
            "MEDIA_STORE_BATCH_MAX_REQUEST_BYTES",
            exact_request_bytes - 1,
        ):
            over_limit.store_media_batch(payloads)

        self.assertEqual(
            [
                params["filename"]
                for action, params in over_limit.calls
                if action == "storeMediaFile" and params is not None
            ],
            ["first.mp3", "second.mp3"],
        )

    def test_store_media_allows_one_valid_item_above_multi_request_budget(self) -> None:
        client = RecordingAnkiConnectClient()

        with mock.patch(
            "anki_builder_app.libs.anki_connect.client."
            "MEDIA_STORE_BATCH_MAX_REQUEST_BYTES",
            1,
        ):
            receipt = client.store_media_bytes("large.mp3", b"valid payload")

        self.assertTrue(receipt.absent_at_preflight)
        self.assertEqual(
            [action for action, _params in client.calls],
            ["getMediaFilesNames", "storeMediaFile", "retrieveMediaFile"],
        )

    def test_store_media_receipt_reports_preflight_state_during_identical_race(
        self,
    ) -> None:
        client = RecordingAnkiConnectClient()
        original_invoke = client.invoke

        def invoke(action: str, params: dict | None = None):
            if action == "storeMediaFile":
                client.calls.append((action, params))
                values = params or {}
                filename = str(values["filename"])
                client.media_by_filename[filename] = base64.b64decode(
                    str(values["data"]), validate=True
                )
                return filename
            return original_invoke(action, params)

        client.invoke = invoke  # type: ignore[method-assign]

        receipt = client.store_media_bytes("audio.mp3", b"audio")

        self.assertTrue(receipt.absent_at_preflight)
        self.assertEqual(client.media_by_filename["audio.mp3"], b"audio")

    def test_store_media_rejects_windows_casefold_collision_before_reading(
        self,
    ) -> None:
        client = WindowsLikeRecordingAnkiConnectClient()
        client.media_by_filename["audio.mp3"] = b"audio"

        with self.assertRaisesRegex(
            AnkiConnectError,
            "case-insensitive Anki media collision",
        ) as raised:
            client.store_media_bytes("Audio.mp3", b"audio")

        self.assertEqual(raised.exception.kind, ExternalCallFailureKind.REJECTED)
        self.assertEqual(
            client.calls,
            [("getMediaFilesNames", {"pattern": "Audio.mp3"})],
        )
        self.assertNotIn("storeMediaFile", [action for action, _params in client.calls])

    def test_store_media_rejects_invalid_exact_name_evidence_without_writing(
        self,
    ) -> None:
        invalid_results = (
            "audio.mp3",
            ["audio.mp3", "audio.mp3"],
            ["unrelated.mp3"],
        )
        for result in invalid_results:
            with self.subTest(result=result):
                client = RecordingAnkiConnectClient()
                original_invoke = client.invoke

                def invoke(
                    action: str,
                    params: dict | None = None,
                    result: object = result,
                    client: RecordingAnkiConnectClient = client,
                    original_invoke=original_invoke,
                ):
                    if action == "getMediaFilesNames":
                        client.calls.append((action, params))
                        return result
                    return original_invoke(action, params)

                client.invoke = invoke  # type: ignore[method-assign]

                with self.assertRaisesRegex(
                    AnkiConnectError,
                    "invalid media-name collision evidence|unrelated media filename",
                ):
                    client.store_media_bytes("audio.mp3", b"audio")

                self.assertNotIn(
                    "storeMediaFile",
                    [action for action, _params in client.calls],
                )

    def test_store_media_rejects_renamed_result_without_cleanup(self) -> None:
        client = RecordingAnkiConnectClient()
        original_invoke = client.invoke

        def invoke(action: str, params: dict | None = None):
            if action == "storeMediaFile":
                client.calls.append((action, params))
                client.media_by_filename["audio_1.mp3"] = b"audio"
                return "audio_1.mp3"
            return original_invoke(action, params)

        client.invoke = invoke  # type: ignore[method-assign]

        with self.assertRaisesRegex(
            MediaStoreRecoveryRequiredError,
            "renamed or invalid",
        ) as raised:
            client.store_media_bytes("audio.mp3", b"audio")

        self.assertEqual(raised.exception.outcomes[0].status, "orphaned_rename")
        self.assertEqual(
            raised.exception.outcomes[0].returned_filename,
            "audio_1.mp3",
        )
        self.assertFalse(raised.exception.safe_to_retry)
        self.assertNotIn("deleteMediaFile", [action for action, _params in client.calls])

    def test_store_media_batch_reports_partial_and_orphaned_outcomes(self) -> None:
        client = RecordingAnkiConnectClient()
        original_invoke = client.invoke
        orphan_name = "second-orphan.mp3"

        def invoke(action: str, params: dict | None = None):
            actions = (params or {}).get("actions", [])
            if action == "multi" and actions and all(
                nested["action"] == "storeMediaFile" for nested in actions
            ):
                client.calls.append((action, params))
                first_params = actions[0]["params"]
                second_params = actions[1]["params"]
                client.media_by_filename[first_params["filename"]] = base64.b64decode(
                    first_params["data"], validate=True
                )
                client.media_by_filename[orphan_name] = base64.b64decode(
                    second_params["data"], validate=True
                )
                return [first_params["filename"], orphan_name]
            return original_invoke(action, params)

        client.invoke = invoke  # type: ignore[method-assign]
        payloads = [("first.mp3", b"first"), ("second.mp3", b"second")]

        with self.assertRaises(
            MediaStoreRecoveryRequiredError
        ) as raised:
            client.store_media_batch(payloads)

        self.assertEqual(
            [outcome.status for outcome in raised.exception.outcomes],
            ["verified", "orphaned_rename"],
        )
        self.assertEqual(
            raised.exception.outcomes[1].returned_filename,
            orphan_name,
        )
        self.assertEqual(client.media_by_filename[orphan_name], b"second")
        self.assertNotIn("second.mp3", client.media_by_filename)
        self.assertFalse(raised.exception.safe_to_retry)
        self.assertNotIn("deleteMediaFile", [action for action, _params in client.calls])

        client.invoke = original_invoke  # type: ignore[method-assign]
        receipts = client.store_media_batch(payloads)
        self.assertEqual(
            [receipt.absent_at_preflight for receipt in receipts],
            [False, True],
        )
        self.assertEqual(client.media_by_filename["second.mp3"], b"second")
        self.assertEqual(client.media_by_filename[orphan_name], b"second")

    def test_store_media_reconciles_lost_response_without_replaying_write(self) -> None:
        client = RecordingAnkiConnectClient()
        original_invoke = client.invoke
        store_attempts = 0

        def invoke(action: str, params: dict | None = None):
            nonlocal store_attempts
            if action == "storeMediaFile":
                store_attempts += 1
                client.calls.append((action, params))
                values = params or {}
                client.media_by_filename[str(values["filename"])] = base64.b64decode(
                    str(values["data"]), validate=True
                )
                raise ExternalCallError(
                    provider_id="anki_runtime_gateway",
                    operation="storeMediaFile",
                    kind=ExternalCallFailureKind.UNAVAILABLE,
                    message="response lost after commit",
                    retryable=True,
                )
            return original_invoke(action, params)

        client.invoke = invoke  # type: ignore[method-assign]

        receipt = client.store_media_bytes("audio.mp3", b"audio")

        self.assertTrue(receipt.absent_at_preflight)
        self.assertEqual(store_attempts, 1)
        self.assertEqual(
            [action for action, _params in client.calls],
            ["getMediaFilesNames", "storeMediaFile", "retrieveMediaFile"],
        )

    def test_store_media_lost_renamed_response_requires_manual_recovery(self) -> None:
        client = RecordingAnkiConnectClient()
        original_invoke = client.invoke
        orphan_name = "audio_1.mp3"
        store_attempts = 0

        def invoke(action: str, params: dict | None = None):
            nonlocal store_attempts
            if action == "storeMediaFile":
                store_attempts += 1
                client.calls.append((action, params))
                values = params or {}
                client.media_by_filename[orphan_name] = base64.b64decode(
                    str(values["data"]), validate=True
                )
                raise ExternalCallError(
                    provider_id="anki_runtime_gateway",
                    operation="storeMediaFile",
                    kind=ExternalCallFailureKind.UNAVAILABLE,
                    message="renamed response lost after commit",
                    retryable=True,
                )
            return original_invoke(action, params)

        client.invoke = invoke  # type: ignore[method-assign]

        with self.assertRaises(
            MediaStoreRecoveryRequiredError
        ) as raised:
            client.store_media_bytes("audio.mp3", b"audio")

        self.assertEqual(raised.exception.outcomes[0].status, "unknown")
        self.assertIsNone(raised.exception.outcomes[0].returned_filename)
        self.assertFalse(raised.exception.safe_to_retry)
        self.assertEqual(store_attempts, 1)
        self.assertNotIn("audio.mp3", client.media_by_filename)
        self.assertEqual(client.media_by_filename[orphan_name], b"audio")
        self.assertNotIn("deleteMediaFile", [action for action, _params in client.calls])

    def test_store_media_rejects_corrupt_post_write_content(self) -> None:
        client = RecordingAnkiConnectClient()
        original_invoke = client.invoke
        retrieve_count = 0

        def invoke(action: str, params: dict | None = None):
            nonlocal retrieve_count
            if action == "retrieveMediaFile":
                retrieve_count += 1
                if retrieve_count == 1:
                    client.calls.append((action, params))
                    return base64.b64encode(b"corrupt").decode("ascii")
            return original_invoke(action, params)

        client.invoke = invoke  # type: ignore[method-assign]

        with self.assertRaisesRegex(AnkiConnectError, "did not match"):
            client.store_media_bytes("audio.mp3", b"audio")

    def test_store_media_data_rejects_invalid_base64_before_reading_anki(self) -> None:
        client = RecordingAnkiConnectClient()

        with self.assertRaisesRegex(AnkiConnectError, "invalid base64"):
            client.store_media_data("image.png", "not-base64!")

        self.assertEqual(client.calls, [])

    def test_retrieve_media_file_decodes_base64_payload(self) -> None:
        client = RecordingAnkiConnectClient()

        data = client.retrieve_media_file("word.mp3")

        self.assertEqual(data, b"mp3")
        self.assertEqual(
            client.calls,
            [("retrieveMediaFile", {"filename": "word.mp3"})],
        )

    def test_retrieve_media_file_handles_missing_and_invalid_results(self) -> None:
        client = RecordingAnkiConnectClient()
        client.invoke = lambda action, params=None: False  # type: ignore[method-assign]
        self.assertIsNone(client.retrieve_media_file("missing.mp3"))

        for result in (123, "not-base64!"):
            with self.subTest(result=result):
                client.invoke = lambda action, params=None, value=result: value  # type: ignore[method-assign]
                with self.assertRaises(AnkiConnectError) as raised:
                    client.retrieve_media_file("invalid.mp3")
                self.assertEqual(
                    raised.exception.kind,
                    ExternalCallFailureKind.INVALID_RESPONSE,
                )

    def test_list_result_helpers_reject_malformed_provider_data(self) -> None:
        client = RecordingAnkiConnectClient()
        cases = (
            ("find_cards", ("is:new",), [1, True]),
            ("note_card_ids", (101,), [{"cards": [1, "bad"]}]),
            ("cards_info", ([1],), ["not-an-object"]),
        )
        for method_name, arguments, result in cases:
            with self.subTest(method=method_name):
                client.invoke = lambda action, params=None, value=result: value  # type: ignore[method-assign]
                with self.assertRaises(AnkiConnectError) as raised:
                    getattr(client, method_name)(*arguments)
                self.assertEqual(
                    raised.exception.kind,
                    ExternalCallFailureKind.INVALID_RESPONSE,
                )

    def test_note_mutation_helpers_clean_inputs_and_skip_empty_work(self) -> None:
        client = RecordingAnkiConnectClient()

        client.update_note_fields(10, {"Front": "value"})
        client.add_tags(10, [" source::discord ", "", "  ", "pos::noun"])
        client.add_tags(10, [" "])
        client.remove_tags([10, 10, -1, True], [" old::tag ", "", "old::tag"])
        client.remove_tags([], ["old::tag"])
        client.change_deck([], "Chinese")
        client.change_deck([1, 2], "Chinese")

        self.assertEqual(
            client.calls,
            [
                ("updateNoteFields", {"note": {"id": 10, "fields": {"Front": "value"}}}),
                ("addTags", {"notes": [10], "tags": "source::discord pos::noun"}),
                ("removeTags", {"notes": [10], "tags": "old::tag"}),
                ("changeDeck", {"cards": [1, 2], "deck": "Chinese"}),
            ],
        )

    def test_bulk_note_helpers_validate_result_types_and_counts(self) -> None:
        client = RecordingAnkiConnectClient()
        responses = {
            "canAddNotes": [True, False],
            "addNotes": [101, None],
        }
        client.invoke = lambda action, params=None: responses[action]  # type: ignore[method-assign]

        self.assertEqual(client.can_add_notes([]), [])
        self.assertEqual(client.add_notes([]), [])
        notes = [{"fields": {}}, {"fields": {}}]
        self.assertEqual(client.can_add_notes(notes), [True, False])
        self.assertEqual(client.add_notes(notes), [101, None])

        for action, malformed in (
            ("canAddNotes", [True, 1]),
            ("canAddNotes", [True]),
            ("addNotes", [101, "bad"]),
            ("addNotes", [0, None]),
            ("addNotes", [-1, None]),
            ("addNotes", [101, 101]),
            ("addNotes", [101]),
        ):
            with self.subTest(action=action, malformed=malformed):
                client.invoke = lambda _action, params=None, value=malformed: value  # type: ignore[method-assign]
                with self.assertRaises(AnkiConnectError) as raised:
                    getattr(client, "can_add_notes" if action == "canAddNotes" else "add_notes")(notes)
                self.assertEqual(
                    raised.exception.kind,
                    ExternalCallFailureKind.INVALID_RESPONSE,
                )

    def test_set_card_due_values_batches_protected_due_updates(self) -> None:
        client = RecordingAnkiConnectClient()
        self.assertEqual(client.set_card_due_values({}), 0)
        self.assertEqual(client.set_card_due_values({5: 20, 6: 21}), 2)
        self.assertEqual(
            client.calls,
            [("ankiBuilderSetNewCardDueValues", {
                "updates": [{"card": 5, "due": 20}, {"card": 6, "due": 21}],
            })],
        )
        client.calls.clear()
        updates = {i: i + 7 for i in range(1, 1696)}
        self.assertEqual(client.set_card_due_values(updates), 1695)
        self.assertEqual([len(params["updates"]) for _, params in client.calls], [500, 500, 500, 195])
        self.assertTrue(all(action == "ankiBuilderSetNewCardDueValues" for action, _ in client.calls))
        self.assertEqual(
            {item["card"]: item["due"] for _, params in client.calls for item in params["updates"]},
            updates,
        )

    def test_set_card_due_values_rejects_malformed_bulk_responses(self) -> None:
        client = RecordingAnkiConnectClient()
        for result in (
            None, [], [True], {}, {"updated_count": True}, {"updated_count": "1"},
            {"updated_count": 0}, {"updated_count": 2}, {"updated_count": 1, "extra": 0},
        ):
            with self.subTest(result=result):
                client.invoke = lambda action, params=None, value=result: value  # type: ignore[method-assign]
                with self.assertRaises(AnkiConnectError) as raised:
                    client.set_card_due_values({5: 20})
                self.assertEqual(
                    raised.exception.kind,
                    ExternalCallFailureKind.INVALID_RESPONSE,
                )

    def test_due_input_validation_happens_before_first_batch(self) -> None:
        client = RecordingAnkiConnectClient()
        for updates, size in (
            ({1: 2}, 0), ({1: 2}, 501), ({1: 2}, True),
            ({True: 2}, 500), ({0: 2}, 500), ({2**63: 2}, 500),
            ({1: True}, 500), ({1: 2**31}, 500), ({1: -(2**31) - 1}, 500),
            ({**{i: i for i in range(1, 502)}, 502: "invalid"}, 500),
        ):
            with self.subTest(updates_count=len(updates), size=size):
                with self.assertRaises(ValueError):
                    client.set_card_due_values(updates, batch_size=size)
                self.assertEqual(client.calls, [])

    def test_later_bulk_failure_stops_without_replay_or_per_card_fallback(self) -> None:
        transport_failure = ExternalCallError(
            provider_id="anki_connect", operation="ankiBuilderSetNewCardDueValues",
            kind=ExternalCallFailureKind.TIMEOUT, message="lost response", retryable=True,
        )
        for failure in (
            transport_failure,
            _response({"result": None, "error": "rejected"}),
            _response({"result": {"updated_count": 0}, "error": None}),
        ):
            with self.subTest(failure=type(failure).__name__):
                http = SequencedHttpClient([
                    _response({"result": {"updated_count": 500}, "error": None}), failure,
                ])
                client = AnkiConnectClient(AnkiConnectSettings("http://synthetic-anki", 10), http)
                with self.assertRaises(AnkiConnectError):
                    client.set_card_due_values({i: i for i in range(1, 1696)})
                self.assertEqual(len(http.requests), 2)
                self.assertTrue(all(
                    request.json_body["action"] == "ankiBuilderSetNewCardDueValues"
                    for request in http.requests
                ))

    def test_sync_full_invokes_sync(self) -> None:
        client = RecordingAnkiConnectClient()

        client.sync_full()

        self.assertEqual(client.calls, [("sync", None)])

    def test_delete_notes_deduplicates_positive_ids(self) -> None:
        client = RecordingAnkiConnectClient()

        client.delete_notes([101, 0, 101, -1, 102])

        self.assertEqual(
            client.calls,
            [("deleteNotes", {"notes": [101, 102]})],
        )

    def test_suspend_and_unsuspend_require_exact_verified_states(self) -> None:
        client = SuspensionRecordingClient()

        self.assertEqual(client.suspend_cards([10, 10, 0, 20]), 2)
        self.assertEqual(client.are_cards_suspended([10, 20]), {10: True, 20: True})
        self.assertEqual(client.unsuspend_cards([20, 20]), 1)
        self.assertEqual(client.are_cards_suspended([10, 20]), {10: True, 20: False})
        self.assertEqual(
            client.calls,
            [
                ("areSuspended", {"cards": [10, 20]}),
                ("suspend", {"cards": [10, 20]}),
                ("areSuspended", {"cards": [10, 20]}),
                ("areSuspended", {"cards": [10, 20]}),
                ("areSuspended", {"cards": [20]}),
                ("unsuspend", {"cards": [20]}),
                ("areSuspended", {"cards": [20]}),
                ("areSuspended", {"cards": [10, 20]}),
            ],
        )

    def test_suspension_acknowledgements_require_exact_state_readback(self) -> None:
        for action, acknowledgement in (
            ("suspend", True), ("suspend", False),
            ("unsuspend", True), ("unsuspend", False), ("unsuspend", None),
        ):
            with self.subTest(action=action, acknowledgement=acknowledgement):
                desired = action == "suspend"
                http = SequencedHttpClient([
                    _response({"result": [not desired, not desired], "error": None}),
                    _response({"result": acknowledgement, "error": None}),
                    _response({"result": [desired, desired], "error": None}),
                ])
                client = AnkiConnectClient(AnkiConnectSettings("http://synthetic-anki", 10), http)
                method = client.suspend_cards if desired else client.unsuspend_cards
                self.assertEqual(method([10, 20]), 2)
                self.assertEqual([request.json_body["action"] for request in http.requests],
                                 ["areSuspended", action, "areSuspended"])

    def test_suspension_skips_already_correct_cards_and_writes_only_needed_ids(self) -> None:
        for action in ("suspend", "unsuspend"):
            desired = action == "suspend"
            for initial in ([desired, desired], [desired, not desired]):
                with self.subTest(action=action, initial=initial):
                    responses = [_response({"result": initial, "error": None})]
                    if initial[1] != desired:
                        responses.extend([
                            _response({"result": True, "error": None}),
                            _response({"result": [desired, desired], "error": None}),
                        ])
                    http = SequencedHttpClient(responses)
                    client = AnkiConnectClient(AnkiConnectSettings("http://synthetic-anki", 10), http)
                    method = client.suspend_cards if desired else client.unsuspend_cards
                    self.assertEqual(method([10, 10, 0, 20]), 2)
                    writes = [r for r in http.requests if r.json_body["action"] == action]
                    self.assertEqual([r.json_body["params"] for r in writes],
                                     [] if initial[1] == desired else [{"cards": [20]}])

    def test_partial_or_malformed_suspension_results_cannot_report_success(self) -> None:
        for action, acknowledgement, after in (
            ("suspend", None, [True, True]), ("suspend", 1, [True, True]),
            ("unsuspend", "true", [False, False]), ("unsuspend", [], [False, False]),
            ("suspend", True, [True, False]), ("unsuspend", None, [False, True]),
            ("unsuspend", None, [False]), ("unsuspend", None, [False, None]),
        ):
            with self.subTest(action=action, acknowledgement=acknowledgement, after=after):
                desired = action == "suspend"
                http = SequencedHttpClient([
                    _response({"result": [not desired, not desired], "error": None}),
                    _response({"result": acknowledgement, "error": None}),
                    _response({"result": after, "error": None}),
                ])
                client = AnkiConnectClient(AnkiConnectSettings("http://synthetic-anki", 10), http)
                method = client.suspend_cards if desired else client.unsuspend_cards
                with self.assertRaises(AnkiConnectError) as raised:
                    method([10, 20])
                self.assertEqual(raised.exception.kind, ExternalCallFailureKind.INVALID_RESPONSE)
                self.assertEqual(sum(r.json_body["action"] == action for r in http.requests), 1)

    def test_ambiguous_suspension_write_is_not_replayed(self) -> None:
        for action in ("suspend", "unsuspend"):
            with self.subTest(action=action):
                failure = ExternalCallError(
                    provider_id="anki_connect", operation=action,
                    kind=ExternalCallFailureKind.TIMEOUT, message="lost response", retryable=True,
                )
                http = SequencedHttpClient([
                    _response({"result": [action != "suspend"], "error": None}), failure,
                ])
                client = AnkiConnectClient(AnkiConnectSettings("http://synthetic-anki", 10), http)
                method = client.suspend_cards if action == "suspend" else client.unsuspend_cards
                with self.assertRaises(AnkiConnectError):
                    method([10])
                self.assertEqual([r.json_body["action"] for r in http.requests], ["areSuspended", action])

    def test_suspension_rejects_non_boolean_confirmation_and_state(self) -> None:
        client = RecordingAnkiConnectClient()
        client.invoke = lambda action, params=None: 1  # type: ignore[method-assign]
        with self.assertRaises(AnkiConnectError):
            client.suspend_cards([10])

        client.invoke = lambda action, params=None: [1]  # type: ignore[method-assign]
        with self.assertRaises(AnkiConnectError):
            client.are_cards_suspended([10])


if __name__ == "__main__":
    unittest.main()
