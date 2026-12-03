"""Real refresh/gateway/coordinator graph with deterministic Anki and TTS ports."""

from dataclasses import replace
import json
from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import Mock

from anki_builder_app.anki_runtime import AnkiGatewayClientFactory
from anki_builder_app.anki_runtime.errors import AnkiSyncError
from anki_builder_app.anki_runtime.manager import AnkiRuntimeSessionManager
from anki_builder_app.anki_runtime.models import (
    AnkiOperationAccessMode,
    AnkiOperationContext,
    AnkiOperationPriority,
    AnkiProfileLoadMode,
    AnkiSyncMode,
)
from anki_builder_app.audio.cache import AudioCache
from anki_builder_app.audio.chinese.pipeline import (
    ChineseAudioPipeline,
    ChineseTtsSettings,
    EDGE_CACHE_VERSION,
    ENGINE_ID,
    WORD_AUDIO_PAD_SECONDS,
)
from anki_builder_app.audio.models import AudioRole
from anki_builder_app.audio.service import AudioService
from anki_builder_app.audio.voices import CHINESE_DEFAULT_VOICE, CHINESE_VOICES
from anki_builder_app.audio_refresh.processor import AudioRefreshProcessor
from anki_builder_app.audio_refresh.recognition import standard_audio_requests
from anki_builder_app.audio_refresh.runtime import GatewayAudioRefreshRuntime
from anki_builder_app.audio_refresh.worker import AudioRefreshWorker
from anki_builder_app.deck_content.templates import (
    CardTemplateRegistry,
    ChineseVocabTemplate,
)
from anki_builder_app.deck_content.note_types import default_anki_note_type_registry
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.external.calls import ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpResponse
from anki_builder_app.languages import LanguagePackRegistry
from anki_builder_app.languages.chinese.audio import ChineseAudioAdapter
from anki_builder_app.languages.registry import LanguageRegistry
from anki_builder_app.libs.anki_connect import AnkiConnectError, FakeAnkiConnectClient
from anki_builder_app.observability.audit import AuditEventSink
from anki_builder_app.study_targets.provisioning import StudyTargetProvisioner
from anki_builder_app.user_sync.account_sync import AnkiAccountSyncService
from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from anki_builder_app.user_sync.worker import AnkiUserSyncWorkerService
from tests.helpers.audio_refresh import refresh_fixture
from tests.helpers.language_packs import chinese_language_pack


class SyntheticAnki(FakeAnkiConnectClient):
    """External add-on protocol, including query membership and terminal sync."""

    def __init__(self, profile_name):
        super().__init__(profiles=(profile_name,), current_profile=profile_name)
        self.fail_update = False
        self.sync_calls = 0
        self.fail_sync_number = None
        self.media_pending = False
        self.on_sync = None

    def invoke(self, action, params=None, **kwargs):
        payload = dict(params or {})
        if action == "findNotes":
            self.calls.append((action, payload))
            query = payload["query"]
            deck = re.search(r'deck:"([^"\\]+)"', query)
            model = re.search(r'note:"([^"\\]+)"', query)
            note_id = re.search(r"nid:(\d+)", query)
            return [
                key
                for key in self.fields_by_note
                if (note_id is None or key == int(note_id.group(1)))
                and (model is None or self.model_by_note[key] == model.group(1))
                and (
                    deck is None
                    or any(
                        self.deck_by_card[card] == deck.group(1)
                        or self.deck_by_card[card].startswith(deck.group(1) + "::")
                        for card in self.cards_by_note[key]
                    )
                )
            ]
        if action == "cardsInfo":
            self.calls.append((action, payload))
            return [
                {"cardId": card, "deckName": self.deck_by_card[card]}
                for card in payload["cards"]
                if card in self.deck_by_card
            ]
        if action == "updateNoteFields":
            self.calls.append((action, payload))
            if self.fail_update:
                raise AnkiConnectError(
                    action=action,
                    kind=ExternalCallFailureKind.UNAVAILABLE,
                    message="synthetic lost write response",
                    retryable=True,
                )
            note = payload["note"]
            self.fields_by_note[note["id"]].update(note["fields"])
            return None
        if action in {"ankiBuilderSyncStart", "ankiBuilderMediaSyncStart"}:
            self.calls.append((action, payload))
            self.sync_calls += 1
            if self.on_sync:
                self.on_sync(self.sync_calls)
            mode = (
                "media"
                if action == "ankiBuilderMediaSyncStart"
                else (
                    "collection_and_media" if payload.get("syncMedia") else "collection"
                )
            )
            failed = self.sync_calls == self.fail_sync_number
            media_pending = mode == "media" and self.media_pending
            return {
                "job_id": payload["jobId"],
                "operation": mode,
                "phase": "cancelled"
                if media_pending
                else "failed"
                if failed
                else "complete",
                "terminal": True,
                "result": None
                if failed or media_pending
                else {
                    "mode": "media" if mode == "media" else "normal",
                    "sync_output": {},
                },
                "error": {
                    "code": "cancelled" if media_pending else "collection_sync_failed",
                    "message": "synthetic sync failure",
                }
                if failed or media_pending
                else None,
            }
        if action == "ankiBuilderSyncCurrent":
            self.calls.append((action, payload))
            return None
        return super().invoke(action, payload, **kwargs)


class LocalGatewayHttp:
    """No network: bridge the real client wire requests into the real manager."""

    def __init__(self, manager):
        self.manager = manager
        self.operations = []

    def execute(self, request):
        payload = request.json_body or {}
        if request.operation == "open_session":
            values = dict(payload)
            queue_timeout = values.pop("queue_timeout_seconds")
            values["priority"] = AnkiOperationPriority(values["priority"])
            values["access_mode"] = AnkiOperationAccessMode(values["access_mode"])
            values["profile_load_mode"] = AnkiProfileLoadMode(
                values["profile_load_mode"]
            )
            context = AnkiOperationContext(**values)
            self.operations.append(context)
            body = {
                "session_id": self.manager.open_session(
                    context, queue_timeout_seconds=queue_timeout
                )
            }
            status = 201
        else:
            session_id = request.url.split("/v1/sessions/")[1].split("/")[0]
            status = 200
            if request.operation == "close_session":
                self.manager.close_session(session_id)
                body, status = {}, 204
            elif request.url.endswith("/sync"):
                try:
                    result = self.manager.sync(
                        session_id,
                        AnkiSyncMode(payload["mode"]),
                        timeout_seconds=payload["timeout_seconds"],
                    )
                    body = {
                        "job_id": result.job_id,
                        "mode": result.mode.value,
                        "result": result.result,
                        "error": None,
                    }
                except AnkiSyncError as error:
                    body = {
                        "job_id": error.job_id,
                        "mode": error.mode.value,
                        "result": None,
                        "error": {
                            "code": error.code.value,
                            "message": str(error),
                            "retryable": error.retryable,
                            "runtime_quarantined": error.runtime_quarantined,
                        },
                    }
            else:
                try:
                    result = self.manager.invoke(
                        session_id,
                        payload["action"],
                        payload["params"],
                        timeout_seconds=payload["timeout_seconds"],
                    )
                    body = {"result": result, "error": None}
                except AnkiConnectError as error:
                    body = {
                        "result": None,
                        "error": {
                            "action": error.operation,
                            "kind": error.kind.value,
                            "message": str(error),
                            "retryable": error.retryable,
                            "status_code": error.status_code,
                        },
                    }
        return ExternalHttpResponse(status, json.dumps(body).encode(), "utf-8", ())


class SyntheticEdge:
    def __init__(self):
        self.calls = []
        self.on_synthesize = None
        self.empty = False

    def synthesize_to_mp3(self, text, path, **kwargs):
        self.calls.append((text, path, kwargs))
        if self.on_synthesize:
            self.on_synthesize()
        path.write_bytes(
            b""
            if self.empty
            else b"ID3synthetic:" + text.encode() + kwargs["voice"].encode()
        )


def processor_fixture(path: Path):
    refresh = refresh_fixture(path / "profiles.sqlite3")
    account = refresh.users.accounts.account_for_user(
        refresh.users.targets.target_by_id(refresh.profile.profile_id).app_user_id
    )
    backend = SyntheticAnki(account.anki_profile_name)
    factories = SimpleNamespace(
        for_url=lambda _url: SimpleNamespace(create=lambda: backend)
    )
    recovery = SimpleNamespace(active_destination_authorization=lambda _user: None)
    manager = AnkiRuntimeSessionManager(
        runtimes=refresh.users.runtimes,
        accounts=refresh.users.accounts,
        targets=refresh.users.targets,
        recovery_destinations=recovery,
        client_factories=factories,
        idle_profile_name="AnkiBuilderIdle",
        profile_switch_timeout_seconds=1,
        profile_switch_poll_seconds=0.001,
    )
    transport = LocalGatewayHttp(manager)
    gateway = AnkiGatewayClientFactory(
        gateway_url="http://gateway.invalid",
        http_client=transport,
        timeout_seconds=2,
        queue_timeout_seconds=0.1,
        dry_run=False,
    )
    template = ChineseVocabTemplate()
    pack = chinese_language_pack()
    index = Mock()
    index.cache_identity.return_value = "indextts-provenance-v1-" + "a" * 64
    edge = SyntheticEdge()
    pipeline = ChineseAudioPipeline(
        index,
        edge,
        ChineseTtsSettings(False, False, CHINESE_DEFAULT_VOICE.settings.voice, None),
        AudioCache(),
    )
    audio = AudioService(LanguageRegistry({"zh": ChineseAudioAdapter(pipeline)}))
    runtime = GatewayAudioRefreshRuntime(
        gateway,
        refresh.users.profile_repository(),
        refresh.settings,
        CardTemplateRegistry({template.template_id: template}),
        refresh.users.unit_of_work,
        Mock(spec=AuditEventSink),
        True,
    )
    processor = AudioRefreshProcessor(
        runtime,
        refresh.repository,
        LanguagePackRegistry({"chinese": pack}),
        audio,
        index,
        path / "runtime",
        lambda *_args: path / "cache",
        5,
    )
    sync_queue = SqliteAnkiUserSyncQueueRepository(refresh.users.database)
    sync_worker = AnkiUserSyncWorkerService(
        identities=refresh.users.identities,
        accounts=refresh.users.accounts,
        profiles=refresh.users.profile_repository(),
        queue=sync_queue,
        account_sync=AnkiAccountSyncService(
            StudyTargetProvisioner(
                CardTemplateRegistry({template.template_id: template}),
                default_anki_note_type_registry(),
            )
        ),
        gateway=gateway,
    )
    return SimpleNamespace(
        refresh=refresh,
        backend=backend,
        manager=manager,
        transport=transport,
        runtime=runtime,
        processor=processor,
        worker=AudioRefreshWorker(refresh.repository, processor),
        sync_queue=sync_queue,
        sync_worker=sync_worker,
        edge=edge,
        index=index,
        pack=pack,
        template=template,
        path=path,
    )


def settle_recovery(fixture):
    """Run existing canonical recovery against the same deterministic external Anki."""
    return fixture.sync_worker.run_once(max_jobs=1)


def generated_fields(fixture, *, voice=CHINESE_VOICES[1], note_key="synthetic-refresh"):
    """Seed existing media with the normal historical filename recipe."""
    fields = {name: "" for name in fixture.template.required_fields}
    fields.update(
        {
            "NoteKey": note_key,
            "Traditional": "學習",
            "Simplified": "学习",
            "Pinyin": "xuéxí",
            "Definition": "study",
            "ExampleFrag": "我每天學習中文。",
            "ExampleTranslation": "I study Chinese every day.",
        }
    )
    state = NoteEditState.from_template(
        note_id=1,
        fields=fields,
        revision="unused",
        card_template=fixture.template,
        profile_id=fixture.refresh.profile.profile_id,
    )
    requests = standard_audio_requests(
        fixture.pack,
        state.template_values(fixture.template),
        example_html=fields["ExampleFrag"],
    )
    for role, field in (
        (AudioRole.WORD, "Audio"),
        (AudioRole.SENTENCE, "SentenceAudio"),
    ):
        request = replace(requests[role], voice=voice.settings.voice)
        filename = AudioCache().filename(
            request,
            engine_id=ENGINE_ID,
            adapter_version=EDGE_CACHE_VERSION,
            backend="edge",
            pad_seconds=WORD_AUDIO_PAD_SECONDS if role is AudioRole.WORD else 0,
        )
        fields[field] = f"[sound:{filename}]"
    return fields


def seed_note(fixture, **changes):
    fields = generated_fields(fixture)
    fields.update(changes)
    return fixture.backend.add_notes(
        [
            {
                "deckName": fixture.refresh.profile.deck_name,
                "modelName": fixture.refresh.profile.model_name,
                "fields": fields,
                "tags": [],
            }
        ]
    )[0]
