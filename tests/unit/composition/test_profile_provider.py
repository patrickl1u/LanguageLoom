"""Tests for profile and profile-scoped Anki dependency composition."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from anki_builder_app.composition.context import (
    AnkiRequestOperationIdentity,
    DiscordRequestContext,
)
from anki_builder_app.anki_runtime import AnkiProfileLoadMode
from anki_builder_app.anki_runtime.models import AnkiOperationContext, AnkiOperationAccessMode
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.observability.audit import AuditContext
from anki_builder_app.composition.profile_provider import ProfileProvider
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.interfaces.discord.permissions import AnkiAccessPolicy
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.users import AnkiAccount


class ProfileProviderTests(unittest.TestCase):
    """Verify profile dependencies share configured storage and runtime targets."""

    def test_profile_storage_and_sync_repositories_share_one_database(self) -> None:
        with TemporaryDirectory() as temp_dir:
            config = load_app_config(values={"ANKI_BUILDER_RUNTIME_DIR": temp_dir})
            provider = ProfileProvider()
            canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            database = provider.runtime_database(config)
            identities = provider.user_identity_repository(database)
            accounts = provider.anki_account_repository(database)
            targets = provider.study_target_repository(database)
            unit_of_work = provider.canonical_unit_of_work_factory(database)
            profiles = provider.profile_repository(
                identities,
                accounts,
                targets,
                unit_of_work,
            )
            queue = provider.anki_user_sync_queue_repository(database)
            workflow = provider.anki_user_sync_workflow(
                accounts,
                profiles,
                queue,
            )

            expected_path = Path(temp_dir) / "profiles.sqlite3"
            self.assertEqual(database.path, expected_path)
            self.assertEqual(queue.path, expected_path)
            self.assertIs(workflow.accounts, accounts)
            self.assertIs(workflow.profiles, profiles)
            self.assertIs(workflow.queue, queue)

    def test_profile_resolver_and_gateway_factory_use_configured_defaults(self) -> None:
        with TemporaryDirectory() as temp_dir:
            config = load_app_config(
                values={
                    "ANKI_BUILDER_RUNTIME_DIR": temp_dir,
                    "ANKI_CONNECT_URL": "http://configured-anki:8765",
                    "ANKI_DRY_RUN": "true",
                }
            )
            provider = ProfileProvider()
            canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            database = provider.runtime_database(config)
            identities = provider.user_identity_repository(database)
            accounts = provider.anki_account_repository(database)
            profiles = provider.profile_repository(
                identities,
                accounts,
                provider.study_target_repository(database),
                provider.canonical_unit_of_work_factory(database),
            )
            resolver = provider.profile_resolver(profiles, config.bot)
            profile = resolver.resolve()
            http_client = Mock()
            gateway_factory = provider.anki_gateway_client_factory(
                config.bot,
                http_client,
            )
            runtime_workflow = provider.anki_runtime_profile_workflow(
                gateway_factory,
                identities,
                accounts,
                DiscordRequestContext(user_id=123),
            )

            self.assertIs(resolver.repository, profiles)
            self.assertEqual(profile.anki_runtime_id, "primary")
            self.assertEqual(
                gateway_factory.gateway_url,
                "http://127.0.0.1:8790",
            )
            self.assertEqual(gateway_factory.timeout_seconds, 60.0)
            self.assertIs(gateway_factory.http_client, http_client)
            self.assertTrue(gateway_factory.dry_run)
            self.assertIs(runtime_workflow.gateway, gateway_factory)
            self.assertIs(runtime_workflow.identities, identities)
            self.assertIs(runtime_workflow.accounts, accounts)
            self.assertEqual(runtime_workflow.context.user_id, 123)

    def test_owned_operation_carries_the_accounts_stored_sync_state(self) -> None:
        provider = ProfileProvider()
        profile = StudyProfile(
            profile_id="owned-ja",
            display_name="Japanese",
            anki_runtime_id="primary",
            deck_name="Japanese",
            model_name="Japanese Model",
            owner_user_id=123,
        )
        account = AnkiAccount(
            account_id="account-7",
            app_user_id=7,
            display_label="Personal Anki",
            anki_runtime_id="primary",
            anki_profile_name="AnkiBuilderUser-123",
            registration_status="registered",
            sync_status="idle",
            last_sync_at="",
            last_sync_error="",
            registration_payload_json=(
                '{"hostNum":4,"syncKey":"stored-key"}'
            ),
            created_at="",
            updated_at="",
        )
        identities = Mock()
        identities.user_for_identity.return_value = SimpleNamespace(id=7)
        accounts = Mock()
        accounts.account_for_user.return_value = account

        operation = provider.anki_operation_context(
            profile,
            DiscordRequestContext(
                user_id=123,
                operation_name="add_card",
            ),
            AnkiRequestOperationIdentity("request-1"),
            identities,
            accounts,
            AnkiAccessPolicy(identities, accounts),
        )

        self.assertEqual(
            operation.profile_sync_state,
            {"hostNum": 4, "syncKey": "stored-key"},
        )
        self.assertEqual(operation.account_id, "account-7")
        self.assertIs(
            operation.profile_load_mode,
            AnkiProfileLoadMode.EXISTING_ONLY,
        )

    def test_request_client_session_does_not_provision_anki_resources(self) -> None:
        provider = ProfileProvider()
        operation = SimpleNamespace(operation_id="request-1")
        client = Mock()
        gateway = _RecordingGateway(client)

        admission = provider.anki_admission_budget(DiscordRequestContext())
        session = provider.anki_session_client(operation, gateway, admission)
        self.assertIs(next(session), client)
        self.assertEqual(client.mock_calls, [])
        with self.assertRaises(StopIteration):
            next(session)

        self.assertEqual(gateway.operations, [operation])
        self.assertEqual(gateway.events, ["open", "close"])
        self.assertEqual(client.mock_calls, [])


    def test_preview_repository_session_is_explicitly_read_only_without_sync(self) -> None:
        provider = ProfileProvider()
        operation = AnkiOperationContext(
            operation_id="preview-read", operation_name="card-status", runtime_id="primary",
            profile_name="SyntheticProfile", account_id="synthetic-account", app_user_id=1,
            actor_user_id=123, profile_id="synthetic-profile",
        )
        client = Mock()
        gateway = _RecordingGateway(client)
        profile = StudyProfile(
            profile_id="synthetic-profile", display_name="Synthetic", anki_runtime_id="primary",
            deck_name="SyntheticDeck", model_name="SyntheticModel", owner_user_id=123,
        )
        sessions = provider.read_only_anki_repository_sessions(
            profile, ChineseVocabTemplate(), gateway, operation, Mock(),
            AuditContext(operation_id=operation.operation_id), provider.anki_admission_budget(DiscordRequestContext()),
        )
        with sessions.open() as repository:
            self.assertFalse(repository.sync_after_write)
            self.assertEqual(client.mock_calls, [])
        self.assertIs(gateway.operations[0].access_mode, AnkiOperationAccessMode.READ_ONLY)
        self.assertIs(operation.access_mode, AnkiOperationAccessMode.NORMAL)
        self.assertEqual(gateway.events, ["open", "close"])


class _RecordingGateway:
    def __init__(self, client: Mock) -> None:
        self.client = client
        self.events: list[str] = []
        self.operations: list[object] = []

    @contextmanager
    def open_session(self, operation, *, admission):
        self.operations.append(operation)
        self.events.append("open")
        try:
            yield self.client
        finally:
            self.events.append("close")


if __name__ == "__main__":
    unittest.main()
