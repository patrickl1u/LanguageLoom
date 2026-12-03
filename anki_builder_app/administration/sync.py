"""Trusted user-sync administration workflows."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.user_sync.models import AnkiUserSyncQueueJob
from anki_builder_app.user_sync.worker import AnkiUserSyncWorkerService
from anki_builder_app.user_sync.workflow import syncable_profiles_for_app_user
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    UserIdentityRepository,
)
from anki_builder_app.persistence.unit_of_work import CanonicalUnitOfWorkFactory

from .actor import AdministrationActor
from .audit import record_administration_failure
from .errors import AdministrationNotFoundError


@dataclass(frozen=True, slots=True)
class SyncAdministrationService:
    """Queue and run user synchronization with privileged audit records."""

    identities: UserIdentityRepository
    accounts: AnkiAccountRepository
    profiles: StudyProfileRepository
    unit_of_work: CanonicalUnitOfWorkFactory
    worker: AnkiUserSyncWorkerService
    audit: AuditEventSink

    def enqueue_user(
        self,
        *,
        actor: AdministrationActor,
        subject_discord_user_id: int,
    ) -> AnkiUserSyncQueueJob:
        operation_id = new_operation_id()
        try:
            with self.unit_of_work.open() as work:
                user = work.identities.user_for_identity(
                    DISCORD_IDENTITY_PROVIDER,
                    str(int(subject_discord_user_id)),
                )
                account = (
                    work.accounts.account_for_user(user.id)
                    if user is not None
                    else None
                )
                if (
                    user is None
                    or account is None
                    or account.registration_status != "registered"
                ):
                    raise AdministrationNotFoundError(
                        f"User {int(subject_discord_user_id)} has no registered "
                        "Anki account"
                    )
                job = work.sync_queue.enqueue(
                    app_user_id=user.id,
                    profile_count=len(
                        syncable_profiles_for_app_user(self.profiles, user.id)
                    ),
                )
                work.audit.record(
                    "administration.sync.queued",
                    context=AuditContext(
                        operation_id=operation_id,
                        actor_user_id=actor.user_id,
                        subject_user_id=int(subject_discord_user_id),
                    ),
                    details=actor.audit_details(
                        {"job_id": job.id, "app_user_id": user.id}
                    ),
                )
            return job
        except Exception as exc:
            record_administration_failure(
                self.audit,
                "administration.sync.queue_failed",
                operation_id=operation_id,
                actor=actor,
                subject_discord_user_id=subject_discord_user_id,
                error=exc,
            )
            raise

    def enqueue_all(
        self,
        *,
        actor: AdministrationActor,
    ) -> tuple[AnkiUserSyncQueueJob, ...]:
        operation_id = new_operation_id()
        jobs: list[AnkiUserSyncQueueJob] = []
        subjects: list[int] = []
        try:
            with self.unit_of_work.open() as work:
                for account in work.accounts.list_accounts(registered_only=True):
                    if account.app_user_id is None:
                        continue
                    identity = work.identities.identity_for_user(
                        account.app_user_id,
                        DISCORD_IDENTITY_PROVIDER,
                    )
                    if identity is None:
                        continue
                    subjects.append(int(identity.provider_subject))
                    jobs.append(
                        work.sync_queue.enqueue(
                            app_user_id=account.app_user_id,
                            profile_count=len(
                                syncable_profiles_for_app_user(
                                    self.profiles,
                                    account.app_user_id,
                                )
                            ),
                        )
                    )
                work.audit.record(
                    "administration.sync.all_queued",
                    context=AuditContext(
                        operation_id=operation_id,
                        actor_user_id=actor.user_id,
                    ),
                    details=actor.audit_details({
                        "job_ids": [job.id for job in jobs],
                        "subject_discord_user_ids": subjects,
                    }),
                )
            return tuple(jobs)
        except Exception as exc:
            record_administration_failure(
                self.audit,
                "administration.sync.all_queue_failed",
                operation_id=operation_id,
                actor=actor,
                subject_discord_user_id=None,
                error=exc,
            )
            raise

    def run_once(
        self,
        *,
        actor: AdministrationActor,
        max_jobs: int = 3,
    ) -> tuple[AnkiUserSyncQueueJob, ...]:
        operation_id = new_operation_id()
        try:
            jobs = self.worker.run_once(max_jobs=max_jobs)
            self.audit.record(
                "administration.sync.queue_run",
                context=AuditContext(
                    operation_id=operation_id,
                    actor_user_id=actor.user_id,
                ),
                details=actor.audit_details({
                    "job_ids": [job.id for job in jobs],
                    "job_statuses": {
                        job.id: job.status for job in jobs
                    },
                }),
            )
            return jobs
        except Exception as exc:
            record_administration_failure(
                self.audit,
                "administration.sync.queue_run_failed",
                operation_id=operation_id,
                actor=actor,
                subject_discord_user_id=None,
                error=exc,
            )
            raise
