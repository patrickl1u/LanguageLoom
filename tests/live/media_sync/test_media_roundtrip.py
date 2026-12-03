"""Real upload/download: a second Anki client receives card and audio bytes."""

from __future__ import annotations

import base64
from contextlib import ExitStack
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import uuid
import wave

import requests

from anki_builder_app.anki_runtime.client import AnkiGatewayClientFactory
from anki_builder_app.anki_runtime.models import (
    ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME, AnkiOperationContext, AnkiOperationPriority,
)
from anki_builder_app.deck_content.mutation_results import MutationIdentity, armed_mutation
from anki_builder_app.deck_content.mutation_postconditions import build_note_cards_postcondition
from anki_builder_app.deck_content.templates import ChineseVocabTemplate, CardTemplateRegistry
from anki_builder_app.deck_content.note_types import default_anki_note_type_registry
from anki_builder_app.external.requests_http import RequestsHttpClient
from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository
from anki_builder_app.observability.audit import AuditContext
from anki_builder_app.observability.audit_store import SqliteAuditEventStore
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_targets.provisioning import StudyTargetProvisioner
from anki_builder_app.user_sync.account_sync import AnkiAccountSyncService
from anki_builder_app.user_sync.post_write import DurablePostWriteSyncCoordinator
from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from anki_builder_app.user_sync.worker import AnkiUserSyncWorkerService
from anki_builder_app.users import AnkiAccount
from anki_builder_app.users.database import RuntimeDatabase
from tests.helpers.canonical_users import canonical_user_adapters_for_database


class LiveMediaRoundTripTests(unittest.TestCase):
    def test_automatic_sync_delivers_audio_without_manual_account_sync(self):
        if os.environ.get("ANKI_BUILDER_REQUIRE_LIVE_MEDIA_SYNC") != "true":
            self.skipTest("disposable media-sync fixture is not configured")
        # This dependency is test-only and matches the pinned headless desktop.
        from anki.buildinfo import version
        from anki.collection import Collection
        self.assertEqual(version, "25.02.7")
        gateway_url = os.environ["ANKI_RUNTIME_GATEWAY_LIVE_URL"]
        endpoint = os.environ["ANKI_MEDIA_CONTRACT_SERVER_URL"]
        manifest = json.loads(Path(os.environ["ANKI_RUNTIME_CONTRACT_MANIFEST"]).read_text())
        users = canonical_user_adapters_for_database(RuntimeDatabase.open(Path(manifest["database_path"])))
        template = ChineseVocabTemplate()
        profile = StudyProfile(
            "live-media-roundtrip", "Live media round trip", manifest["runtime_id"],
            "Live media round trip", "Live media vocabulary", owner_user_id=12345,
        )
        user = users.identities.ensure_user_for_identity("discord", "12345", "Media fixture")
        with tempfile.TemporaryDirectory() as directory, requests.Session() as http, ExitStack() as cleanup:
            root = Path(directory)
            env = {**os.environ, "SYNC_USER1": "fixture:fixture-password", "SYNC_HOST": "0.0.0.0", "SYNC_PORT": "8080", "SYNC_BASE": str(root / "server")}
            with (root / "server.log").open("wb") as output:
                server = subprocess.Popen([sys.executable, "-m", "anki.syncserver"], env=env, stdout=output, stderr=subprocess.STDOUT)
            cleanup.callback(_stop_server, server)
            _wait_for_server(server)
            seed = Collection(str(root / "seed.anki2"))
            try:
                auth = seed.sync_login("fixture", "fixture-password", endpoint)
                model = seed.models.new(profile.model_name)
                for field in template.required_fields:
                    seed.models.add_field(model, seed.models.new_field(field))
                card = seed.models.new_template("Card")
                card["qfmt"] = "{{Traditional}}"
                card["afmt"] = "{{FrontSide}} {{Audio}}"
                seed.models.add_template(model, card)
                seed.models.add(model)
                seed.decks.id(profile.deck_name)
                seed.close_for_full_sync()
                seed.full_upload_or_download(auth=auth, server_usn=None, upload=True)
                seed.reopen(after_full_sync=True)
            finally:
                seed.close()
            account = users.accounts.upsert_account(AnkiAccount(
                account_id="live-media-account", app_user_id=user.id,
                display_label="Media fixture", anki_runtime_id=profile.anki_runtime_id,
                anki_profile_name=f"AnkiBuilderAccount-{user.id}-{uuid.uuid4().hex}",
                registration_status="registered", sync_status="idle", last_sync_at="", last_sync_error="",
                registration_payload_json=json.dumps({"syncKey": auth.hkey, "syncUser": "fixture", "customSyncUrl": endpoint, "syncMedia": True, "ankiBuilderAccountBindingVersion": 1}),
                created_at="", updated_at="",
            ))
            profiles = users.profile_repository()
            profiles.upsert_profile(profile)
            # A first profile becomes the default during canonical persistence.
            profile = profiles.profile_by_id(profile.profile_id)
            if profile is None:
                self.fail("media-sync fixture profile was not persisted")
            gateway = AnkiGatewayClientFactory(
                gateway_url=gateway_url, http_client=RequestsHttpClient(http),
                timeout_seconds=45, queue_timeout_seconds=30, dry_run=False,
            )
            operation = AnkiOperationContext(
                operation_id=uuid.uuid4().hex, operation_name=ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME,
                runtime_id=account.anki_runtime_id, profile_name=account.anki_profile_name,
                account_id=account.account_id, app_user_id=user.id,
                actor_user_id=None, profile_id=None, priority=AnkiOperationPriority.BACKGROUND,
                profile_sync_state=account.required_sync_state(),
            )
            # Explicit bootstrap of an empty synthetic profile, never a user collection.
            with gateway.open_session(operation) as client:
                client.download_full_sync(timeout_seconds=60)
            operation = replace(operation, operation_id=uuid.uuid4().hex,
                operation_name="live_media_add", actor_user_id=12345,
                profile_id=profile.profile_id, priority=AnkiOperationPriority.INTERACTIVE)
            audio = _audio_bytes()
            filename = "live-media-roundtrip.wav"
            fields = {"Traditional": "學習", "Simplified": "学习", "NoteKey": "live-media-roundtrip", "Audio": f"[sound:{filename}]"}
            with gateway.open_session(operation) as client:
                repository = AnkiNoteRepository(
                    profile=profile, client=client, required_fields=template.required_fields,
                    note_key_field="NoteKey", audit_logger=SqliteAuditEventStore(users.database),
                    audit_context=AuditContext(operation.operation_id), operation_id=operation.operation_id,
                    operation_context=operation,
                )
                coordinator = DurablePostWriteSyncCoordinator(users.unit_of_work, user.id, operation.operation_name)
                intent = armed_mutation(MutationIdentity(operation.operation_id), pre_sync=coordinator.preflight(repository))
                coordinator.arm(repository, intent)
                repository.store_media_data(filename, base64.b64encode(audio).decode())
                note_id = repository.add_notes([{"deckName": profile.deck_name, "modelName": profile.model_name, "fields": fields, "tags": []}])[0]
                self.assertIsNotNone(note_id)
                receipt = build_note_cards_postcondition(profile, note_key_field="NoteKey", targets=[(note_id, fields["NoteKey"], True, fields)])
                coordinator.complete(repository, intent, postcondition=receipt)
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            worker = AnkiUserSyncWorkerService(
                identities=users.identities, accounts=users.accounts, profiles=profiles, queue=queue,
                account_sync=AnkiAccountSyncService(StudyTargetProvisioner(
                    card_templates=CardTemplateRegistry({template.template_id: template}), note_types=default_anki_note_type_registry(),
                )), gateway=gateway,
            )
            deadline = time.monotonic() + 90
            while users.accounts.account_for_user(user.id).sync_status == "media_pending":
                self.assertLess(time.monotonic(), deadline, "automatic media continuation did not finish")
                worker.run_once()
                time.sleep(0.25)
            self.assertEqual(users.accounts.account_for_user(user.id).sync_status, "succeeded")
            self.assertTrue(all(job.work_kind.value == "media" for job in queue.list_jobs() if job.app_user_id == user.id))
            # Run Discord's linked review routes against that same isolated profile.
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
            from anki_builder_app.interfaces.web import activity_deck_routes as routes

            dependencies = SimpleNamespace(identities=users.identities, accounts=users.accounts,
                                           profiles=profiles, sync_queue=queue, anki_gateway_client_factory=gateway)
            app = FastAPI()
            app.include_router(routes.connected_decks_router(lambda _: "12345"))
            with TestClient(app) as api, patch.object(routes, "web_dependencies", return_value=dependencies):
                decks = api.get(routes.ACTIVITY_DECKS_PATH).json()["decks"]
                deck_id = next(d["id"] for d in decks if d["name"] == profile.deck_name)
                path = f"{routes.ACTIVITY_DECKS_PATH}/{deck_id}/study"
                first = api.post(path, json={})
                self.assertEqual(200, first.status_code, first.text)
                token = first.json()["token"]
                revealed = api.post(path, json={"token": token})
                self.assertEqual(200, revealed.status_code, revealed.text)
                self.assertTrue(revealed.json()["revealed"])
                rated = api.post(path, json={"token": token, "rating": 3})
                self.assertEqual(200, rated.status_code, rated.text)
                self.assertTrue(rated.json()["saved"])
                self.assertEqual(409, api.post(path, json={"token": token, "rating": 3}).status_code)
            worker.run_once()
            self.assertEqual(users.accounts.account_for_user(user.id).sync_status, "succeeded")
            receiver = Collection(str(root / "receiver.anki2"))
            try:
                receiver_auth = receiver.sync_login("fixture", "fixture-password", endpoint)
                receiver.sync_collection(receiver_auth, False)
                receiver.close_for_full_sync()
                receiver.full_upload_or_download(auth=receiver_auth, server_usn=None, upload=False)
                receiver.reopen(after_full_sync=True)
                self.assertEqual(len(receiver.find_notes(f"NoteKey:{fields['NoteKey']}")), 1)
                received_cards = receiver.find_cards(f"nid:{note_id}")
                self.assertTrue(received_cards)
                self.assertEqual(1, sum(receiver.get_card(cid).reps for cid in received_cards))
                self.assertEqual(1, receiver.db.scalar("select count(*) from revlog where ease=3"))
                receiver.sync_media(receiver_auth)
                deadline = time.monotonic() + 30
                while receiver.media_sync_status().active:
                    self.assertLess(time.monotonic(), deadline, "receiver media download timed out")
                    time.sleep(0.1)
                self.assertEqual((Path(receiver.media.dir()) / filename).read_bytes(), audio)
            finally:
                receiver.close()
            _stop_server(server)


def _audio_bytes():
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(b"\0\0" * 1600)
    return output.getvalue()


def _wait_for_server(server):
    deadline = time.monotonic() + 15
    while server.poll() is None and time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", 8080), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise AssertionError("disposable sync server did not start")


def _stop_server(server):
    if server.poll() is None:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
