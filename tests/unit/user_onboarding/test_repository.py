"""Tests for admin-approved multi-user onboarding."""

from __future__ import annotations

from tests.helpers.canonical_users import (
    CanonicalUserAdapters,
    canonical_user_adapters,
)

import sqlite3
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.study_targets.defaults import (
    LanguageProfileDefaults,
    default_study_target_defaults,
)
from anki_builder_app.user_onboarding.repository import OnboardingRepository
from anki_builder_app.user_onboarding.models import OnboardingRequest
from anki_builder_app.user_onboarding.service import OnboardingService
from anki_builder_app.user_sync.models import AnkiUserSyncWorkKind
from anki_builder_app.users import AnkiAccount, AnkiRuntime


class OnboardingTests(unittest.TestCase):
    def test_request_approval_claim_and_browser_session_are_identity_bound(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users, service = _services(temp_dir)
            repository = service.repository

            requested = repository.request_access(
                discord_user_id=123,
                display_name="Study User",
            )
            duplicate = repository.request_access(
                discord_user_id=123,
                display_name="Study User",
            )
            admin = users.identities.ensure_user_for_identity(
                "discord",
                "999",
                "Admin",
            )
            approved = repository.approve(
                app_user_id=requested.app_user_id,
                approved_by_app_user_id=admin.id,
            )
            token = repository.issue_claim(
                app_user_id=requested.app_user_id,
                ttl_seconds=900,
            )
            browser = repository.redeem_claim(
                token,
                session_ttl_seconds=3600,
            )

            self.assertEqual(requested.app_user_id, duplicate.app_user_id)
            self.assertEqual(approved.status, "approved")
            self.assertEqual(browser.request.discord_user_id, 123)
            self.assertEqual(
                repository.resolve_browser_session(browser.cookie_value),
                browser.request,
            )
            self.assertTrue(
                repository.validate_csrf(
                    browser.request.app_user_id,
                    browser.csrf_token,
                )
            )
            with self.assertRaisesRegex(PermissionError, "invalid or expired"):
                repository.redeem_claim(token, session_ttl_seconds=3600)
            with sqlite3.connect(users.database.path) as connection:
                persisted_secrets = connection.execute(
                    """
                    SELECT claim_token_hash, browser_session_hash,
                           csrf_token_hash
                    FROM user_onboarding_requests
                    WHERE app_user_id = ?
                    """,
                    (requested.app_user_id,),
                ).fetchone()

            self.assertEqual(persisted_secrets[0], "")
            self.assertNotIn(token.partition(".")[2], persisted_secrets)
            self.assertNotIn(
                browser.cookie_value.partition(".")[2],
                persisted_secrets,
            )
            self.assertNotIn(browser.csrf_token, persisted_secrets)
            self.assertTrue(
                all(len(value) == 64 for value in persisted_secrets[1:])
            )

    def test_initial_language_registration_and_sync_completion_are_durable(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users, service = _services(temp_dir)
            repository = service.repository
            requested = repository.request_access(
                discord_user_id=123,
                display_name="Study User",
            )
            admin = users.identities.ensure_user_for_identity("discord", "999", "Admin")
            repository.approve(
                app_user_id=requested.app_user_id,
                approved_by_app_user_id=admin.id,
            )
            configured_defaults = LanguageProfileDefaults(
                language_pack_id="configured-japanese",
                card_template_id="configured-template",
                source_language="fr",
                target_language="ja",
                deck_name="Configured Deck",
                model_name="Configured Model",
                display_name="Configured Japanese",
            )

            configuring = repository.select_language(
                app_user_id=requested.app_user_id,
                defaults=configured_defaults,
                deck_name="",
                anki_runtime_id=service.bot_config.anki_runtime_id,
            )
            account = users.accounts.account_for_user(requested.app_user_id)
            target = users.targets.target_by_id(configuring.target_id)

            self.assertEqual(configuring.status, "configuring")
            self.assertEqual(account.anki_profile_name, "AnkiBuilderUser-123")
            self.assertEqual(account.registration_status, "unregistered")
            self.assertEqual(target.display_name, "Configured Japanese")
            self.assertEqual(target.deck_name, "Configured Deck")
            self.assertEqual(target.model_name, "Configured Model")
            self.assertEqual(target.source_language, "fr")
            self.assertEqual(target.target_language, "ja")
            self.assertEqual(target.language_pack_id, "configured-japanese")
            self.assertEqual(target.card_template_id, "configured-template")
            self.assertFalse(target.enabled)

            registered, job = service.complete_registration(
                app_user_id=requested.app_user_id,
                registration_payload={"syncKey": "private-key", "hostNum": 4},
                registration_session_id=_finishing_registration(
                    users, requested.app_user_id,
                ),
            )
            syncing = repository.request_by_app_user_id(requested.app_user_id)
            selected = users.targets.selected_target(requested.app_user_id)

            self.assertEqual(registered.registration_status, "syncing")
            self.assertNotEqual(registered.anki_profile_name, account.anki_profile_name)
            self.assertTrue(registered.anki_profile_name.startswith("AnkiBuilderAccount-"))
            self.assertEqual(job.status, "pending")
            self.assertEqual(syncing.status, "syncing")
            self.assertEqual(selected.target_id, target.target_id)
            self.assertTrue(users.targets.target_by_id(target.target_id).enabled)

            claimed = service.queue.claim_next()
            self.assertIsNotNone(claimed)
            service.queue.complete_success(
                claimed,
                registration_payload_json='{"syncKey":"refreshed"}',
            )
            completed = repository.request_by_app_user_id(requested.app_user_id)

            self.assertEqual(completed.status, "completed")
            self.assertEqual(
                users.accounts.account_for_user(requested.app_user_id).registration_status,
                "registered",
            )

    def test_denied_request_cannot_issue_a_claim(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users, service = _services(temp_dir)
            repository = service.repository
            requested = repository.request_access(
                discord_user_id=123,
                display_name="Study User",
            )
            admin = users.identities.ensure_user_for_identity("discord", "999", "Admin")

            denied = repository.deny(
                app_user_id=requested.app_user_id,
                approved_by_app_user_id=admin.id,
            )

            self.assertEqual(denied.status, "denied")
            with self.assertRaisesRegex(ValueError, "not approved"):
                repository.issue_claim(
                    app_user_id=requested.app_user_id,
                    ttl_seconds=900,
                )

    def test_repository_reports_missing_invalid_and_expired_capabilities(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users, service = _services(temp_dir)
            repository = service.repository
            self.assertIsNone(repository.request_for_discord_user(404))
            no_request = users.identities.ensure_user_for_identity(
                "discord",
                "405",
                "No Request",
            )
            self.assertIsNone(repository.request_for_discord_user(405))
            with self.assertRaisesRegex(LookupError, "not found"):
                repository.request_by_app_user_id(no_request.id)

            requested = repository.request_access(
                discord_user_id=123,
                display_name="Old Name",
            )
            renamed = repository.request_access(
                discord_user_id=123,
                display_name="New Name",
            )
            admin = users.identities.ensure_user_for_identity("discord", "999", "Admin")
            repository.approve(
                app_user_id=requested.app_user_id,
                approved_by_app_user_id=admin.id,
            )
            token = repository.issue_claim(
                app_user_id=requested.app_user_id,
                ttl_seconds=60,
            )
            with sqlite3.connect(users.database.path) as connection:
                connection.execute(
                    """
                    UPDATE user_onboarding_requests
                    SET claim_expires_at = 0
                    WHERE app_user_id = ?
                    """,
                    (requested.app_user_id,),
                )

            with self.assertRaisesRegex(ValueError, "invalid onboarding token"):
                repository.redeem_claim("bad", session_ttl_seconds=300)
            with self.assertRaisesRegex(PermissionError, "expired"):
                repository.redeem_claim(token, session_ttl_seconds=300)

            self.assertEqual(renamed.display_name, "New Name")
            self.assertEqual(len(repository.list_requests()), 1)
            self.assertIsNone(repository.resolve_browser_session("bad"))
            self.assertIsNone(
                repository.resolve_browser_session(
                    f"{requested.app_user_id}.wrong"
                )
            )
            self.assertFalse(repository.validate_csrf(requested.app_user_id, "bad"))
            with self.assertRaisesRegex(ValueError, "awaiting approval"):
                repository.approve(
                    app_user_id=requested.app_user_id,
                    approved_by_app_user_id=admin.id,
                )

    def test_language_selection_reuses_target_and_rejects_wrong_runtime(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users, service = _services(temp_dir)
            repository = service.repository
            requested = repository.request_access(
                discord_user_id=123,
                display_name="Study User",
            )
            with self.assertRaisesRegex(PermissionError, "not approved"):
                repository.select_language(
                    app_user_id=requested.app_user_id,
                    defaults=_defaults("chinese"),
                    deck_name="",
                    anki_runtime_id=service.bot_config.anki_runtime_id,
                )
            admin = users.identities.ensure_user_for_identity("discord", "999", "Admin")
            repository.approve(
                app_user_id=requested.app_user_id,
                approved_by_app_user_id=admin.id,
            )
            first = repository.select_language(
                app_user_id=requested.app_user_id,
                defaults=_defaults("chinese"),
                deck_name="Chinese Personal",
                anki_runtime_id=service.bot_config.anki_runtime_id,
            )
            repeated = repository.select_language(
                app_user_id=requested.app_user_id,
                defaults=_defaults("chinese"),
                deck_name="Ignored Replacement",
                anki_runtime_id=service.bot_config.anki_runtime_id,
            )
            self.assertEqual(repeated.target_id, first.target_id)
            self.assertEqual(
                users.targets.target_by_id(first.target_id).deck_name,
                "Chinese Personal",
            )

            users.runtimes.configure_runtime(
                AnkiRuntime(
                    runtime_id="secondary",
                    display_name="Secondary",
                    anki_connect_url="http://secondary:8765",
                    enabled=True,
                    created_at="",
                    updated_at="",
                )
            )
            account = users.accounts.account_for_user(requested.app_user_id)
            users.accounts.upsert_account(
                replace(account, anki_runtime_id="secondary")
            )
            with self.assertRaisesRegex(PermissionError, "changed or was replaced"):
                repository.select_language(
                    app_user_id=requested.app_user_id,
                    defaults=_defaults("japanese"),
                    deck_name="Japanese",
                    anki_runtime_id=service.bot_config.anki_runtime_id,
                )

    def test_registration_requires_configured_account_and_target(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users, service = _services(temp_dir)
            repository = service.repository
            requested = repository.request_access(
                discord_user_id=123,
                display_name="Study User",
            )
            with self.assertRaisesRegex(PermissionError, "not ready"):
                repository.complete_registration_and_enqueue(
                    app_user_id=requested.app_user_id,
                    registration_payload={"syncKey": "key"},
                )
            admin = users.identities.ensure_user_for_identity("discord", "999", "Admin")
            repository.approve(
                app_user_id=requested.app_user_id,
                approved_by_app_user_id=admin.id,
            )
            configuring = repository.select_language(
                app_user_id=requested.app_user_id,
                defaults=_defaults("japanese"),
                deck_name="Japanese",
                anki_runtime_id=service.bot_config.anki_runtime_id,
            )
            with sqlite3.connect(users.database.path) as connection:
                connection.execute(
                    "DELETE FROM study_targets WHERE target_id = ?",
                    (configuring.target_id,),
                )
            with self.assertRaisesRegex(LookupError, "target is missing"):
                repository.complete_registration_and_enqueue(
                    app_user_id=requested.app_user_id,
                    registration_payload={"syncKey": "key"},
                )
            self.assertEqual(
                users.accounts.account_for_user(requested.app_user_id).registration_status,
                "unregistered",
            )

    def test_registration_and_initial_queue_insert_roll_back_together(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users, service = _services(temp_dir)
            repository = service.repository
            requested = repository.request_access(
                discord_user_id=123,
                display_name="Study User",
            )
            admin = users.identities.ensure_user_for_identity("discord", "999", "Admin")
            repository.approve(
                app_user_id=requested.app_user_id,
                approved_by_app_user_id=admin.id,
            )
            configuring = repository.select_language(
                app_user_id=requested.app_user_id,
                defaults=_defaults("japanese"),
                deck_name="Japanese",
                anki_runtime_id=service.bot_config.anki_runtime_id,
            )

            with patch.object(
                SqliteAnkiUserSyncQueueRepository,
                "enqueue_in_transaction",
                side_effect=RuntimeError("queue unavailable"),
            ):
                with self.assertRaisesRegex(RuntimeError, "queue unavailable"):
                    service.complete_registration(
                        app_user_id=requested.app_user_id,
                        registration_payload={"syncKey": "key"},
                        registration_session_id=_finishing_registration(
                            users, requested.app_user_id,
                        ),
                    )

            account = users.accounts.account_for_user(requested.app_user_id)
            target = users.targets.target_by_id(configuring.target_id)
            request = repository.request_by_app_user_id(requested.app_user_id)
            self.assertEqual(account.registration_status, "unregistered")
            self.assertFalse(target.enabled)
            self.assertEqual(request.status, "configuring")
            self.assertEqual(service.queue.list_jobs(), [])

    def test_language_selection_never_replaces_a_registered_account(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users, service = _services(temp_dir)
            requested = _approved_request(users, service)
            imported = users.accounts.upsert_account(
                AnkiAccount(
                    account_id=f"user-{requested.app_user_id}",
                    app_user_id=requested.app_user_id,
                    display_label="Settings Import",
                    anki_runtime_id=service.bot_config.anki_runtime_id,
                    anki_profile_name="ImportedProfile",
                    registration_status="registered",
                    sync_status="succeeded",
                    last_sync_at="2026-08-23 12:00:00",
                    last_sync_error="",
                    registration_payload_json='{"syncKey":"imported"}',
                    created_at="",
                    updated_at="",
                )
            )

            with self.assertRaisesRegex(PermissionError, "cannot replace"):
                service.select_language(
                    app_user_id=requested.app_user_id,
                    language_pack_id="chinese",
                    deck_name="Chinese",
                )

            self.assertEqual(
                users.accounts.account_for_user(requested.app_user_id),
                imported,
            )
            self.assertEqual(
                service.repository.request_by_app_user_id(requested.app_user_id).status,
                "approved",
            )
            self.assertEqual(users.targets.list_targets(include_disabled=True), [])
            self.assertEqual(service.queue.list_jobs(), [])

    def test_registration_rejects_credential_change_and_account_publish_race(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            users, service = _services(temp_dir)
            requested, target_id = _configured_request(users, service)
            account = users.accounts.account_for_user(requested.app_user_id)
            changed = users.accounts.upsert_account(
                replace(
                    account,
                    registration_status="registered",
                    registration_payload_json='{"syncKey":"settings-import"}',
                )
            )

            with self.assertRaisesRegex(PermissionError, "changed or was replaced"):
                service.complete_registration(
                    app_user_id=requested.app_user_id,
                    registration_payload={"syncKey": "onboarding"},
                    registration_session_id=_finishing_registration(
                        users, requested.app_user_id,
                    ),
                )

            self.assertEqual(
                users.accounts.account_for_user(requested.app_user_id),
                changed,
            )
            _assert_unpublished(self, users, service, requested.app_user_id, target_id)

        with TemporaryDirectory() as temp_dir:
            users, service = _services(temp_dir)
            requested, target_id = _configured_request(users, service)
            expected = users.accounts.account_for_user(requested.app_user_id)
            replacement = replace(
                expected,
                display_label="Concurrent Settings Import",
                anki_profile_name="ConcurrentProfile",
                registration_status="registered",
                registration_payload_json='{"syncKey":"concurrent"}',
            )
            original_read = users.accounts.account_for_user

            def replace_after_resolve(app_user_id: int) -> AnkiAccount | None:
                resolved = original_read(app_user_id)
                users.accounts.upsert_account(replacement)
                return resolved

            with patch.object(
                users.accounts,
                "account_for_user",
                side_effect=replace_after_resolve,
            ):
                with self.assertRaisesRegex(PermissionError, "changed"):
                    service.complete_registration(
                        app_user_id=requested.app_user_id,
                        registration_payload={"syncKey": "onboarding"},
                        registration_session_id=_finishing_registration(
                            users, requested.app_user_id,
                        ),
                    )

            self.assertEqual(
                users.accounts.account_for_user(requested.app_user_id).display_label,
                "Concurrent Settings Import",
            )
            _assert_unpublished(self, users, service, requested.app_user_id, target_id)

    def test_registration_observes_collection_and_recovery_fences(self) -> None:
        cases = ("active_lease", "armed", "blocked", "mutation_recovery")
        for case in cases:
            with self.subTest(case=case), TemporaryDirectory() as temp_dir:
                users, service = _services(temp_dir)
                requested, target_id = _configured_request(users, service)
                app_user_id = requested.app_user_id
                if case == "active_lease":
                    service.queue.enqueue(app_user_id=app_user_id)
                    self.assertIsNotNone(service.queue.claim_next())
                    expected_message = "synchronization is active"
                elif case == "mutation_recovery":
                    service.queue.enqueue(
                        app_user_id=app_user_id,
                        work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                    )
                    expected_message = "mutation recovery is pending"
                else:
                    with sqlite3.connect(users.database.path) as connection:
                        connection.execute(
                            """
                            INSERT INTO anki_mutation_outcomes (
                                mutation_id, app_user_id, operation_name,
                                commit_state, sync_state
                            ) VALUES (?, ?, 'onboarding-test', ?, ?)
                            """,
                            (
                                f"mutation-{case}",
                                app_user_id,
                                "armed" if case == "armed" else "committed",
                                "pending" if case == "armed" else "blocked",
                            ),
                        )
                    expected_message = "mutation is unresolved"

                before_jobs = service.queue.list_jobs()
                with self.assertRaisesRegex(RuntimeError, expected_message):
                    service.complete_registration(
                        app_user_id=app_user_id,
                        registration_payload={"syncKey": "onboarding"},
                        registration_session_id=_finishing_registration(
                            users, app_user_id,
                        ),
                    )

                self.assertEqual(service.queue.list_jobs(), before_jobs)
                _assert_unpublished(self, users, service, app_user_id, target_id)

    def test_discord_service_reports_each_state_and_retry_contract(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users, service = _services(temp_dir)
            repository = service.repository
            requested = repository.request_access(
                discord_user_id=123,
                display_name="Study User",
            )
            admin = users.identities.ensure_user_for_identity("discord", "999", "Admin")
            repository.approve(
                app_user_id=requested.app_user_id,
                approved_by_app_user_id=admin.id,
            )

            approved = service.request_link(
                discord_user_id=123,
                display_name="Study User",
            )
            self.assertTrue(approved.url.startswith("http://anki-setup/claim/"))
            with self.assertRaisesRegex(PermissionError, "not ready"):
                service.retry_sync(app_user_id=requested.app_user_id)

            repository.select_language(
                app_user_id=requested.app_user_id,
                defaults=_defaults("chinese"),
                deck_name="Chinese",
                anki_runtime_id=service.bot_config.anki_runtime_id,
            )
            service.complete_registration(
                app_user_id=requested.app_user_id,
                registration_payload={"syncKey": "key"},
                registration_session_id=_finishing_registration(
                    users, requested.app_user_id,
                ),
            )
            syncing = service.request_link(
                discord_user_id=123,
                display_name="Study User",
            )
            retried = service.retry_sync(app_user_id=requested.app_user_id)
            self.assertIn("syncing", syncing.message)
            self.assertEqual(retried.status, "pending")

            claimed = service.queue.claim_next()
            service.queue.complete_success(
                claimed,
                registration_payload_json='{"syncKey":"after"}',
            )
            completed = service.request_link(
                discord_user_id=123,
                display_name="Study User",
            )
            self.assertIn("ready", completed.message)

            denied_request = repository.request_access(
                discord_user_id=124,
                display_name="Denied",
            )
            repository.deny(
                app_user_id=denied_request.app_user_id,
                approved_by_app_user_id=admin.id,
            )
            denied = service.request_link(
                discord_user_id=124,
                display_name="Denied",
            )
            self.assertIn("not approved", denied.message)

    def test_discord_service_requires_approval_for_every_user(self) -> None:
        with TemporaryDirectory() as temp_dir:
            _users, service = _services(temp_dir)

            first = service.request_link(
                discord_user_id=111111111111111111,
                display_name="Existing User",
            )
            pending = service.request_link(
                discord_user_id=123,
                display_name="Study User",
            )

            self.assertIn("awaiting administrator approval", first.message)
            self.assertFalse(first.url)
            self.assertIn("awaiting administrator approval", pending.message)
            self.assertFalse(pending.url)

    def test_self_service_approves_new_user_unless_private_admission_is_paused(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users, service = _services(
                temp_dir,
                public_base_url="https://anki-setup",
                self_service_enabled=True,
            )
            issued = service.request_link(
                discord_user_id=123, display_name="Study User",
            )
            request = service.repository.request_for_discord_user(123)
            self.assertEqual(request.status, "approved")
            self.assertTrue(issued.url.startswith("https://anki-setup/claim/"))
            replay = service.request_link(
                discord_user_id=123, display_name="Study User",
            )
            self.assertTrue(replay.url.startswith("https://anki-setup/claim/"))

            service.repository.set_admission_paused(True)
            paused = service.request_link(
                discord_user_id=124, display_name="Waiting User",
            )
            paused_request = service.repository.request_for_discord_user(124)
            self.assertTrue(service.admission_paused())
            self.assertEqual(paused_request.status, "requested")
            self.assertFalse(paused.url)
            self.assertIn("temporarily paused", paused.message)

            service.repository.set_admission_paused(False)
            resumed = service.request_link(
                discord_user_id=124, display_name="Waiting User",
            )
            self.assertFalse(service.admission_paused())
            self.assertTrue(resumed.url)
            self.assertEqual(
                service.repository.request_for_discord_user(124).status,
                "approved",
            )

            denied_request = service.repository.request_access(
                discord_user_id=125, display_name="Denied User",
            )
            service.repository.deny(
                app_user_id=denied_request.app_user_id,
                approved_by_app_user_id=None,
            )
            denied = service.request_link(
                discord_user_id=125, display_name="Denied User",
            )
            self.assertIn("not approved", denied.message)
            self.assertEqual(
                service.repository.request_for_discord_user(125).status,
                "denied",
            )

    def test_discord_service_rejects_approved_links_when_tailnet_is_disabled(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            users, service = _services(temp_dir, public_base_url="")
            requested = service.repository.request_access(
                discord_user_id=123,
                display_name="Study User",
            )
            admin = users.identities.ensure_user_for_identity("discord", "999", "Admin")
            service.repository.approve(
                app_user_id=requested.app_user_id,
                approved_by_app_user_id=admin.id,
            )

            with self.assertRaisesRegex(RuntimeError, "not configured"):
                service.request_link(
                    discord_user_id=123,
                    display_name="Study User",
                )


def _services(
    temp_dir: str,
    *,
    public_base_url: str = "http://anki-setup",
    self_service_enabled: bool = False,
) -> tuple[CanonicalUserAdapters, OnboardingService]:
    config = load_app_config(
        values={
            "ANKI_BUILDER_RUNTIME_DIR": temp_dir,
            "ANKI_ONBOARDING_PUBLIC_BASE_URL": public_base_url,
            "ANKI_ONBOARDING_SELF_SERVICE_ENABLED": str(self_service_enabled).lower(),
        }
    )
    users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
    users.runtimes.configure_runtime(
        AnkiRuntime(
            runtime_id=config.bot.anki_runtime_id,
            display_name="Primary",
            anki_connect_url="http://anki:8765",
            enabled=True,
            created_at="",
            updated_at="",
        )
    )
    queue = SqliteAnkiUserSyncQueueRepository(users.database)
    repository = OnboardingRepository(
        users.database,
        users.identities,
        users.accounts,
        queue,
    )
    service = OnboardingService(
        repository=repository,
        accounts=users.accounts,
        queue=queue,
        unit_of_work=users.unit_of_work,
        onboarding_config=config.onboarding,
        bot_config=config.bot,
        target_defaults=config.study_target_defaults,
    )
    return users, service


def _defaults(language_pack_id: str) -> LanguageProfileDefaults:
    return default_study_target_defaults().for_language(language_pack_id)


def _approved_request(
    users: CanonicalUserAdapters,
    service: OnboardingService,
) -> OnboardingRequest:
    request = service.repository.request_access(
        discord_user_id=123,
        display_name="Study User",
    )
    admin = users.identities.ensure_user_for_identity("discord", "999", "Admin")
    return service.repository.approve(
        app_user_id=request.app_user_id,
        approved_by_app_user_id=admin.id,
    )


def _configured_request(
    users: CanonicalUserAdapters,
    service: OnboardingService,
) -> tuple[OnboardingRequest, str]:
    approved = _approved_request(users, service)
    service.select_language(
        app_user_id=approved.app_user_id,
        language_pack_id="chinese",
        deck_name="Chinese",
    )
    configured = service.repository.request_by_app_user_id(approved.app_user_id)
    return configured, configured.target_id


def _assert_unpublished(
    test: unittest.TestCase,
    users: CanonicalUserAdapters,
    service: OnboardingService,
    app_user_id: int,
    target_id: str,
) -> None:
    request = service.repository.request_by_app_user_id(app_user_id)
    target = users.targets.target_by_id(target_id)
    test.assertEqual(request.status, "configuring")
    test.assertIsNotNone(target)
    test.assertFalse(target.enabled)
    test.assertFalse(target.default_for_language)
    test.assertIsNone(users.targets.selected_target(app_user_id))


def _finishing_registration(
    users: CanonicalUserAdapters, app_user_id: int,
) -> str:
    with users.database.connect() as connection:
        sequence = int(connection.execute(
            "SELECT COUNT(*) FROM web_registration_sessions"
        ).fetchone()[0]) + 1
        session_id = f"onboarding-session-{sequence}"
        instance_id = f"onboarding-instance-{sequence}"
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
            ) VALUES (?, 'browser', ?, ?, 'token', 'finishing',
                      CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """,
            (session_id, app_user_id, instance_id),
        )
        connection.execute(
            """
            INSERT INTO web_registration_admissions (
                id, app_user_id, web_session_id, status, instance_id,
                session_id, created_at, last_seen_at, accepted_at
            ) VALUES (?, ?, 'browser', 'signing_in', ?, ?,
                      CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """,
            (f"onboarding-admission-{sequence}", app_user_id, instance_id, session_id),
        )
    return session_id


if __name__ == "__main__":
    unittest.main()
