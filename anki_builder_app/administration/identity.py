"""Trusted external-identity migration."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER
from anki_builder_app.persistence.unit_of_work import CanonicalUnitOfWorkFactory

from .actor import AdministrationActor
from .audit import record_administration_failure
from .errors import (
    AdministrationConflictError,
    AdministrationNotFoundError,
)


@dataclass(frozen=True, slots=True)
class DiscordIdentityMigrationService:
    """Change a Discord subject while preserving canonical app ownership."""

    unit_of_work: CanonicalUnitOfWorkFactory
    audit: AuditEventSink

    def migrate(
        self,
        *,
        actor: AdministrationActor,
        old_discord_user_id: int,
        new_discord_user_id: int,
    ) -> None:
        operation_id = new_operation_id()
        try:
            with self.unit_of_work.open() as work:
                old_user = work.identities.user_for_identity(
                    DISCORD_IDENTITY_PROVIDER,
                    str(int(old_discord_user_id)),
                )
                if old_user is None:
                    raise AdministrationNotFoundError(
                        f"Unknown web user: {int(old_discord_user_id)}"
                    )
                existing = work.identities.user_for_identity(
                    DISCORD_IDENTITY_PROVIDER,
                    str(int(new_discord_user_id)),
                )
                if existing is not None and existing.id != old_user.id:
                    raise AdministrationConflictError(
                        "Discord identity already exists for user id: "
                        f"{int(new_discord_user_id)}"
                    )
                if int(old_discord_user_id) != int(new_discord_user_id):
                    work.identities.replace_identity_subject(
                        DISCORD_IDENTITY_PROVIDER,
                        str(int(old_discord_user_id)),
                        str(int(new_discord_user_id)),
                    )
                work.audit.record(
                    "administration.discord_identity.migrated",
                    context=AuditContext(
                        operation_id=operation_id,
                        actor_user_id=actor.user_id,
                        subject_user_id=int(new_discord_user_id),
                    ),
                    details=actor.audit_details({
                        "app_user_id": old_user.id,
                        "old_discord_user_id": int(old_discord_user_id),
                        "new_discord_user_id": int(new_discord_user_id),
                    }),
                )
        except Exception as exc:
            record_administration_failure(
                self.audit,
                "administration.discord_identity.migration_failed",
                operation_id=operation_id,
                actor=actor,
                subject_discord_user_id=old_discord_user_id,
                error=exc,
                details={"new_discord_user_id": int(new_discord_user_id)},
            )
            raise
