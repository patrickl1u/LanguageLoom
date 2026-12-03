"""Trusted onboarding approval and denial decisions."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.user_onboarding.models import OnboardingRequest
from anki_builder_app.user_onboarding.service import (
    require_onboarding_write_ready,
)
from anki_builder_app.persistence.unit_of_work import CanonicalUnitOfWorkFactory

from .actor import AdministrationActor
from .audit import record_administration_failure
from .errors import AdministrationBusyError, AdministrationConflictError


@dataclass(frozen=True, slots=True)
class OnboardingDecisionService:
    """Approve or deny onboarding atomically with its audit event."""

    unit_of_work: CanonicalUnitOfWorkFactory
    audit: AuditEventSink

    def approve(
        self,
        *,
        actor: AdministrationActor,
        subject_app_user_id: int,
    ) -> OnboardingRequest:
        return self._decide(
            decision="approve",
            actor=actor,
            subject_app_user_id=subject_app_user_id,
        )

    def deny(
        self,
        *,
        actor: AdministrationActor,
        subject_app_user_id: int,
    ) -> OnboardingRequest:
        return self._decide(
            decision="deny",
            actor=actor,
            subject_app_user_id=subject_app_user_id,
        )

    def set_admission_paused(
        self, *, actor: AdministrationActor, paused: bool,
    ) -> bool:
        """Set the durable public-admission latch through the trusted admin."""

        operation_id = new_operation_id()
        try:
            with self.unit_of_work.open() as work:
                result = work.onboarding.set_admission_paused(paused)
                work.audit.record(
                    (
                        "administration.onboarding.admission_paused"
                        if paused
                        else "administration.onboarding.admission_resumed"
                    ),
                    context=AuditContext(
                        operation_id=operation_id,
                        actor_user_id=actor.user_id,
                    ),
                    details=actor.audit_details({"paused": bool(paused)}),
                )
            return result
        except Exception as exc:
            record_administration_failure(
                self.audit,
                "administration.onboarding.admission_control_failed",
                operation_id=operation_id,
                actor=actor,
                subject_discord_user_id=None,
                error=exc,
                details={"paused": bool(paused)},
            )
            raise

    def _decide(
        self,
        *,
        decision: str,
        actor: AdministrationActor,
        subject_app_user_id: int,
    ) -> OnboardingRequest:
        operation_id = new_operation_id()
        try:
            with self.unit_of_work.open() as work:
                subject_identity = work.identities.identity_for_user(
                    int(subject_app_user_id),
                    "discord",
                )
                subject_discord_user_id = (
                    int(subject_identity.provider_subject)
                    if subject_identity is not None
                    else None
                )
                try:
                    if decision == "approve":
                        try:
                            require_onboarding_write_ready(
                                work,
                                app_user_id=subject_app_user_id,
                            )
                        except RuntimeError as exc:
                            raise AdministrationBusyError(str(exc)) from exc
                        if work.accounts.account_for_user(subject_app_user_id) is not None:
                            raise AdministrationConflictError(
                                "Onboarding cannot replace an existing Anki account."
                            )
                        request = work.onboarding.approve(
                            app_user_id=subject_app_user_id,
                            approved_by_app_user_id=actor.user_id,
                        )
                    else:
                        request = work.onboarding.deny(
                            app_user_id=subject_app_user_id,
                            approved_by_app_user_id=actor.user_id,
                        )
                except ValueError as exc:
                    raise AdministrationConflictError(str(exc)) from exc
                outcome_event = (
                    "approved" if decision == "approve" else "denied"
                )
                work.audit.record(
                    f"administration.onboarding.{outcome_event}",
                    context=AuditContext(
                        operation_id=operation_id,
                        actor_user_id=actor.user_id,
                        subject_user_id=subject_discord_user_id,
                    ),
                    details=actor.audit_details({
                        "subject_app_user_id": int(subject_app_user_id),
                        "decision": decision,
                    }),
                )
            return request
        except Exception as exc:
            record_administration_failure(
                self.audit,
                f"administration.onboarding.{decision}_failed",
                operation_id=operation_id,
                actor=actor,
                subject_discord_user_id=None,
                error=exc,
                details={"subject_app_user_id": int(subject_app_user_id)},
            )
            raise
