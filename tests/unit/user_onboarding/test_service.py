"""Tests for onboarding application orchestration."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Iterator
import unittest

from anki_builder_app.configuration.runtime import BotConfig
from anki_builder_app.study_targets.defaults import (
    LanguageProfileDefaults,
    StudyTargetDefaults,
    default_study_target_defaults,
)
from anki_builder_app.user_onboarding.models import OnboardingRequest
from anki_builder_app.user_onboarding.config import OnboardingConfig
from anki_builder_app.user_onboarding.service import OnboardingService
from anki_builder_app.user_sync.models import AnkiUserSyncQueueJob
from anki_builder_app.users import AnkiAccount


class OnboardingServiceTests(unittest.TestCase):
    def test_request_link_maps_every_persisted_state(self) -> None:
        expected = {
            "requested": "awaiting administrator approval",
            "denied": "not approved",
            "syncing": "syncing and provisioning",
            "completed": "ready",
        }
        for status, message in expected.items():
            with self.subTest(status=status):
                repository = _Repository(_request(status))
                service = _service(repository)

                result = service.request_link(
                    discord_user_id=7,
                    display_name="Study User",
                )

                self.assertIn(message, result.message)
                self.assertFalse(result.url)
                self.assertEqual(repository.claims, [])

    def test_approved_request_issues_tailnet_claim(self) -> None:
        repository = _Repository(_request("approved"))
        service = _service(repository)

        approved = service.request_link(
            discord_user_id=7,
            display_name="Study User",
        )
        self.assertEqual(
            approved.url,
            "https://onboarding.example/claim/7.claim",
        )
        self.assertEqual(repository.claims, [(7, 300)])

    def test_approved_request_requires_configured_tailnet_url(self) -> None:
        repository = _Repository(_request("approved"))
        service = _service(repository, public_base_url="")

        with self.assertRaisesRegex(RuntimeError, "not configured"):
            service.request_link(
                discord_user_id=7,
                display_name="Study User",
            )

        self.assertEqual(repository.claims, [])

    def test_retry_requires_syncing_request_and_registered_account(self) -> None:
        repository = _Repository(_request("syncing"))
        queue = _Queue()
        service = _service(repository, queue=queue)

        result = service.retry_sync(app_user_id=7)

        self.assertIs(result, queue.result)
        self.assertEqual(queue.enqueued, [(7, 1)])

        repository.request = replace(repository.request, status="completed")
        with self.assertRaisesRegex(PermissionError, "not ready"):
            service.retry_sync(app_user_id=7)
        repository.request = replace(repository.request, status="syncing")
        repository.accounts.account = replace(
            repository.accounts.account,
            registration_status="unregistered",
        )
        with self.assertRaisesRegex(PermissionError, "not ready"):
            service.retry_sync(app_user_id=7)

    def test_language_selection_passes_injected_defaults_and_runtime_identity(
        self,
    ) -> None:
        repository = _Repository(_request("approved"))
        configured = LanguageProfileDefaults(
            language_pack_id="configured-japanese",
            card_template_id="configured-template",
            source_language="fr",
            target_language="ja",
            deck_name="Configured Deck",
            model_name="Configured Model",
            display_name="Configured Japanese",
        )
        service = _service(
            repository,
            target_defaults=StudyTargetDefaults(
                {"configured-japanese": configured}
            ),
        )

        service.select_language(
            app_user_id=7,
            language_pack_id=" CONFIGURED-JAPANESE ",
            deck_name="Japanese Personal",
        )

        self.assertEqual(
            repository.language_selections,
            [(7, configured, "Japanese Personal", "primary")],
        )


class _Repository:
    def __init__(self, request: OnboardingRequest) -> None:
        self.request = request
        self.claims: list[tuple[int, int]] = []
        self.language_selections: list[
            tuple[int, LanguageProfileDefaults, str, str]
        ] = []
        self.accounts = _Accounts(
            _account() if request.status == "syncing" else None
        )

    def request_access(
        self,
        *,
        discord_user_id: int,
        display_name: str,
    ) -> OnboardingRequest:
        if discord_user_id != self.request.discord_user_id:
            raise AssertionError(discord_user_id)
        if display_name != self.request.display_name:
            raise AssertionError(display_name)
        return self.request

    def issue_claim(self, *, app_user_id: int, ttl_seconds: int) -> str:
        self.claims.append((app_user_id, ttl_seconds))
        return f"{app_user_id}.claim"

    def request_by_app_user_id(self, app_user_id: int) -> OnboardingRequest:
        if app_user_id != self.request.app_user_id:
            raise AssertionError(app_user_id)
        return self.request

    def select_language(
        self,
        *,
        app_user_id: int,
        defaults: LanguageProfileDefaults,
        deck_name: str,
        anki_runtime_id: str,
    ) -> OnboardingRequest:
        self.language_selections.append(
            (
                app_user_id,
                defaults,
                deck_name,
                anki_runtime_id,
            )
        )
        return self.request


class _Accounts:
    def __init__(self, account: AnkiAccount | None) -> None:
        self.account = account

    def account_for_user(self, app_user_id: int) -> AnkiAccount | None:
        if app_user_id != 7:
            raise AssertionError(app_user_id)
        return self.account


class _Queue:
    def __init__(self) -> None:
        self.enqueued: list[tuple[int, int]] = []
        self.result = AnkiUserSyncQueueJob(
            id="job",
            app_user_id=7,
            status="pending",
            attempts=0,
            max_attempts=3,
            error_text="",
            profile_count=1,
            created_at="",
            updated_at="",
        )

    def enqueue(
        self,
        *,
        app_user_id: int,
        profile_count: int = 0,
        max_attempts: int = 3,
    ) -> AnkiUserSyncQueueJob:
        if max_attempts != 3:
            raise AssertionError(max_attempts)
        self.enqueued.append((app_user_id, profile_count))
        return self.result

    def has_active_lease(self, app_user_id: int) -> bool:
        return False

    def has_unfinished_mutation_recovery(self, app_user_id: int) -> bool:
        return False

    def has_unfinished_sync(self, app_user_id: int) -> bool:
        return False


class _MutationOutcomes:
    def has_unresolved_for_user(self, app_user_id: int) -> bool:
        return False


class _UnitOfWorkFactory:
    def __init__(self, repository: _Repository, queue: _Queue) -> None:
        self.repository = repository
        self.queue = queue

    @contextmanager
    def open(self) -> Iterator[object]:
        yield SimpleNamespace(
            onboarding=self.repository,
            accounts=self.repository.accounts,
            sync_queue=self.queue,
            mutation_outcomes=_MutationOutcomes(),
        )


def _service(
    repository: _Repository,
    *,
    queue: _Queue | None = None,
    public_base_url: str = "https://onboarding.example",
    target_defaults: StudyTargetDefaults | None = None,
) -> OnboardingService:
    resolved_queue = queue or _Queue()
    return OnboardingService(
        repository=repository,
        accounts=repository.accounts,
        queue=resolved_queue,
        unit_of_work=_UnitOfWorkFactory(repository, resolved_queue),
        onboarding_config=OnboardingConfig(
            host="127.0.0.1",
            port=8002,
            public_base_url=public_base_url,
            claim_ttl_seconds=300,
            browser_session_ttl_seconds=900,
            self_service_enabled=False,
        ),
        bot_config=_bot_config(),
        target_defaults=target_defaults or default_study_target_defaults(),
    )


def _bot_config() -> BotConfig:
    return BotConfig(
        discord_bot_token="token",
        anki_connect_url="http://anki:8765",
        anki_connect_timeout_seconds=60,
        anki_deck_name="Chinese",
        anki_model_name="Chinese JSON Vocab",
        discord_guild_id="",
        max_terms_per_command=20,
        image_map_path="",
        auto_add_channels=set(),
        auto_translate_channels=set(),
        deepl_api_key="",
        anki_dry_run=False,
    )


def _request(status: str) -> OnboardingRequest:
    return OnboardingRequest(
        app_user_id=7,
        discord_user_id=7,
        display_name="Study User",
        status=status,
        selected_language_pack_id="",
        target_id="",
        sync_status="",
        sync_error="",
    )


def _account() -> AnkiAccount:
    return AnkiAccount(
        account_id="user-7",
        app_user_id=7,
        display_label="Account",
        anki_runtime_id="primary",
        anki_profile_name="AnkiBuilderUser-7",
        registration_status="registered",
        sync_status="idle",
        last_sync_at="",
        last_sync_error="",
        registration_payload_json="{}",
        created_at="",
        updated_at="",
    )


if __name__ == "__main__":
    unittest.main()
