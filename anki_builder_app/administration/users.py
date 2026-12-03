"""Trusted administrator lifecycle operations for canonical users."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.study_targets.ports import StudyTargetRuntimeCleanup
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER, AppUser
from anki_builder_app.users.ports import UserIdentityRepository
from anki_builder_app.persistence.unit_of_work import CanonicalUnitOfWorkFactory

from .actor import AdministrationActor
from .audit import record_administration_failure
from .errors import (
    AdministrationBusyError,
    AdministrationNotFoundError,
)


_DELETABLE_ACCOUNT_REGISTRATION_STATUSES = frozenset(
    {"registered", "unregistered", "disabled"}
)


@dataclass(frozen=True, slots=True)
class DeletedUserState:
    """Canonical user state removed without touching physical Anki content."""

    app_user_id: int
    discord_user_id: int
    target_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class UserAdministrationService:
    """Create, rename, and delete canonical application users."""

    identities: UserIdentityRepository
    unit_of_work: CanonicalUnitOfWorkFactory
    audit: AuditEventSink
    runtime_cleanup: StudyTargetRuntimeCleanup

    def save_user(
        self,
        *,
        actor: AdministrationActor,
        subject_discord_user_id: int,
        display_name: str,
    ) -> AppUser:
        operation_id = new_operation_id()
        label = display_name.strip() or (
            f"Web User {int(subject_discord_user_id)}"
        )
        try:
            with self.unit_of_work.open() as work:
                user = work.identities.ensure_user_for_identity(
                    DISCORD_IDENTITY_PROVIDER,
                    str(int(subject_discord_user_id)),
                    label,
                )
                user = work.identities.update_user(user.id, label)
                work.audit.record(
                    "administration.user.saved",
                    context=AuditContext(
                        operation_id=operation_id,
                        actor_user_id=actor.user_id,
                        subject_user_id=int(subject_discord_user_id),
                    ),
                    details=actor.audit_details({
                        "app_user_id": user.id,
                        "display_name": user.display_name,
                    }),
                )
            return user
        except Exception as exc:
            record_administration_failure(
                self.audit,
                "administration.user.save_failed",
                operation_id=operation_id,
                actor=actor,
                subject_discord_user_id=subject_discord_user_id,
                error=exc,
            )
            raise

    def rename_user(
        self,
        *,
        actor: AdministrationActor,
        subject_discord_user_id: int,
        display_name: str,
    ) -> AppUser:
        operation_id = new_operation_id()
        label = display_name.strip() or (
            f"Web User {int(subject_discord_user_id)}"
        )
        try:
            with self.unit_of_work.open() as work:
                user = work.identities.user_for_identity(
                    DISCORD_IDENTITY_PROVIDER,
                    str(int(subject_discord_user_id)),
                )
                if user is None:
                    raise AdministrationNotFoundError(
                        f"Unknown web user: {int(subject_discord_user_id)}"
                    )
                user = work.identities.update_user(user.id, label)
                work.audit.record(
                    "administration.user.renamed",
                    context=AuditContext(
                        operation_id=operation_id,
                        actor_user_id=actor.user_id,
                        subject_user_id=int(subject_discord_user_id),
                    ),
                    details=actor.audit_details({
                        "app_user_id": user.id,
                        "display_name": user.display_name,
                    }),
                )
            return user
        except Exception as exc:
            record_administration_failure(
                self.audit,
                "administration.user.rename_failed",
                operation_id=operation_id,
                actor=actor,
                subject_discord_user_id=subject_discord_user_id,
                error=exc,
            )
            raise

    def delete_user(
        self,
        *,
        actor: AdministrationActor,
        subject_discord_user_id: int,
    ) -> DeletedUserState:
        operation_id = new_operation_id()
        try:
            with self.unit_of_work.open() as work:
                user = work.identities.user_for_identity(
                    DISCORD_IDENTITY_PROVIDER,
                    str(int(subject_discord_user_id)),
                )
                if user is None:
                    raise AdministrationNotFoundError(
                        f"Unknown web user: {int(subject_discord_user_id)}"
                    )
                account = work.accounts.account_for_user(user.id)
                if (
                    account is not None
                    and account.registration_status
                    not in _DELETABLE_ACCOUNT_REGISTRATION_STATUSES
                ):
                    raise AdministrationBusyError(
                        "The user's Anki account has an active lifecycle operation; "
                        "finish or recover it before deleting the user."
                    )
                if work.sync_queue.has_active_lease(user.id):
                    raise AdministrationBusyError(
                        "User sync is currently running; retry deletion after "
                        "the active sync finishes."
                    )
                if work.mutation_outcomes.has_unresolved_for_user(user.id):
                    raise AdministrationBusyError(
                        "An Anki mutation is unresolved; recover it before "
                        "deleting the user."
                    )
                if work.sync_queue.has_unfinished_mutation_recovery(user.id):
                    raise AdministrationBusyError(
                        "Anki mutation synchronization is unfinished; wait for "
                        "recovery before deleting the user."
                    )
                target_ids = work.targets.delete_targets_for_user(user.id)
                # Delete the canonical owner so registration receipts and their
                # referenced sync jobs cascade in the same SQLite statement.
                work.identities.delete_user(user.id)
                work.audit.record(
                    "administration.user.deleted",
                    context=AuditContext(
                        operation_id=operation_id,
                        actor_user_id=actor.user_id,
                        subject_user_id=int(subject_discord_user_id),
                    ),
                    details=actor.audit_details({
                        "app_user_id": user.id,
                        "target_ids": list(target_ids),
                        "anki_content_retained": True,
                    }),
                )
            for target_id in target_ids:
                self.runtime_cleanup.remove_target(target_id)
            return DeletedUserState(
                app_user_id=user.id,
                discord_user_id=int(subject_discord_user_id),
                target_ids=target_ids,
            )
        except Exception as exc:
            record_administration_failure(
                self.audit,
                "administration.user.delete_failed",
                operation_id=operation_id,
                actor=actor,
                subject_discord_user_id=subject_discord_user_id,
                error=exc,
            )
            raise
