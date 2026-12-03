"""Durable, UID-bound replacement of disposable registration desktops."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Protocol

from .models import RegistrationCleanupClaim, RegistrationResetTicket
from .ports import RegistrationRepository

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RegistrationPod:
    name: str
    uid: str
    deployment_uid: str
    terminating: bool
    ready: bool
    disposable: bool


@dataclass(frozen=True)
class RegistrationWorkload:
    deployment_uid: str
    active: bool
    disposable: bool
    pods: tuple[RegistrationPod, ...]


class RegistrationPodControl(Protocol):
    """Cluster adapter restricted to the configured registration workloads."""

    def inspect(self, instance_id: str) -> RegistrationWorkload: ...

    def pod(self, instance_id: str, name: str) -> RegistrationPod | None: ...

    def delete(self, instance_id: str, pod: RegistrationPod) -> None: ...


class RegistrationResetStore(Protocol):
    def reset_completed(self, claim: RegistrationCleanupClaim) -> bool: ...

    def reset_ticket(self, claim: RegistrationCleanupClaim) -> RegistrationResetTicket | None: ...

    def save_reset_ticket(
        self, claim: RegistrationCleanupClaim, ticket: RegistrationResetTicket,
    ) -> None: ...

    def complete_instance_replacement(
        self, claim: RegistrationCleanupClaim, ticket: RegistrationResetTicket,
        replacement_uid: str,
    ) -> bool: ...


class RegistrationResetService:
    """Advance one reset without guessing a new deletion target on retry.

    This service does not sleep or poll internally. The lifecycle runner retries
    pending observations; both the old pod identity and completion survive a lost
    HTTP response or a gateway restart.
    """

    def __init__(self, store: RegistrationResetStore, pods: RegistrationPodControl) -> None:
        self.store = store
        self.pods = pods

    def advance(self, claim: RegistrationCleanupClaim) -> bool:
        if self.store.reset_completed(claim):
            return True
        # Reading the ticket also verifies the current durable cleanup lease.
        ticket = self.store.reset_ticket(claim)
        workload = self.pods.inspect(claim.instance.id)
        if not workload.disposable:
            raise ValueError("registration workload is not disposable")
        if not workload.active:
            return False
        if ticket is None:
            if len(workload.pods) != 1:
                return False
            old = workload.pods[0]
            self._require_owner(workload, old)
            ticket = RegistrationResetTicket(
                claim.instance.id, workload.deployment_uid, old.name, old.uid,
            )
            # Persist before sending DELETE. Never infer its success from a
            # timeout and never replace this ticket with the next observed pod.
            self.store.save_reset_ticket(claim, ticket)
        if workload.deployment_uid != ticket.deployment_uid:
            raise ValueError("registration deployment changed during reset")

        observed = self.pods.pod(claim.instance.id, ticket.pod_name)
        if observed is not None and observed.uid == ticket.pod_uid:
            self._require_owner(workload, observed)
            if not observed.terminating:
                self.store.reset_ticket(claim)
                self.pods.delete(claim.instance.id, observed)
            return False

        # A filtered list alone is not deletion proof. The direct read above
        # must establish that the old UID no longer occupies its recorded name.
        if len(workload.pods) != 1:
            return False
        replacement = workload.pods[0]
        self._require_owner(workload, replacement)
        if (replacement.uid == ticket.pod_uid or replacement.terminating
                or not replacement.ready or not replacement.disposable):
            return False
        return self.store.complete_instance_replacement(claim, ticket, replacement.uid)

    @staticmethod
    def _require_owner(workload: RegistrationWorkload, pod: RegistrationPod) -> None:
        if (not workload.deployment_uid or not pod.name or not pod.uid
                or pod.deployment_uid != workload.deployment_uid):
            raise ValueError("registration pod ownership does not match deployment")


class RegistrationResetWorker:
    """One bounded reset step; scheduling belongs to the private gateway."""

    def __init__(self, repository: RegistrationRepository, reset: RegistrationResetService) -> None:
        self.repository = repository
        self.reset = reset

    def advance(self, instance_id: str) -> bool:
        self.repository.mark_expired_sessions_for_cleanup()
        claim = self.repository.claim_instance_cleanup(instance_id)
        if claim is None:
            return False
        try:
            complete = self.reset.advance(claim)
        except Exception as exc:
            # External responses can contain sensitive payloads. Store/log only
            # the failure class, never str(exc) or its traceback.
            self.repository.fail_instance_cleanup(claim, f"Desktop reset failed ({type(exc).__name__})")
            logger.warning("Registration desktop reset remains quarantined instance=%s failure=%s",
                           instance_id, type(exc).__name__)
            return False
        if not complete:
            self.repository.fail_instance_cleanup(claim, "Waiting for a clean desktop replacement")
        return complete
