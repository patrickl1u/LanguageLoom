"""Account switching at the real transactional registration boundary."""

from dataclasses import asdict, replace
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from anki_builder_app.registration.publication import RegistrationPublicationService
from anki_builder_app.persistence.registration import (
    SqliteRegistrationPublicationRepository,
)
from anki_builder_app.registration.sqlite_repository import (
    SqliteRegistrationRepository,
)
from anki_builder_app.anki_runtime.errors import AnkiSyncError
from anki_builder_app.anki_runtime.models import AnkiSyncErrorCode, AnkiSyncMode
from anki_builder_app.deck_content.templates import (
    CardTemplateRegistry,
    ChineseVocabTemplate,
)
from anki_builder_app.deck_content.note_types import default_anki_note_type_registry
from anki_builder_app.libs.anki_connect.fake_client import FakeAnkiConnectClient
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.study_targets.provisioning import StudyTargetProvisioner
from anki_builder_app.user_sync.account_sync import AnkiAccountSyncService
from anki_builder_app.user_sync.worker import AnkiUserSyncWorkerService
from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from anki_builder_app.users import AnkiAccount, AnkiRuntime
from anki_builder_app.users.ankiweb_identity import ACCOUNT_BINDING_VERSION_KEY
from tests.helpers.canonical_users import canonical_user_adapters


class RegistrationPublicationTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.users = canonical_user_adapters(
            Path(self.directory.name) / "profiles.sqlite3"
        )
        for runtime in ("primary", "dedicated"):
            self.users.runtimes.upsert_runtime(
                AnkiRuntime(
                    runtime,
                    runtime,
                    f"http://{runtime}:8765",
                    True,
                    "",
                    "",
                )
            )
        self.owner = self.users.identities.ensure_user_for_identity(
            "discord", "7", "Owner"
        )
        self.neighbor = self.users.identities.ensure_user_for_identity(
            "discord", "8", "Neighbor"
        )
        self.old = self._account(self.owner.id, "primary", "old@example.test")
        self.old = self.users.accounts.upsert_account(
            replace(
                self.old,
                registration_payload_json=json.dumps(
                    {**self.old.registration_payload, ACCOUNT_BINDING_VERSION_KEY: 1}
                ),
            )
        )
        self.other = self._account(
            self.neighbor.id, "dedicated", "neighbor@example.test"
        )
        self.target = self._target(self.old, "original-chinese", "chinese")
        self.japanese = self._target(self.old, "original-japanese", "japanese")
        self.other_target = self._target(self.other, "neighbor-chinese", "chinese")
        self.users.targets.select_target(self.neighbor.id, self.other_target.target_id)
        self.service = RegistrationPublicationService(
            self.users.unit_of_work,
            SimpleNamespace(anki_runtime_id="primary"),
        )
        self.queue = SqliteAnkiUserSyncQueueRepository(self.users.database)

    def _account(self, user_id, runtime_id, username):
        return self.users.accounts.upsert_account(
            AnkiAccount(
                account_id=f"user-{user_id}",
                app_user_id=user_id,
                display_label="Account",
                anki_runtime_id=runtime_id,
                anki_profile_name=f"Existing-{user_id}",
                registration_status="registered",
                sync_status="succeeded",
                last_sync_at="2026-01-01T00:00:00Z",
                last_sync_error="",
                registration_payload_json=json.dumps(
                    {"syncUser": username, "syncKey": "old-key"}
                ),
                created_at="",
                updated_at="",
            )
        )

    def _target(self, account, target_id, language):
        return self.users.targets.upsert_target(
            StudyTarget(
                target_id=target_id,
                app_user_id=account.app_user_id,
                anki_account_id=account.account_id,
                display_name=target_id,
                source_language="en",
                target_language="zh" if language == "chinese" else "ja",
                language_pack_id=language,
                card_template_id=f"{language}-vocab-v1",
                deck_name=target_id,
                lookup_deck_name="",
                model_name="Vocabulary",
                enabled=True,
                default_for_language=True,
                guild_id=None,
                channel_id=None,
                created_at="",
                updated_at="",
            )
        )

    def _publish(self, username="new@example.test", *, target_id="new-chinese"):
        registration_session_id = _finishing_registration(
            self.users, self.owner.id,
        )
        return self.service.publish(
            discord_user_id=7,
            app_user_id=self.owner.id,
            expected_account=self.old,
            profile=StudyProfile(
                profile_id=target_id,
                display_name="New target",
                anki_runtime_id="primary",
                deck_name="New deck",
                model_name="Vocabulary",
                lookup_deck_name="",
                source_language="en",
                target_language="zh",
                language_pack_id="chinese",
                card_template_id="chinese-vocab-v1",
                owner_user_id=7,
            ),
            display_label="New account",
            registration_payload={"syncUser": username, "syncKey": "new-key"},
            registration_session_id=registration_session_id,
        )

    def _published_display_name(self, original):
        self.users.identities.update_user(self.owner.id, original)
        self._publish(username="old@example.test")
        return self.users.identities.user_by_id(self.owner.id).display_name

    def test_publication_promotes_generic_discord_label(self):
        self.assertEqual(self._published_display_name("Discord User 7"), "New account")

    def test_publication_promotes_generic_web_label(self):
        self.assertEqual(self._published_display_name("Web User 7"), "New account")

    def test_publication_preserves_custom_display_name(self):
        self.assertEqual(self._published_display_name("Chosen name"), "Chosen name")

    def test_switch_isolates_profile_and_targets_without_touching_other_user(self):
        result = self._publish()
        self.assertEqual(result.target.example_difficulty, "beginner")
        self.assertNotEqual(
            result.account.anki_profile_name, self.old.anki_profile_name
        )
        self.assertTrue(
            result.account.anki_profile_name.startswith("AnkiBuilderAccount-")
        )
        self.assertEqual(result.account.anki_runtime_id, "primary")
        self.assertEqual(result.account.registration_status, "syncing")
        self.assertFalse(
            self.users.targets.target_by_id(self.japanese.target_id).enabled
        )
        self.assertFalse(self.users.targets.target_by_id(self.target.target_id).enabled)
        self.assertEqual(
            self.users.targets.selected_target(self.owner.id), result.target
        )
        self.assertEqual(
            self.users.accounts.account_for_user(self.neighbor.id), self.other
        )
        self.assertEqual(
            self.users.targets.selected_target(self.neighbor.id), self.other_target
        )
        self.assertEqual(
            self.users.targets.target_by_id(self.other_target.target_id),
            self.other_target,
        )
        self.assertEqual(
            {job.app_user_id for job in self.queue.list_jobs()}, {self.owner.id}
        )
        self.assertEqual(
            self.users.accounts.retained_profile_count(self.neighbor.id), 0
        )
        with self.users.database.connect() as connection:
            rows = connection.execute("SELECT * FROM retired_anki_accounts").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0]["account_json"]), asdict(self.old))
        self.assertEqual(
            {t["target_id"] for t in json.loads(rows[0]["targets_json"])},
            {self.target.target_id, self.japanese.target_id},
        )

    def test_publication_sync_enqueue_and_desktop_quarantine_commit_together(self):
        result = self._publish()
        with self.users.database.connect() as connection:
            row = connection.execute(
                """
                SELECT p.session_id, p.sync_job_id, s.status AS session_status,
                       a.status AS admission_status, i.lifecycle_status
                FROM web_registration_publications p
                JOIN web_registration_sessions s ON s.id = p.session_id
                JOIN web_registration_admissions a ON a.session_id = p.session_id
                JOIN web_registration_instances i ON i.id = s.instance_id
                """
            ).fetchone()
        repository = SqliteRegistrationRepository(
            self.users.database, session_ttl_seconds=300,
        )
        self.assertEqual(row["sync_job_id"], result.sync_job.id)
        self.assertEqual(
            (row["session_status"], row["admission_status"], row["lifecycle_status"]),
            ("finished", "completed", "cleanup_required"),
        )
        self.assertTrue(repository.publication_completed(
            session_id=row["session_id"], token="registration-token",
            web_session_id="browser", app_user_id=self.owner.id,
        ))
        self.assertFalse(repository.publication_completed(
            session_id=row["session_id"], token="wrong",
            web_session_id="browser", app_user_id=self.owner.id,
        ))

    def test_publication_failure_rolls_back_account_queue_and_desktop_completion(self):
        before = self.users.accounts.account_for_user(self.owner.id)
        with (
            patch.object(
                SqliteRegistrationPublicationRepository,
                "complete_publication",
                side_effect=RuntimeError("completion unavailable"),
            ),
            self.assertRaisesRegex(RuntimeError, "completion unavailable"),
        ):
            self._publish()
        with self.users.database.connect() as connection:
            session = connection.execute(
                "SELECT status, instance_id FROM web_registration_sessions"
            ).fetchone()
            admission = connection.execute(
                "SELECT status FROM web_registration_admissions"
            ).fetchone()
            instance = connection.execute(
                "SELECT lifecycle_status FROM web_registration_instances WHERE id = ?",
                (session["instance_id"],),
            ).fetchone()
            publications = connection.execute(
                "SELECT COUNT(*) FROM web_registration_publications"
            ).fetchone()[0]
        self.assertEqual(self.users.accounts.account_for_user(self.owner.id), before)
        self.assertEqual(self.queue.list_jobs(), [])
        self.assertEqual(session["status"], "finishing")
        self.assertEqual(admission["status"], "signing_in")
        self.assertEqual(instance["lifecycle_status"], "reserved")
        self.assertEqual(publications, 0)

    def test_same_account_refresh_preserves_profile_targets_and_worker_projection(self):
        self.users.targets.set_example_difficulty(self.target.target_id, "beginner")
        newer = self.users.accounts.upsert_account(
            replace(
                self.old,
                last_sync_at="2026-02-01T00:00:00Z",
            )
        )
        result = self._publish("OLD@example.test", target_id=self.target.target_id)
        self.assertEqual(result.account.anki_profile_name, newer.anki_profile_name)
        self.assertEqual(result.account.last_sync_at, newer.last_sync_at)
        self.assertEqual(result.account.registration_status, "registered")
        self.assertEqual(result.account.registration_payload["syncKey"], "new-key")
        self.assertEqual(result.target.example_difficulty, "beginner")
        self.assertTrue(
            self.users.targets.target_by_id(self.japanese.target_id).enabled
        )
        self.assertEqual(self.users.accounts.retained_profile_count(self.owner.id), 0)

    def test_active_sync_blocks_switch_without_partial_publication(self):
        self.queue.enqueue(app_user_id=self.owner.id)
        self.queue.claim_next()
        before = self.users.accounts.account_for_user(self.owner.id)
        with self.assertRaisesRegex(RuntimeError, "synchronization is active"):
            self._publish()
        self.assertEqual(self.users.accounts.account_for_user(self.owner.id), before)
        self.assertEqual(self.users.accounts.retained_profile_count(self.owner.id), 0)
        self.assertTrue(
            self.users.targets.target_by_id(self.japanese.target_id).enabled
        )

    def test_pending_job_cannot_cross_account_switch_even_after_repository_restart(self):
        queued = self.queue.enqueue(app_user_id=self.owner.id)
        with self.assertRaisesRegex(RuntimeError, "synchronization is pending"):
            self._publish()
        reopened = SqliteAnkiUserSyncQueueRepository(self.users.database)
        self.assertEqual(reopened.list_jobs()[0].id, queued.id)
        self.assertEqual(self.users.accounts.account_for_user(self.owner.id).anki_profile_name,
                         self.old.anki_profile_name)
        self.assertEqual(self.users.accounts.account_for_user(self.neighbor.id), self.other)
        self.assertEqual(self.users.accounts.retained_profile_count(self.owner.id), 0)

    def test_legacy_reconnect_does_not_trust_previously_overwritten_login(self):
        # Older registration could publish this login while leaving another
        # account's credentials inside the physical Anki profile. Even an
        # identical database token does not establish that physical binding.
        self.old = self.users.accounts.upsert_account(
            replace(
                self.old,
                registration_status="syncing",
                sync_status="failed",
                last_sync_error="full sync required",
                registration_payload_json=json.dumps(
                    {"syncUser": "new@example.test", "syncKey": "new-key"}
                ),
            )
        )
        result = self._publish()
        self.assertNotEqual(
            result.account.anki_profile_name, self.old.anki_profile_name
        )
        self.assertEqual(result.account.registration_status, "syncing")
        self.assertEqual(result.account.last_sync_error, "")
        self.assertEqual(
            result.account.registration_payload[ACCOUNT_BINDING_VERSION_KEY], 1
        )
        self.assertEqual(self.users.accounts.retained_profile_count(self.owner.id), 1)
        self.assertEqual(
            self.users.accounts.account_for_user(self.neighbor.id), self.other
        )

    def test_switch_cannot_rebind_an_old_edit_target_to_the_new_collection(self):
        result = self._publish(target_id=self.target.target_id)
        self.assertNotEqual(result.target.target_id, self.target.target_id)
        self.assertFalse(self.users.targets.target_by_id(self.target.target_id).enabled)
        self.assertIsNone(
            self.users.profile_repository().profile_by_id(self.target.target_id)
        )
        self.assertEqual(
            self.users.targets.selected_target(self.owner.id), result.target
        )

    def test_foreign_target_rolls_back_account_archive_and_target_changes(self):
        with self.assertRaisesRegex(PermissionError, "ownership cannot be changed"):
            self._publish(target_id=self.other_target.target_id)
        self.assertEqual(self.users.accounts.account_for_user(self.owner.id), self.old)
        self.assertEqual(
            self.users.accounts.account_for_user(self.neighbor.id), self.other
        )
        self.assertEqual(self.users.accounts.retained_profile_count(self.owner.id), 0)
        self.assertTrue(
            self.users.targets.target_by_id(self.japanese.target_id).enabled
        )
        self.assertEqual(self.queue.list_jobs(), [])

    def test_failed_download_retries_in_the_new_profile_without_replaying_old_targets(
        self,
    ):
        result = self._publish()
        client = _DownloadClient(result.account.required_sync_state())
        contexts = []

        class Gateway:
            @contextmanager
            def open_session(self, context):
                contexts.append(context)
                if context.profile_name != result.account.anki_profile_name:
                    raise AssertionError(
                        "attempted to open a previous or unrelated profile"
                    )
                yield client

        worker = AnkiUserSyncWorkerService(
            identities=self.users.identities,
            accounts=self.users.accounts,
            profiles=self.users.profile_repository(),
            queue=self.queue,
            account_sync=AnkiAccountSyncService(
                StudyTargetProvisioner(
                    CardTemplateRegistry({"chinese-vocab-v1": ChineseVocabTemplate()}),
                    default_anki_note_type_registry(),
                )
            ),
            gateway=Gateway(),
        )
        self.assertEqual(worker.run_once()[0].status, "failed")
        failed = self.users.accounts.account_for_user(self.owner.id)
        self.assertEqual(failed.registration_status, "syncing")
        self.assertEqual(failed.anki_profile_name, result.account.anki_profile_name)
        self.assertEqual(self.users.accounts.retained_profile_count(self.owner.id), 1)
        # Retry this account only; neither publication nor profile allocation
        # is replayed by the durable queue.
        self.queue.enqueue(app_user_id=self.owner.id)
        self.assertEqual(worker.run_once()[0].status, "succeeded")
        prepared = self.users.accounts.account_for_user(self.owner.id)
        self.assertEqual(prepared.registration_status, "registered")
        self.assertEqual(prepared.anki_profile_name, result.account.anki_profile_name)
        self.assertEqual(client.download_calls, 2)
        self.assertEqual(client.media_by_filename, {})
        self.assertEqual(
            [
                params["deck"]
                for action, params in client.calls
                if action == "createDeck"
            ],
            ["New deck"],
        )
        self.assertTrue(
            all(context.app_user_id == self.owner.id for context in contexts)
        )
        self.assertEqual(
            self.users.accounts.account_for_user(self.neighbor.id), self.other
        )


class _DownloadClient(FakeAnkiConnectClient):
    def __init__(self, state):
        super().__init__()
        self.state = state
        self.download_calls = 0
        self.downloaded = False

    def invoke(self, action, params=None, **kwargs):
        if action == "ankiBuilderExportSyncState":
            return self.state
        return super().invoke(action, params, **kwargs)

    def sync_collection(self, *, include_media, timeout_seconds):
        if not self.downloaded:
            raise AnkiSyncError(
                job_id="initial",
                mode=AnkiSyncMode.COLLECTION,
                code=AnkiSyncErrorCode.FULL_SYNC_REQUIRED,
                message="full sync required",
                retryable=False,
            )

    def download_full_sync(self, *, timeout_seconds):
        self.download_calls += 1
        if self.download_calls == 1:
            raise AnkiSyncError(
                job_id="download",
                mode=AnkiSyncMode.FULL_DOWNLOAD,
                code=AnkiSyncErrorCode.FULL_DOWNLOAD_FAILED,
                message="download interrupted",
                retryable=False,
            )
        self.downloaded = True


def _finishing_registration(users, app_user_id: int) -> str:
    with users.database.connect() as connection:
        sequence = int(connection.execute(
            "SELECT COUNT(*) FROM web_registration_sessions"
        ).fetchone()[0]) + 1
        session_id = f"publication-session-{sequence}"
        instance_id = f"publication-instance-{sequence}"
        connection.execute(
            """
            INSERT INTO web_registration_instances (
                id, anki_connect_url, vnc_host, vnc_port, lifecycle_status,
                reserved_session_id, created_at, updated_at
            ) VALUES (?, 'http://desktop:8765', 'desktop', 5900, 'reserved', ?,
                      CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """,
            (instance_id, session_id),
        )
        connection.execute(
            """
            INSERT INTO web_registration_sessions (
                id, web_session_id, app_user_id, instance_id, token_hash,
                status, started_at, last_seen_at
            ) VALUES (?, 'browser', ?, ?, ?, 'finishing',
                      CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """,
            (session_id, app_user_id, instance_id,
             hashlib.sha256(b"registration-token").hexdigest()),
        )
        connection.execute(
            """
            INSERT INTO web_registration_admissions (
                id, app_user_id, web_session_id, status, instance_id,
                session_id, created_at, last_seen_at, accepted_at
            ) VALUES (?, ?, 'browser', 'signing_in', ?, ?,
                      CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """,
            (f"publication-admission-{sequence}", app_user_id, instance_id, session_id),
        )
    return session_id
