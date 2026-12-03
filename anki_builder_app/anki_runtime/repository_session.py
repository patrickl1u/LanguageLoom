"""Short-lived profile-scoped Anki repository sessions."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository
from anki_builder_app.study_profiles.models import StudyProfile

from .client import AnkiGatewayClientFactory
from .admission import AnkiAdmissionWaitBudget
from .models import AnkiOperationContext


@dataclass(frozen=True)
class GatewayAnkiNoteRepositorySessionFactory:
    """Open a repository only for a bounded Anki critical section."""

    profile: StudyProfile
    card_template: CardTemplate
    gateway: AnkiGatewayClientFactory
    operation: AnkiOperationContext
    audit_logger: AuditEventSink
    audit_context: AuditContext
    sync_after_write: bool
    admission: AnkiAdmissionWaitBudget

    @contextmanager
    def open(self) -> Iterator[AnkiNoteRepository]:
        """Yield a repository while its gateway runtime lane is held."""

        with self.gateway.open_session(self.operation, admission=self.admission) as client:
            yield AnkiNoteRepository(
                profile=self.profile,
                client=client,
                required_fields=self.card_template.required_fields,
                note_key_field=self.card_template.note_key_field,
                audit_logger=self.audit_logger,
                audit_context=self.audit_context,
                operation_context=self.operation,
                operation_id=self.operation.operation_id,
                sync_after_write=self.sync_after_write,
            )
