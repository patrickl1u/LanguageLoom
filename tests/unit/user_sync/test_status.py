"""Durable, owner-scoped status reads across retries and process restarts."""

from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from tests.helpers.canonical_users import CanonicalDatabaseTemplate
from tests.helpers.post_write_sync import _Repository, _account, _coordinator
from anki_builder_app.deck_content.mutation_results import MutationIdentity, armed_mutation
from anki_builder_app.user_sync.models import AnkiUserSyncFailure, AnkiUserSyncWorkKind
from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from anki_builder_app.user_sync.status import UserSyncStatusService
from anki_builder_app.user_sync.status_repository import SqliteUserSyncStatusReader


class UserSyncStatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = CanonicalDatabaseTemplate(cls)

    def test_owner_binding_restart_coalescing_completion_and_read_only_status(self):
        with tempfile.TemporaryDirectory() as directory:
            users = self.template.copy(Path(directory) / "users.sqlite3")
            owner = users.identities.create_user("Owner")
            other = users.identities.create_user("Other")
            users.identities.add_identity(owner.id, "discord", "123")
            users.identities.add_identity(other.id, "discord", "456")
            users.accounts.upsert_account(_account(owner.id))
            repository = _Repository(app_user_id=owner.id)
            coordinator = _coordinator(users, owner.id)
            intent = armed_mutation(MutationIdentity("owned-receipt"), pre_sync=coordinator.preflight(repository))
            coordinator.arm(repository, intent)
            mutation = coordinator.complete(repository, intent)
            service = UserSyncStatusService(SqliteUserSyncStatusReader(users.database))
            self.assertIsNone(service.for_discord_user(456, mutation_id="owned-receipt"))
            self.assertIsNone(service.for_discord_user(999, mutation_id="owned-receipt"))
            self.assertEqual(service.for_discord_user(999).state, "not_connected")
            self.assertEqual(service.for_discord_user(123, mutation_id="owned-receipt").state, "media_pending")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            claimed = queue.claim_foreground_media(mutation.sync.sync_job_id, app_user_id=owner.id)
            followup = queue.enqueue(app_user_id=owner.id, work_kind=AnkiUserSyncWorkKind.MEDIA)
            queue.complete_failure(claimed, AnkiUserSyncFailure("offline", "transport", "NetworkError", True))
            # New service instances follow the persisted surviving job, not the old id.
            service = UserSyncStatusService(SqliteUserSyncStatusReader(users.database))
            self.assertTrue(service.for_discord_user(123, mutation_id="owned-receipt").pending)
            active = queue.claim_foreground_media(followup.id, app_user_id=owner.id)
            queue.complete_success(active, registration_payload_json=None)
            before = queue.list_jobs()
            for _ in range(3):
                self.assertEqual(service.for_discord_user(123, mutation_id="owned-receipt").state, "synchronized")
                self.assertEqual(service.for_discord_user(123).state, "synchronized")
            self.assertEqual(queue.list_jobs(), before)
            users.identities.update_user(owner.id, "Owner", status="disabled")
            self.assertIsNone(service.for_discord_user(123, mutation_id="owned-receipt"))

    def test_terminal_media_failure_remains_distinct_from_collection_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            users = self.template.copy(Path(directory) / "users.sqlite3")
            user = users.identities.create_user("Owner")
            users.identities.add_identity(user.id, "discord", "123")
            users.accounts.upsert_account(replace(_account(user.id), sync_status="media_failed"))
            service = UserSyncStatusService(SqliteUserSyncStatusReader(users.database))
            status = service.for_discord_user(123)
            self.assertEqual(status.state, "media_failed")
            self.assertFalse(status.pending)
