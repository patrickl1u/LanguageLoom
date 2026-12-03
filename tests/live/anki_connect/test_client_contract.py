"""Contract tests for the production client against disposable headless Anki."""

from __future__ import annotations

import base64
from contextlib import contextmanager
from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
import uuid
from collections.abc import Callable
from typing import Protocol
from unittest import mock

import requests

from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.audio_refresh.runtime import GatewayAudioRefreshRuntime
from anki_builder_app.deck_content.note_types import (
    default_anki_note_type_registry,
)
from anki_builder_app.deck_content.templates import (
    CardTemplateRegistry,
    ChineseVocabTemplate,
)
from anki_builder_app.deck_content.models import CreatedNoteReceipt
from anki_builder_app.deck_content.mutation_results import MutationIdentity
from anki_builder_app.deck_content.positioning import (
    CardPositionTarget,
    FrequencyLookupResult,
    NewCardPositioningService,
    WordFrequencyLookupRepository,
)
from anki_builder_app.deck_content.workflows.add_card_undo import (
    AddCardUndoWorkflow,
    build_add_undo_receipt,
)
from anki_builder_app.external.calls import ExternalCallFailureKind
from anki_builder_app.external.requests_http import RequestsHttpClient
from anki_builder_app.libs.anki_connect import (
    AnkiConnectClient,
    AnkiConnectError,
    AnkiConnectSettings,
    AnkiNoteRepository,
    escape_anki_query_value,
)
from anki_builder_app.libs.anki_connect.revision import note_revision_from_info
from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.study_profiles.models import StudyProfile
from tests.helpers.audio_refresh import refresh_fixture
from tests.helpers.mutation_results import ImmediateMutationSyncCoordinator

LIVE_URL_ENV = "ANKI_CONNECT_LIVE_URL"
REQUIRED_ENV = "ANKI_BUILDER_REQUIRE_LIVE_ANKI_CONNECT"
STABLE_PROBE_COUNT = 3
AMBIGUOUS_ADD_MAX_ATTEMPTS = 2


class _ProbeClient(Protocol):
    def invoke(self, action: str) -> object: ...


class _ContractNoteClient(Protocol):
    def invoke(
        self,
        action: str,
        params: dict[str, object] | None = None,
    ) -> object: ...

    def add_notes(self, notes: list[dict[str, object]]) -> list[int | None]: ...


class _DisposableClientSessions:
    """Borrow only this contract's existing client; never switch its profile."""

    def __init__(self, client):
        self.client = _DisposableSyncPort(client)

    @contextmanager
    def open_session(self, _operation):
        yield self.client


class _DisposableSyncPort:
    """Keep real note/media I/O while replacing the external AnkiWeb sync port."""

    def __init__(self, client):
        self.client = client
        self.sync_calls = 0

    def sync_full(self):
        self.sync_calls += 1

    def invoke(self, action, *args, **kwargs):
        if "sync" in action.lower() or "profile" in action.lower():
            raise AssertionError("the direct live contract must not contact AnkiWeb or switch profiles")
        return self.client.invoke(action, *args, **kwargs)

    def __getattr__(self, name):
        if "sync" in name.lower() or "profile" in name.lower():
            raise AssertionError("unexpected external synchronization in the live contract")
        return getattr(self.client, name)


class _SequencedProbeClient:
    """Deterministic client used to exercise startup behavior without Anki."""

    def __init__(self, responses: list[object]) -> None:
        self.responses = responses
        self.actions: list[str] = []

    def invoke(
        self,
        action: str,
    ) -> object:
        self.actions.append(action)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class StableStartupProbeTests(unittest.TestCase):
    def test_contract_client_does_not_reuse_probe_session(self) -> None:
        probe_session = mock.Mock(spec=requests.Session)
        contract_session = mock.Mock(spec=requests.Session)
        probe_client = mock.Mock(spec=AnkiConnectClient)
        contract_client = mock.Mock(spec=AnkiConnectClient)

        with (
            mock.patch.object(
                requests,
                "Session",
                side_effect=[probe_session, contract_session],
            ),
            mock.patch(
                f"{__name__}.AnkiConnectClient",
                side_effect=[probe_client, contract_client],
            ),
            mock.patch(f"{__name__}._wait_for_stable_anki_connect") as wait,
        ):
            session, client = _open_ready_anki_connect_client(
                url="http://anki:8765",
                startup_timeout=30.0,
            )

        self.assertIs(session, contract_session)
        self.assertIs(client, contract_client)
        probe_session.close.assert_called_once_with()
        contract_session.close.assert_not_called()
        self.assertIs(wait.call_args.kwargs["client"], probe_client)

    def test_requires_repeated_collection_backed_successes(self) -> None:
        client = _SequencedProbeClient(
            [
                6,
                ConnectionResetError("Anki collection is still opening"),
                6,
                [],
                [],
                6,
                ["Default"],
                ["Basic"],
                6,
                ["Default"],
                ["Basic"],
            ]
        )
        clock_values = iter([0.0, 0.0, 1.0, 2.0])
        sleeps: list[float] = []

        version = _wait_for_stable_anki_connect(
            client=client,
            url="http://anki:8765",
            startup_timeout=10.0,
            monotonic=lambda: next(clock_values),
            sleep=sleeps.append,
            stable_probe_count=3,
        )

        self.assertEqual(version, 6)
        self.assertEqual(
            client.actions,
            [
                "version",
                "deckNames",
                "version",
                "deckNames",
                "modelNames",
                "version",
                "deckNames",
                "modelNames",
                "version",
                "deckNames",
                "modelNames",
            ],
        )
        self.assertEqual(sleeps, [1.0, 1.0, 1.0])

    def test_reports_last_transient_failure_after_timeout(self) -> None:
        client = _SequencedProbeClient(
            [ConnectionError("not listening"), ConnectionResetError("reset")]
        )
        clock_values = iter([0.0, 0.0, 1.0])

        with (
            mock.patch.dict(os.environ, {REQUIRED_ENV: "true"}),
            self.assertRaisesRegex(
                AssertionError,
                "AnkiConnect is unavailable.*reset",
            ),
        ):
            _wait_for_stable_anki_connect(
                client=client,
                url="http://anki:8765",
                startup_timeout=1.0,
                monotonic=lambda: next(clock_values),
                sleep=lambda _seconds: None,
                stable_probe_count=3,
            )

    def test_rejects_unsupported_api_version_immediately(self) -> None:
        client = _SequencedProbeClient([4])

        with self.assertRaisesRegex(AssertionError, "API v5 or newer"):
            _wait_for_stable_anki_connect(
                client=client,
                url="http://anki:8765",
                startup_timeout=300.0,
                monotonic=lambda: 0.0,
                sleep=lambda _seconds: None,
                stable_probe_count=3,
            )


class AmbiguousAddNotesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = mock.Mock(spec=AnkiConnectClient)
        self.stabilize = mock.Mock()
        self.note = {"fields": {"NoteKey": "live-key-1"}}

    def test_returns_committed_note_after_transport_response_is_lost(self) -> None:
        self.client.add_notes.side_effect = [_anki_error(retryable=True)]
        self.client.invoke.side_effect = [
            [101],
            [
                {
                    "noteId": 101,
                    "fields": {"NoteKey": {"value": "live-key-1"}},
                }
            ],
        ]

        note_id = _add_contract_note_with_reconciliation(
            client=self.client,
            note=self.note,
            deck_name="Live Deck",
            model_name="Live Model",
            note_key_field="NoteKey",
            note_key="live-key-1",
            stabilize=self.stabilize,
        )

        self.assertEqual(note_id, 101)
        self.client.add_notes.assert_called_once_with([self.note])
        self.stabilize.assert_called_once_with()
        self.client.invoke.assert_has_calls(
            [
                mock.call(
                    "findNotes",
                    {"query": 'deck:"Live Deck" note:"Live Model"'},
                ),
                mock.call("notesInfo", {"notes": [101]}),
            ]
        )

    def test_retries_once_after_proving_first_write_did_not_commit(self) -> None:
        self.client.add_notes.side_effect = [_anki_error(retryable=True), [202]]
        self.client.invoke.return_value = []

        note_id = _add_contract_note_with_reconciliation(
            client=self.client,
            note=self.note,
            deck_name="Live Deck",
            model_name="Live Model",
            note_key_field="NoteKey",
            note_key="live-key-1",
            stabilize=self.stabilize,
        )

        self.assertEqual(note_id, 202)
        self.assertEqual(self.client.add_notes.call_count, 2)
        self.stabilize.assert_called_once_with()

    def test_does_not_adopt_a_different_note_key_during_reconciliation(self) -> None:
        self.client.add_notes.side_effect = [_anki_error(retryable=True), [202]]
        self.client.invoke.side_effect = [
            [101],
            [
                {
                    "noteId": 101,
                    "fields": {"NoteKey": {"value": "another-key"}},
                }
            ],
        ]

        note_id = _add_contract_note_with_reconciliation(
            client=self.client,
            note=self.note,
            deck_name="Live Deck",
            model_name="Live Model",
            note_key_field="NoteKey",
            note_key="live-key-1",
            stabilize=self.stabilize,
        )

        self.assertEqual(note_id, 202)
        self.assertEqual(self.client.add_notes.call_count, 2)

    def test_rejects_multiple_notes_with_the_reconciliation_identity(self) -> None:
        self.client.add_notes.side_effect = [_anki_error(retryable=True)]
        self.client.invoke.side_effect = [
            [101, 102],
            [
                {
                    "noteId": 101,
                    "fields": {"NoteKey": {"value": "live-key-1"}},
                },
                {
                    "noteId": 102,
                    "fields": {"NoteKey": {"value": "live-key-1"}},
                },
            ],
        ]

        with self.assertRaisesRegex(AssertionError, "multiple notes"):
            _add_contract_note_with_reconciliation(
                client=self.client,
                note=self.note,
                deck_name="Live Deck",
                model_name="Live Model",
                note_key_field="NoteKey",
                note_key="live-key-1",
                stabilize=self.stabilize,
            )

        self.client.add_notes.assert_called_once_with([self.note])

    def test_does_not_reconcile_non_retryable_failure(self) -> None:
        failure = _anki_error(retryable=False)
        self.client.add_notes.side_effect = failure

        with self.assertRaises(AnkiConnectError) as raised:
            _add_contract_note_with_reconciliation(
                client=self.client,
                note=self.note,
                deck_name="Live Deck",
                model_name="Live Model",
                note_key_field="NoteKey",
                note_key="live-key-1",
                stabilize=self.stabilize,
            )

        self.assertIs(raised.exception, failure)
        self.stabilize.assert_not_called()
        self.client.invoke.assert_not_called()

    def test_raises_after_second_uncommitted_transport_failure(self) -> None:
        first_failure = _anki_error(retryable=True)
        second_failure = _anki_error(retryable=True)
        self.client.add_notes.side_effect = [first_failure, second_failure]
        self.client.invoke.side_effect = [[], []]

        with self.assertRaises(AnkiConnectError) as raised:
            _add_contract_note_with_reconciliation(
                client=self.client,
                note=self.note,
                deck_name="Live Deck",
                model_name="Live Model",
                note_key_field="NoteKey",
                note_key="live-key-1",
                stabilize=self.stabilize,
            )

        self.assertIs(raised.exception, second_failure)
        self.assertEqual(self.client.add_notes.call_count, 2)
        self.assertEqual(self.stabilize.call_count, 2)


class LiveAnkiConnectContractTests(unittest.TestCase):
    """Exercise mutations only against the explicitly configured disposable Anki."""

    @classmethod
    def setUpClass(cls) -> None:
        url = os.environ.get(LIVE_URL_ENV, "").strip()
        if not url:
            _unavailable(f"{LIVE_URL_ENV} is not configured")

        startup_timeout = _startup_timeout_seconds()
        cls.session, cls.client = _open_ready_anki_connect_client(
            url=url,
            startup_timeout=startup_timeout,
        )
        cls.addClassCleanup(cls.session.close)

        suffix = uuid.uuid4().hex[:12]
        cls.deck_name = f"AnkiBuilder Live {suffix}"
        cls.model_name = f"AnkiBuilder Live Model {suffix}"
        cls.media_name = f"anki_builder_live_{suffix}.txt"
        template = ChineseVocabTemplate()
        cls.fields = template.required_fields
        cls.client.invoke("createDeck", {"deck": cls.deck_name})
        cls.addClassCleanup(cls._cleanup_deck)
        default_anki_note_type_registry().get(template.template_id).ensure_model(
            cls.client,
            model_name=cls.model_name,
            required_fields=cls.fields,
        )
        cls.addClassCleanup(cls._cleanup_media)

    @classmethod
    def _cleanup_deck(cls) -> None:
        try:
            cls.client.invoke(
                "deleteDecks",
                {"decks": [cls.deck_name], "cardsToo": True},
            )
        except Exception:
            pass

    @classmethod
    def _cleanup_media(cls) -> None:
        try:
            cls.client.invoke("deleteMediaFile", {"filename": cls.media_name})
        except Exception:
            pass

    def test_audio_refresh_revision_and_media_commit_preserve_other_note_state(self) -> None:
        suffix = uuid.uuid4().hex[:12]
        deck_name = f"{self.deck_name}::Audio refresh {suffix}"
        self.client.invoke("createDeck", {"deck": deck_name})
        self.addCleanup(
            self.client.invoke,
            "deleteDecks",
            {"decks": [deck_name], "cardsToo": True},
        )
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = refresh_fixture(root / "refresh.sqlite3")
            fixture.profile = replace(
                fixture.profile, deck_name=deck_name, model_name=self.model_name,
            )
            fixture.users.profile_repository().upsert_profile(fixture.profile)
            template = ChineseVocabTemplate()
            gateway = _DisposableClientSessions(self.client)
            runtime = GatewayAudioRefreshRuntime(
                gateway=gateway,
                profiles=fixture.users.profile_repository(),
                settings=fixture.settings,
                templates=CardTemplateRegistry({template.template_id: template}),
                unit_of_work=fixture.users.unit_of_work,
                audit=mock.Mock(spec=AuditEventSink),
                sync_after_write=True,
            )
            note_key = f"audio-refresh-{suffix}"
            payload = self._note_payload(note_key, "original definition")
            payload["deckName"] = deck_name
            payload["fields"].update({
                "Audio": "[sound:old-word.mp3]",
                "SentenceAudio": "[sound:old-sentence.mp3]",
            })
            note_id = _add_contract_note_with_reconciliation(
                client=self.client,
                note=payload,
                deck_name=deck_name,
                model_name=self.model_name,
                note_key_field="NoteKey",
                note_key=note_key,
                stabilize=self._stabilize_after_ambiguous_write,
            )
            self.addCleanup(self.client.delete_notes, [note_id])
            job = fixture.start()
            self.assertEqual(runtime.inventory(job), [note_id])
            stale_note = runtime.read(job, note_id)
            self.client.update_note_fields(
                note_id, {"Definition": "concurrent manual edit"},
            )
            media = tuple(
                root / f"anki_builder_live_refresh_{suffix}_{role}.mp3"
                for role in ("word", "sentence")
            )
            for path in media:
                path.write_bytes(b"ID3synthetic-live-audio:" + path.name.encode())
                self.addCleanup(
                    self.client.invoke, "deleteMediaFile", {"filename": path.name},
                )
            updates = {
                field: f"[sound:{path.name}]"
                for field, path in zip(("Audio", "SentenceAudio"), media, strict=True)
            }
            armed = []
            with self.assertRaises(AnkiConflictError):
                runtime.commit(
                    job, stale_note,
                    updates=updates,
                    media=media,
                    mutation_id=f"live-refresh-stale-{suffix}",
                    before_write=lambda: armed.append("stale"),
                )
            self.assertEqual(armed, [])
            self.assertEqual(gateway.client.sync_calls, 1)
            self.assertIsNone(self.client.retrieve_media_file(media[0].name))
            fresh_note = runtime.read(job, note_id)
            before = self.client.invoke("notesInfo", {"notes": [note_id]})[0]
            cards_before = self.client.cards_info(before["cards"])
            result = runtime.commit(
                job, fresh_note,
                updates=updates,
                media=media,
                mutation_id=f"live-refresh-commit-{suffix}",
                before_write=lambda: armed.append("committed"),
            )
            self.assertEqual(
                (result.commit_state.value, result.sync.state.value),
                ("committed", "pending"),
            )
            self.assertEqual(gateway.client.sync_calls, 2)
            self.assertEqual(armed, ["committed"])
            after = self.client.invoke("notesInfo", {"notes": [note_id]})[0]
            changed = {
                name for name, value in after["fields"].items()
                if value["value"] != before["fields"][name]["value"]
            }
            self.assertEqual(changed, {"Audio", "SentenceAudio"})
            self.assertEqual(
                after["fields"]["Definition"]["value"], "concurrent manual edit",
            )
            self.assertEqual(after["cards"], before["cards"])
            self.assertEqual(after["tags"], before["tags"])
            self.assertEqual(
                [(card["cardId"], card["deckName"], card["due"], card["queue"])
                 for card in self.client.cards_info(after["cards"])],
                [(card["cardId"], card["deckName"], card["due"], card["queue"])
                 for card in cards_before],
            )
            for path in media:
                self.assertEqual(self.client.retrieve_media_file(path.name), path.read_bytes())

    def test_add_read_edit_tag_due_media_and_delete(self) -> None:
        self.client.ensure_ready(self.deck_name, self.model_name, self.fields)
        note = self._note_payload("live-key-1", "original definition")
        self.assertEqual(self.client.can_add_notes([note]), [True])

        note_id = _add_contract_note_with_reconciliation(
            client=self.client,
            note=note,
            deck_name=self.deck_name,
            model_name=self.model_name,
            note_key_field="NoteKey",
            note_key="live-key-1",
            stabilize=self._stabilize_after_ambiguous_write,
        )

        index = self.client.build_note_index(
            self.deck_name,
            self.model_name,
            "NoteKey",
        )
        self.assertEqual(index["live-key-1"].note_id, note_id)
        card_ids = self.client.note_card_ids(note_id)
        self.assertEqual(len(card_ids), 1)

        self.client.update_note_fields(note_id, {"Definition": "edited definition"})
        self.client.add_tags(
            note_id,
            ["anki_builder_live", "contract_test", "anki_builder_op_legacy_test"],
        )
        self.client.remove_tags([note_id], ["anki_builder_op_legacy_test"])
        info = self.client.invoke("notesInfo", {"notes": [note_id]})
        self.assertEqual(info[0]["fields"]["Definition"]["value"], "edited definition")
        self.assertTrue({"anki_builder_live", "contract_test"}.issubset(info[0]["tags"]))
        self.assertNotIn("anki_builder_op_legacy_test", info[0]["tags"])

        before_due = int(self.client.cards_info(card_ids)[0]["due"])
        self.assertEqual(
            self.client.set_card_due_values({card_ids[0]: before_due + 17}),
            1,
        )
        after_due = int(self.client.cards_info(card_ids)[0]["due"])
        self.assertEqual(after_due, before_due + 17)

        payload = b"anki-builder-live-media"
        encoded = base64.b64encode(payload).decode("ascii")
        receipt = self.client.store_media_data(self.media_name, encoded)
        self.assertEqual(receipt.filename, self.media_name)
        self.assertEqual(self.client.retrieve_media_file(self.media_name), payload)
        with self.assertRaisesRegex(AnkiConnectError, "refusing to overwrite"):
            self.client.store_media_data(
                self.media_name,
                base64.b64encode(b"different-live-media").decode("ascii"),
            )
        self.assertEqual(self.client.retrieve_media_file(self.media_name), payload)

        self.client.delete_notes([note_id])
        escaped_deck = escape_anki_query_value(self.deck_name)
        self.assertEqual(
            self.client.invoke(
                "findNotes",
                {"query": f'deck:"{escaped_deck}" nid:{note_id}'},
            ),
            [],
        )

    def _stabilize_after_ambiguous_write(self) -> None:
        _wait_for_stable_anki_connect(
            client=self.client,
            url=self.client.url,
            startup_timeout=_startup_timeout_seconds(),
            monotonic=time.monotonic,
            sleep=time.sleep,
            stable_probe_count=STABLE_PROBE_COUNT,
        )

    def test_bulk_due_write_rejects_invalid_batch_and_restores_exact_values(self) -> None:
        notes = [self._note_payload(f"bulk-key-{index}", "synthetic bulk test") for index in range(4)]
        note_ids = self.client.add_notes(notes)
        self.assertTrue(all(type(note_id) is int for note_id in note_ids))
        self.addCleanup(self.client.delete_notes, note_ids)
        cards = self.client.notes_info(note_ids)
        card_ids = [row["cards"][0] for row in cards]
        before = {row["cardId"]: row["due"] for row in self.client.cards_info(card_ids)}
        self.client.suspend_cards([card_ids[-1]])
        with self.assertRaises(AnkiConnectError):
            self.client.set_card_due_values({card_ids[0]: 73, card_ids[-1]: 74})
        self.assertEqual(
            {row["cardId"]: row["due"] for row in self.client.cards_info(card_ids)}, before,
        )
        desired = {card_ids[0]: 71, card_ids[1]: 72, card_ids[2]: 73}
        self.assertEqual(self.client.set_card_due_values(desired, batch_size=2), 3)
        self.assertEqual(
            {row["cardId"]: row["due"] for row in self.client.cards_info(card_ids)},
            {**before, **desired},
        )
        self.assertEqual(
            self.client.set_card_due_values({card_id: before[card_id] for card_id in card_ids[:-1]}), 3,
        )
        self.assertEqual(
            {row["cardId"]: row["due"] for row in self.client.cards_info(card_ids)}, before,
        )

    def test_positioning_receipt_undo_deletes_new_note_and_restores_existing_queue(self) -> None:
        note_ids = self.client.add_notes([
            self._note_payload(f"undo-key-{index}", "synthetic undo test") for index in range(3)
        ])
        self.assertTrue(all(type(note_id) is int for note_id in note_ids))
        self.addCleanup(self.client.delete_notes, note_ids)
        rows = self.client.notes_info(note_ids)
        card_ids = [row["cards"][0] for row in rows]
        before = dict(zip(card_ids, (10, 20, 30), strict=True))
        self.client.set_card_due_values(before)
        profile = StudyProfile("live-undo", "Live undo", "disposable", self.deck_name, self.model_name)
        repository = AnkiNoteRepository(
            profile=profile, client=self.client, required_fields=self.fields,
            note_key_field="NoteKey", audit_logger=mock.Mock(spec=AuditEventSink),
            audit_context=AuditContext("live-undo"), operation_id="live-undo",
            sync_after_write=False,
        )
        frequency = mock.Mock(spec=WordFrequencyLookupRepository)
        frequency.frequencies.return_value = FrequencyLookupResult(counts={})
        service = NewCardPositioningService(
            repository=repository, card_template=ChineseVocabTemplate(), frequency_repository=frequency,
        )
        batch = service.move_to_position(
            CardPositionTarget((card_ids[-1],), "Synthetic new card", {"Traditional": "Live Term"}),
            position=0, action="added", reason="synthetic live contract",
        )
        self.assertEqual(batch.results[0].status, "moved")
        receipt = build_add_undo_receipt(
            profile_id=profile.profile_id, updated_count=0, positioning_batch=batch,
            created_notes=(CreatedNoteReceipt(
                note_ids[-1], (card_ids[-1],), "Synthetic new card", note_revision_from_info(rows[-1]),
            ),),
        )
        self.assertIsNotNone(receipt)
        result = AddCardUndoWorkflow(
            repository=repository, mutation_identity=MutationIdentity("live-undo"),
            sync_coordinator=ImmediateMutationSyncCoordinator(),
        ).undo(receipt)
        self.assertEqual((result.deleted_note_count, result.restored_due_count), (1, 2))
        self.assertEqual(self.client.invoke("findNotes", {"query": f"nid:{note_ids[-1]}"}), [])
        self.assertEqual(
            {row["cardId"]: row["due"] for row in self.client.cards_info(card_ids[:-1])},
            {card_id: before[card_id] for card_id in card_ids[:-1]},
        )

    def test_repository_suspension_and_recovery_verify_pinned_unsuspend_contract(self) -> None:
        note_ids = self.client.add_notes([
            self._note_payload(f"suspension-key-{index}", "synthetic suspension test")
            for index in range(2)
        ])
        self.assertTrue(all(type(note_id) is int for note_id in note_ids))
        self.addCleanup(self.client.delete_notes, note_ids)
        before_notes = self.client.notes_info(note_ids)
        card_ids = [row["cards"][0] for row in before_notes]
        before_due = {row["cardId"]: row["due"] for row in self.client.cards_info(card_ids)}
        repository = AnkiNoteRepository(
            profile=StudyProfile(
                "live-suspension", "Live suspension", "disposable", self.deck_name, self.model_name,
            ),
            client=self.client, required_fields=self.fields, note_key_field="NoteKey",
            audit_logger=mock.Mock(spec=AuditEventSink),
            audit_context=AuditContext("live-suspension"), operation_id="live-suspension",
            sync_after_write=False,
        )

        self.assertEqual(repository.suspend_cards(card_ids[:1], reason="sense_auto_split_recovery"), 1)
        self.assertEqual(repository.suspend_cards(card_ids, reason="sense_auto_split_recovery"), 2)
        self.assertEqual(repository.suspend_cards(card_ids, reason="sense_auto_split_recovery"), 2)
        self.assertEqual(repository.card_suspension_states(card_ids), dict.fromkeys(card_ids, True))
        self.assertEqual(repository.unsuspend_cards(
            card_ids[:1], reason="sense_auto_split_confirmed_active",
        ), 1)
        self.assertEqual(repository.unsuspend_cards(
            card_ids, reason="sense_auto_split_confirmed_active",
        ), 2)
        self.assertEqual(repository.unsuspend_cards(
            card_ids, reason="sense_auto_split_confirmed_active",
        ), 2)
        self.assertEqual(repository.card_suspension_states(card_ids), dict.fromkeys(card_ids, False))
        self.assertEqual(self.client.notes_info(note_ids), before_notes)
        self.assertEqual(
            {row["cardId"]: row["due"] for row in self.client.cards_info(card_ids)}, before_due,
        )

    def test_same_reading_etymologies_round_trip_without_cross_family_updates(self) -> None:
        keys = ("粥␟␟character␟zhōu␟k1␟s1", "粥␟␟character␟zhōu␟k2␟s1")
        note_ids = []
        for key, definition in zip(keys, ("congee", "to sell"), strict=True):
            note_id = _add_contract_note_with_reconciliation(
                client=self.client, note=self._note_payload(key, definition),
                deck_name=self.deck_name, model_name=self.model_name,
                note_key_field="NoteKey", note_key=key,
                stabilize=lambda: _wait_for_stable_anki_connect(
                    client=self.client, url=os.environ[LIVE_URL_ENV],
                    startup_timeout=_startup_timeout_seconds(),
                ),
            )
            note_ids.append(note_id)
            self.addCleanup(self.client.delete_notes, [note_id])
        self.assertEqual(len(set(note_ids)), 2)
        before_notes = self.client.notes_info(note_ids)
        card_ids = [row["cards"][0] for row in before_notes]
        repository = AnkiNoteRepository(
            profile=StudyProfile(
                "live-families", "Live families", "disposable", self.deck_name, self.model_name,
            ),
            client=self.client, required_fields=self.fields, note_key_field="NoteKey",
            audit_logger=mock.Mock(spec=AuditEventSink),
            audit_context=AuditContext("live-families"), operation_id="live-families",
            sync_after_write=False,
        )
        repository.suspend_cards(card_ids[1:], reason="sense_auto_split_recovery")
        before_cards = self.client.cards_info(card_ids)
        from anki_builder_app.deck_content.workflows.existing_note_lookup import find_existing_note_families

        scoped = find_existing_note_families(repository, (keys[0],))
        self.assertEqual(set(scoped), {keys[0]})
        repository.update_note_fields(scoped[keys[0]].note_id, {"Definition": "reviewed congee"})
        after_notes = self.client.notes_info(note_ids)
        self.assertEqual(after_notes[0]["fields"]["Definition"]["value"], "reviewed congee")
        self.assertEqual(after_notes[1], before_notes[1])
        self.assertEqual([row["cards"] for row in after_notes], [row["cards"] for row in before_notes])
        self.assertEqual(
            [(row["cardId"], row["due"], row["queue"]) for row in self.client.cards_info(card_ids)],
            [(row["cardId"], row["due"], row["queue"]) for row in before_cards],
        )
        self.assertEqual(repository.card_suspension_states(card_ids), {card_ids[0]: False, card_ids[1]: True})

    def _note_payload(self, note_key: str, definition: str) -> dict[str, object]:
        values = {field: "" for field in self.fields}
        values.update(
            {
                "NoteKey": note_key,
                "Traditional": "Live Term",
                "Simplified": "Live Term",
                "Definition": definition,
            }
        )
        return {
            "deckName": self.deck_name,
            "modelName": self.model_name,
            "fields": values,
            "options": {"allowDuplicate": False},
            "tags": ["anki_builder_live"],
        }


def _unavailable(message: str) -> None:
    if os.environ.get(REQUIRED_ENV, "").strip().lower() in {"1", "true", "yes", "on"}:
        raise AssertionError(message)
    raise unittest.SkipTest(message)


def _add_contract_note_with_reconciliation(
    *,
    client: _ContractNoteClient,
    note: dict[str, object],
    deck_name: str,
    model_name: str,
    note_key_field: str,
    note_key: str,
    stabilize: Callable[[], None],
) -> int:
    for attempt in range(1, AMBIGUOUS_ADD_MAX_ATTEMPTS + 1):
        try:
            note_ids = client.add_notes([note])
        except AnkiConnectError as exc:
            if not exc.retryable:
                raise

            stabilize()
            matching_note_ids = _find_exact_contract_note_ids(
                client=client,
                deck_name=deck_name,
                model_name=model_name,
                note_key_field=note_key_field,
                note_key=note_key,
            )
            if len(matching_note_ids) > 1:
                raise AssertionError(
                    "Anki contains multiple notes with the live contract reconciliation "
                    f"identity {note_key!r}: {matching_note_ids}"
                ) from exc
            if matching_note_ids:
                return matching_note_ids[0]
            if attempt == AMBIGUOUS_ADD_MAX_ATTEMPTS:
                raise
            continue

        if (
            len(note_ids) != 1
            or not isinstance(note_ids[0], int)
            or isinstance(note_ids[0], bool)
        ):
            raise AssertionError(
                f"AnkiConnect addNotes did not create the contract note: {note_ids!r}"
            )
        return note_ids[0]

    raise AssertionError("ambiguous addNotes recovery loop did not return or raise")


def _find_exact_contract_note_ids(
    *,
    client: _ContractNoteClient,
    deck_name: str,
    model_name: str,
    note_key_field: str,
    note_key: str,
) -> list[int]:
    query = (
        f'deck:"{escape_anki_query_value(deck_name)}" '
        f'note:"{escape_anki_query_value(model_name)}"'
    )
    raw_note_ids = client.invoke("findNotes", {"query": query})
    if not isinstance(raw_note_ids, list) or any(
        not isinstance(note_id, int) or isinstance(note_id, bool)
        for note_id in raw_note_ids
    ):
        raise AssertionError(
            f"AnkiConnect findNotes returned invalid note ids: {raw_note_ids!r}"
        )
    if not raw_note_ids:
        return []

    raw_notes = client.invoke("notesInfo", {"notes": raw_note_ids})
    if not isinstance(raw_notes, list) or any(
        not isinstance(note, dict) for note in raw_notes
    ):
        raise AssertionError(
            f"AnkiConnect notesInfo returned invalid notes: {raw_notes!r}"
        )

    matching_note_ids: list[int] = []
    for raw_note in raw_notes:
        raw_fields = raw_note.get("fields")
        raw_note_id = raw_note.get("noteId")
        if not isinstance(raw_fields, dict):
            raise AssertionError("AnkiConnect notesInfo returned invalid note fields")
        raw_note_key = raw_fields.get(note_key_field)
        if not isinstance(raw_note_key, dict):
            raise AssertionError(
                f"AnkiConnect notesInfo omitted field {note_key_field!r}"
            )
        if str(raw_note_key.get("value") or "").strip() != note_key:
            continue
        if not isinstance(raw_note_id, int) or isinstance(raw_note_id, bool):
            raise AssertionError("AnkiConnect notesInfo returned an invalid note id")
        matching_note_ids.append(raw_note_id)
    return matching_note_ids


def _anki_error(*, retryable: bool) -> AnkiConnectError:
    return AnkiConnectError(
        action="addNotes",
        kind=(
            ExternalCallFailureKind.UNAVAILABLE
            if retryable
            else ExternalCallFailureKind.REJECTED
        ),
        message="connection reset" if retryable else "request rejected",
        retryable=retryable,
    )


def _wait_for_stable_anki_connect(
    *,
    client: _ProbeClient,
    url: str,
    startup_timeout: float,
    monotonic: Callable[[], float],
    sleep: Callable[[float], None],
    stable_probe_count: int,
) -> int:
    if stable_probe_count < 1:
        raise AssertionError("stable_probe_count must be positive")

    deadline = monotonic() + startup_timeout
    consecutive_successes = 0
    version = 0
    while consecutive_successes < stable_probe_count:
        try:
            probe_version = client.invoke("version")
            if not isinstance(probe_version, int) or probe_version < 5:
                raise AssertionError(
                    f"AnkiConnect API v5 or newer is required, got {probe_version!r}"
                )
            version = probe_version
            _require_string_list("deckNames", client.invoke("deckNames"))
            _require_string_list("modelNames", client.invoke("modelNames"))
            consecutive_successes += 1
        except AssertionError:
            raise
        except Exception as exc:
            consecutive_successes = 0
            if monotonic() >= deadline:
                _unavailable(f"AnkiConnect is unavailable at {url}: {exc}")
        if consecutive_successes < stable_probe_count:
            sleep(1.0)
    return version


def _open_ready_anki_connect_client(
    *,
    url: str,
    startup_timeout: float,
) -> tuple[requests.Session, AnkiConnectClient]:
    probe_session = requests.Session()
    try:
        probe_client = AnkiConnectClient(
            AnkiConnectSettings(url=url, timeout_seconds=3.0),
            RequestsHttpClient(probe_session),
        )
        _wait_for_stable_anki_connect(
            client=probe_client,
            url=url,
            startup_timeout=startup_timeout,
            monotonic=time.monotonic,
            sleep=time.sleep,
            stable_probe_count=STABLE_PROBE_COUNT,
        )
    finally:
        probe_session.close()

    # Headless Anki can close readiness sockets while collection startup settles.
    # Mutations therefore start with a distinct connection pool.
    contract_session = requests.Session()
    contract_client = AnkiConnectClient(
        AnkiConnectSettings(url=url, timeout_seconds=15.0),
        RequestsHttpClient(contract_session),
    )
    return contract_session, contract_client


def _require_string_list(action: str, value: object) -> None:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise AssertionError(
            f"AnkiConnect {action} returned an invalid response: {value!r}"
        )


def _startup_timeout_seconds() -> float:
    raw = os.environ.get("ANKI_CONNECT_LIVE_STARTUP_TIMEOUT_SECONDS", "0").strip()
    try:
        value = float(raw or "0")
    except ValueError as exc:
        raise AssertionError(
            "ANKI_CONNECT_LIVE_STARTUP_TIMEOUT_SECONDS must be numeric"
        ) from exc
    if value < 0 or value > 600:
        raise AssertionError(
            "ANKI_CONNECT_LIVE_STARTUP_TIMEOUT_SECONDS must be between 0 and 600"
        )
    return value


if __name__ == "__main__":
    unittest.main()
