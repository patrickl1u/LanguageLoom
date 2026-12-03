"""Tests for bounded profile-scoped Anki repository sessions."""

from __future__ import annotations

from contextlib import contextmanager
import unittest
from unittest.mock import Mock

from anki_builder_app.anki_runtime.models import AnkiOperationContext
from anki_builder_app.anki_runtime.admission import AnkiAdmissionWaitBudget
from anki_builder_app.anki_runtime.repository_session import (
    GatewayAnkiNoteRepositorySessionFactory,
)
from anki_builder_app.observability.audit import AuditContext
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.study_profiles.models import StudyProfile


class AnkiNoteRepositorySessionFactoryTests(unittest.TestCase):
    """Verify repository lifetime follows the gateway session lifetime."""

    def test_repository_is_bound_only_while_gateway_session_is_open(self) -> None:
        client = Mock()
        gateway = _RecordingGateway(client)
        profile = StudyProfile(
            profile_id="profile",
            display_name="Profile",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
        )
        operation = AnkiOperationContext(
            operation_id="operation",
            operation_name="add_cards",
            runtime_id="primary",
            profile_name="AnkiBuilderUser-1",
            account_id="account",
            app_user_id=1,
            actor_user_id=10,
            profile_id="profile",
        )
        audit_logger = Mock()
        audit_context = AuditContext(operation_id="test-operation", profile_id="profile", actor_user_id=10)
        factory = GatewayAnkiNoteRepositorySessionFactory(
            profile=profile,
            card_template=ChineseVocabTemplate(),
            gateway=gateway,
            operation=operation,
            audit_logger=audit_logger,
            audit_context=audit_context,
            sync_after_write=True,
            admission=AnkiAdmissionWaitBudget(),
        )

        self.assertFalse(gateway.active)
        with factory.open() as repository:
            self.assertTrue(gateway.active)
            self.assertIs(repository.client, client)
            self.assertIs(repository.profile, profile)
            self.assertEqual(repository.operation_id, "operation")
            self.assertTrue(repository.sync_after_write)
            self.assertEqual(client.mock_calls, [])
        self.assertFalse(gateway.active)
        self.assertEqual(gateway.events, ["open", "close"])
        self.assertEqual(gateway.operations, [operation])
        self.assertEqual(client.mock_calls, [])


class _RecordingGateway:
    def __init__(self, client: Mock) -> None:
        self.client = client
        self.active = False
        self.events: list[str] = []
        self.operations: list[AnkiOperationContext] = []

    @contextmanager
    def open_session(self, operation: AnkiOperationContext, *, admission: AnkiAdmissionWaitBudget):
        self.operations.append(operation)
        self.active = True
        self.events.append("open")
        try:
            yield self.client
        finally:
            self.active = False
            self.events.append("close")


if __name__ == "__main__":
    unittest.main()
