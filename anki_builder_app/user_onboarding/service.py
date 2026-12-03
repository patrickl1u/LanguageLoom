"""Application orchestration for approved onboarding."""

from __future__ import annotations

from urllib.parse import quote

from anki_builder_app.configuration.runtime import BotConfig
from anki_builder_app.persistence.unit_of_work import (
    CanonicalUnitOfWork,
    CanonicalUnitOfWorkFactory,
)
from anki_builder_app.study_targets.defaults import StudyTargetDefaults
from anki_builder_app.user_sync.models import AnkiUserSyncQueueJob
from anki_builder_app.user_sync.ports import AnkiUserSyncQueue
from anki_builder_app.users import AnkiAccount
from anki_builder_app.users.ports import AnkiAccountRepository

from .config import OnboardingConfig
from .models import OnboardingLinkResult, OnboardingRequest
from .ports import OnboardingWorkflowRepository
from .account_envelope import onboarding_account_envelope


class OnboardingService:
    """Coordinate Discord links, browser setup, and durable sync queueing."""

    def __init__(
        self,
        *,
        repository: OnboardingWorkflowRepository,
        accounts: AnkiAccountRepository,
        queue: AnkiUserSyncQueue,
        unit_of_work: CanonicalUnitOfWorkFactory,
        onboarding_config: OnboardingConfig,
        bot_config: BotConfig,
        target_defaults: StudyTargetDefaults,
    ) -> None:
        self.repository = repository
        self.accounts = accounts
        self.queue = queue
        self.unit_of_work = unit_of_work
        self.onboarding_config = onboarding_config
        self.bot_config = bot_config
        self.target_defaults = target_defaults

    def request_link(
        self,
        *,
        discord_user_id: int,
        display_name: str,
    ) -> OnboardingLinkResult:
        user_id = int(discord_user_id)
        request = self.repository.request_access(
            discord_user_id=user_id,
            display_name=display_name,
        )
        if request.status == "requested" and self.onboarding_config.self_service_enabled:
            with self.unit_of_work.open() as work:
                current = work.onboarding.request_by_app_user_id(request.app_user_id)
                if work.onboarding.admission_paused():
                    return OnboardingLinkResult(
                        "New Anki setup sessions are temporarily paused. Try again later."
                    )
                if current.status == "requested":
                    if work.accounts.account_for_user(request.app_user_id) is not None:
                        raise PermissionError(
                            "Onboarding cannot replace an existing Anki account."
                        )
                    request = work.onboarding.approve_self_service(
                        app_user_id=request.app_user_id,
                    )
                else:
                    request = current
        if request.status == "requested":
            return OnboardingLinkResult(
                "Your Anki setup request is awaiting administrator approval."
            )
        if request.status == "denied":
            return OnboardingLinkResult(
                "Your Anki setup request was not approved. Contact an administrator."
            )
        if request.status == "syncing":
            return OnboardingLinkResult(
                "Your Anki collection is syncing and provisioning."
            )
        if request.status == "completed":
            return OnboardingLinkResult(
                "Your Anki collection is ready. Use `/profile show` to confirm it."
            )
        if not self.onboarding_config.enabled:
            raise RuntimeError("Tailnet onboarding URL is not configured")
        claim = self.repository.issue_claim(
            app_user_id=request.app_user_id,
            ttl_seconds=self.onboarding_config.claim_ttl_seconds,
        )
        url = (
            f"{self.onboarding_config.public_base_url}/claim/"
            f"{quote(claim, safe='.')}"
        )
        return OnboardingLinkResult(
            "Open this private setup link to finish Anki setup.",
            url=url,
        )

    def admission_paused(self) -> bool:
        """Expose the durable admission latch to the private admin UI."""
        return self.repository.admission_paused()

    def complete_registration(
        self,
        *,
        app_user_id: int,
        registration_payload: object,
        registration_session_id: str,
    ) -> tuple[AnkiAccount, AnkiUserSyncQueueJob]:
        expected_account = self.accounts.account_for_user(app_user_id)
        with self.unit_of_work.open() as work:
            request = work.onboarding.request_by_app_user_id(app_user_id)
            require_onboarding_write_ready(work, app_user_id=app_user_id)
            _require_exact_onboarding_account(
                request=request,
                expected_account=expected_account,
                current_account=work.accounts.account_for_user(app_user_id),
                anki_runtime_id=self.bot_config.anki_runtime_id,
            )
            account, job = work.onboarding.complete_registration_and_enqueue(
                app_user_id=app_user_id,
                registration_payload=registration_payload,
            )
            work.registration.complete_publication(
                session_id=registration_session_id,
                app_user_id=app_user_id,
                sync_job_id=job.id,
            )
            return account, job

    def select_language(
        self,
        *,
        app_user_id: int,
        language_pack_id: str,
        deck_name: str,
    ) -> None:
        defaults = self.target_defaults.for_language(language_pack_id)
        expected_account = self.accounts.account_for_user(app_user_id)
        with self.unit_of_work.open() as work:
            request = work.onboarding.request_by_app_user_id(app_user_id)
            current_account = work.accounts.account_for_user(app_user_id)
            if current_account != expected_account:
                raise PermissionError(
                    "The Anki account changed before onboarding configuration "
                    "could be published."
                )
            if request.status == "approved":
                if current_account is not None:
                    raise PermissionError(
                        "Onboarding cannot replace an existing Anki account."
                    )
            elif request.status == "configuring":
                _require_exact_onboarding_account(
                    request=request,
                    expected_account=expected_account,
                    current_account=current_account,
                    anki_runtime_id=self.bot_config.anki_runtime_id,
                )
            else:
                raise PermissionError(
                    "onboarding is not approved for configuration"
                )
            require_onboarding_write_ready(work, app_user_id=app_user_id)
            work.onboarding.select_language(
                app_user_id=app_user_id,
                defaults=defaults,
                deck_name=deck_name,
                anki_runtime_id=self.bot_config.anki_runtime_id,
            )

    def retry_sync(self, *, app_user_id: int) -> AnkiUserSyncQueueJob:
        request = self.repository.request_by_app_user_id(app_user_id)
        account = self.accounts.account_for_user(app_user_id)
        if (
            request.status != "syncing"
            or account is None
            or account.registration_status not in {"registered", "syncing"}
        ):
            raise PermissionError("onboarding sync is not ready to retry")
        return self.queue.enqueue(app_user_id=app_user_id, profile_count=1)


def _require_exact_onboarding_account(
    *,
    request: OnboardingRequest,
    expected_account: AnkiAccount | None,
    current_account: AnkiAccount | None,
    anki_runtime_id: str,
) -> None:
    """Require the untouched account created for this exact request."""

    if current_account != expected_account:
        raise PermissionError(
            "The Anki account changed before onboarding could be published."
        )
    envelope = onboarding_account_envelope(
        app_user_id=request.app_user_id,
        discord_user_id=request.discord_user_id,
        display_label=request.display_name,
        anki_runtime_id=anki_runtime_id,
    )
    if not envelope.matches(current_account):
        raise PermissionError(
            "The onboarding Anki account changed or was replaced before "
            "registration could finish."
        )


def require_onboarding_write_ready(
    work: CanonicalUnitOfWork,
    *,
    app_user_id: int,
) -> None:
    """Fence onboarding writes against collection and recovery operations."""

    if work.sync_queue.has_active_lease(app_user_id):
        raise RuntimeError(
            "Onboarding cannot change while Anki synchronization is active."
        )
    if work.mutation_outcomes.has_unresolved_for_user(app_user_id):
        raise RuntimeError(
            "Onboarding cannot change while an Anki mutation is unresolved."
        )
    if work.sync_queue.has_unfinished_mutation_recovery(app_user_id):
        raise RuntimeError(
            "Onboarding cannot change while Anki mutation recovery is pending."
        )
    if work.sync_queue.has_unfinished_sync(app_user_id):
        raise RuntimeError(
            "Onboarding cannot change while Anki synchronization is pending."
        )
