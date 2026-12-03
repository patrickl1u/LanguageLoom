"""Guarded cleanup of obsolete operation-id tags in one owned Anki profile."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.anki_runtime import (
    AnkiGatewayClientFactory,
    AnkiOperationContext,
    AnkiOperationPriority,
    AnkiProfileLoadMode,
)
from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.deck_content.templates import CardTemplateRegistry
from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository
from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER, AnkiAccount
from anki_builder_app.users.ports import AnkiAccountRepository, UserIdentityRepository

from .errors import (
    AdministrationConflictError,
    AdministrationNotFoundError,
    AdministrationValidationError,
)


@dataclass(frozen=True, slots=True)
class LegacyTagCleanupRequest:
    """Exact inventory ownership assertions and legacy APPLY inputs."""

    discord_user_id: int
    expected_profile_name: str
    expected_target_id: str
    expected_deck_name: str
    expected_notes_changed: int | None = None
    expected_tags_removed: int | None = None
    confirmation: str = ""

@dataclass(frozen=True, slots=True)
class LegacyTagCleanupInspection:
    """Sanitized legacy-tag inventory for one selected study target."""

    app_user_id: int
    account_id: str
    profile_name: str
    target_id: str
    deck_name: str
    notes_changed: int
    tags_removed: int
    applied: bool


class LegacyTagCleanupApplyDisabledError(AdministrationValidationError):
    """Raised because legacy tag removal has no durable recovery contract."""


class LegacyTagCleanupService:
    """Inspect obsolete tags while fail-closing the unsafe mutation mode."""

    def __init__(
        self,
        *,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        profiles: StudyProfileRepository,
        card_templates: CardTemplateRegistry,
        gateway: AnkiGatewayClientFactory,
        audit: AuditEventSink,
    ) -> None:
        self.identities = identities
        self.accounts = accounts
        self.profiles = profiles
        self.card_templates = card_templates
        self.gateway = gateway
        self.audit = audit

    def inspect(self, request: LegacyTagCleanupRequest) -> LegacyTagCleanupInspection:
        """Return a read-only count of obsolete tags in the asserted target."""

        return self._inspect(request)

    def remove(self, request: LegacyTagCleanupRequest) -> LegacyTagCleanupInspection:
        """Fail closed until removal participates in durable mutation recovery."""

        raise LegacyTagCleanupApplyDisabledError(
            "legacy operation-tag APPLY is disabled: this cleanup path cannot "
            "durably recover a partial Anki mutation. Read-only preflight inventory "
            "remains available."
        )

    def _inspect(
        self,
        request: LegacyTagCleanupRequest,
    ) -> LegacyTagCleanupInspection:
        account, profile, app_user_id, sync_state = self._resolve(request)
        operation_id = new_operation_id()
        audit_context = AuditContext(
            operation_id=operation_id,
            profile_id=profile.profile_id,
            subject_user_id=request.discord_user_id,
        )
        with self.gateway.open_session(
            AnkiOperationContext(
                operation_id=operation_id,
                operation_name="legacy_operation_tag_inventory",
                runtime_id=account.anki_runtime_id,
                profile_name=account.anki_profile_name,
                account_id=account.account_id,
                app_user_id=app_user_id,
                actor_user_id=None,
                profile_id=profile.profile_id,
                priority=AnkiOperationPriority.INTERACTIVE,
                profile_load_mode=AnkiProfileLoadMode.EXISTING_ONLY,
                profile_sync_state=sync_state,
            )
        ) as client:
            card_template = self.card_templates.get(profile.card_template_id)
            repository = AnkiNoteRepository(
                profile=profile,
                client=client,
                required_fields=card_template.required_fields,
                note_key_field=card_template.note_key_field,
                audit_logger=self.audit,
                audit_context=audit_context,
                operation_id=operation_id,
            )
            inventory = repository.legacy_operation_tag_inventory()

        inspection = LegacyTagCleanupInspection(
            app_user_id=app_user_id,
            account_id=account.account_id,
            profile_name=account.anki_profile_name,
            target_id=profile.profile_id,
            deck_name=profile.deck_name,
            notes_changed=inventory.notes_changed,
            tags_removed=inventory.tags_removed,
            applied=False,
        )
        self.audit.record(
            "administration.legacy_operation_tags.inspected",
            context=audit_context,
            details={
                "notes_changed": inspection.notes_changed,
                "tags_removed": inspection.tags_removed,
            },
        )
        return inspection

    def _resolve(
        self,
        request: LegacyTagCleanupRequest,
    ) -> tuple[AnkiAccount, StudyProfile, int, dict[str, object]]:
        _validate_request(request)
        user = self.identities.user_for_identity(
            DISCORD_IDENTITY_PROVIDER,
            str(request.discord_user_id),
        )
        if user is None:
            raise AdministrationNotFoundError("Discord user is not registered")
        account = self.accounts.account_for_user(user.id)
        if account is None or account.registration_status != "registered":
            raise AdministrationNotFoundError("registered Anki account was not found")
        if account.app_user_id != user.id:
            raise AdministrationConflictError("Anki account ownership does not match")
        if account.anki_profile_name != request.expected_profile_name:
            raise AdministrationConflictError("Anki profile name does not match")
        try:
            sync_state = account.required_sync_state()
        except ValueError as exc:
            raise AdministrationConflictError(
                "stored Anki sync state is missing or invalid"
            ) from exc

        profile = self.profiles.profile_by_id(request.expected_target_id)
        if profile is None or profile.owner_user_id != request.discord_user_id:
            raise AdministrationNotFoundError("owned study target was not found")
        selected = self.profiles.selected_profile_for_user(request.discord_user_id)
        if selected is None or selected.profile_id != profile.profile_id:
            raise AdministrationConflictError("selected study target does not match")
        if profile.deck_name != request.expected_deck_name:
            raise AdministrationConflictError("study target deck does not match")
        if profile.anki_runtime_id != account.anki_runtime_id:
            raise AdministrationConflictError("study target runtime does not match")
        return account, profile, user.id, sync_state

def _validate_request(request: LegacyTagCleanupRequest) -> None:
    if request.discord_user_id <= 0:
        raise AdministrationValidationError("Discord user id must be positive")
    for text, label in (
        (request.expected_profile_name, "expected profile name"),
        (request.expected_target_id, "expected target id"),
        (request.expected_deck_name, "expected deck name"),
    ):
        if not text.strip():
            raise AdministrationValidationError(f"{label} is required")
    for count, label in (
        (request.expected_notes_changed, "expected notes changed"),
        (request.expected_tags_removed, "expected tags removed"),
    ):
        if count is not None and count < 0:
            raise AdministrationValidationError(f"{label} cannot be negative")
