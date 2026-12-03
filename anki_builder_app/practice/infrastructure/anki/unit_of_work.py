"""Gateway-backed unit of work for one practice operation."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from anki_builder_app.anki_runtime import (
    AnkiGatewayClientFactory,
    AnkiOperationContext,
    AnkiOperationPriority,
)
from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.persistence.unit_of_work import CanonicalUnitOfWorkFactory
from anki_builder_app.practice.application.ports import (
    PracticeAnkiAccess,
    PracticeAnkiUnitOfWork,
)

from .repository import PracticeAnkiCardRepository
from .sync_policy import (
    CanonicalPracticeProgressSyncFence,
    PracticeProgressSyncPolicy,
)


class GatewayPracticeAnkiUnitOfWork(PracticeAnkiUnitOfWork):
    """Create practice repositories inside one serialized gateway session."""

    def __init__(
        self,
        *,
        gateway: AnkiGatewayClientFactory,
        canonical_unit_of_work: CanonicalUnitOfWorkFactory,
        runtime_id: str,
        profile_name: str,
        account_id: str,
        app_user_id: int,
        actor_user_id: int,
        profile_id: str,
        priority: AnkiOperationPriority,
        profile_sync_state: dict[str, Any],
        model_name: str,
        deck_name: str,
        sync_before_progress: bool,
        allow_stale_progress: bool,
    ) -> None:
        self.gateway = gateway
        self.canonical_unit_of_work = canonical_unit_of_work
        self.runtime_id = runtime_id
        self.profile_name = profile_name
        self.account_id = account_id
        self.app_user_id = app_user_id
        self.actor_user_id = actor_user_id
        self.profile_id = profile_id
        self.priority = priority
        self.profile_sync_state = dict(profile_sync_state)
        self.model_name = model_name
        self.deck_name = deck_name
        self.sync_before_progress = sync_before_progress
        self.allow_stale_progress = allow_stale_progress

    @contextmanager
    def open(self, operation_name: str) -> Iterator[PracticeAnkiAccess]:
        """Yield practice access bound to one acquired runtime lane."""

        operation = AnkiOperationContext(
            operation_id=new_operation_id(),
            operation_name=operation_name,
            runtime_id=self.runtime_id,
            profile_name=self.profile_name,
            account_id=self.account_id,
            app_user_id=self.app_user_id,
            actor_user_id=self.actor_user_id,
            profile_id=self.profile_id,
            priority=self.priority,
            profile_sync_state=self.profile_sync_state,
        )
        with self.gateway.open_session(operation) as client:
            yield PracticeAnkiAccess(
                repository=PracticeAnkiCardRepository(
                    client=client,
                    model_name=self.model_name,
                    deck_name=self.deck_name,
                ),
                sync_policy=PracticeProgressSyncPolicy(
                    client=client,
                    sync_fence=CanonicalPracticeProgressSyncFence(
                        unit_of_work=self.canonical_unit_of_work,
                        app_user_id=self.app_user_id,
                    ),
                    sync_before_progress=self.sync_before_progress,
                    allow_stale_progress=self.allow_stale_progress,
                ),
            )
