"""Deterministic fixtures shared across test owners."""

from __future__ import annotations

from anki_builder_app.anki_runtime.models import (
    AnkiOperationContext,
    AnkiSyncMode,
    AnkiSyncErrorCode,
)
from anki_builder_app.anki_runtime.errors import AnkiSyncError
from anki_builder_app.user_sync.post_write import DurableMutationSyncCoordinator
from anki_builder_app.users import AnkiAccount
from anki_builder_app.persistence.unit_of_work import (
    SqliteCanonicalUnitOfWorkFactory,
)
from anki_builder_app.study_profiles.models import StudyProfile


class _Repository:
    sync_after_write = True

    def __init__(
        self,
        *,
        app_user_id: int = 1,
        operation: AnkiOperationContext | None = None,
        profile: StudyProfile | None = None,
        on_sync=None,
        sync_error: Exception | None = None,
        post_sync_error: Exception | None = None,
        note_rows: list[dict] | None = None,
        card_rows: list[dict] | None = None,
        postcondition_read_error: Exception | None = None,
        media_pending: bool = True,
        media_error: Exception | None = None,
        on_media=None,
    ) -> None:
        self.operation_context = operation or _operation(app_user_id)
        self.operation_id = self.operation_context.operation_id
        self.profile = profile
        self.on_sync = on_sync
        self.sync_error = sync_error
        self.post_sync_error = post_sync_error
        self.note_rows = list(note_rows or [])
        self.card_rows = list(card_rows or [])
        self.postcondition_read_error = postcondition_read_error
        self.note_info_calls: list[list[int]] = []
        self.card_info_calls: list[list[int]] = []
        self.sync_calls = 0
        self.media_pending = media_pending
        self.media_error = media_error
        self.on_media = on_media
        self.media_calls: list[float] = []

    def sync_media(self, *, timeout_seconds: float) -> None:
        self.media_calls.append(timeout_seconds)
        if self.on_media is not None:
            self.on_media()
        if self.media_error is not None:
            raise self.media_error
        if self.media_pending:
            raise AnkiSyncError(
                job_id="media", mode=AnkiSyncMode.MEDIA,
                code=AnkiSyncErrorCode.DEADLINE_EXCEEDED,
                message="media slice elapsed; abort confirmed", retryable=True,
            )

    def sync_full(self) -> None:
        self.sync_calls += 1
        if self.sync_calls > 1 and self.on_sync is not None:
            self.on_sync()
        if self.sync_calls == 1 and self.sync_error is not None:
            raise self.sync_error
        if self.sync_calls > 1 and self.post_sync_error is not None:
            raise self.post_sync_error

    def notes_info(self, note_ids: list[int]) -> list[dict]:
        self.note_info_calls.append(note_ids)
        if self.postcondition_read_error is not None:
            raise self.postcondition_read_error
        return self.note_rows

    def cards_info(self, card_ids: list[int]) -> list[dict]:
        self.card_info_calls.append(card_ids)
        return self.card_rows


def _coordinator(users, app_user_id: int) -> DurableMutationSyncCoordinator:
    return DurableMutationSyncCoordinator(
        unit_of_work=SqliteCanonicalUnitOfWorkFactory(users.database),
        app_user_id=app_user_id,
        operation_name="test_mutation",
    )


def _operation(app_user_id: int) -> AnkiOperationContext:
    return AnkiOperationContext(
        operation_id="test-operation",
        operation_name="test_mutation",
        runtime_id="primary",
        profile_name=f"AnkiBuilderUser-{app_user_id}",
        account_id=f"user-{app_user_id}",
        app_user_id=app_user_id,
        actor_user_id=app_user_id,
        profile_id=None,
        profile_sync_state={"syncKey": "before"},
    )


def _account(app_user_id: int) -> AnkiAccount:
    return AnkiAccount(
        account_id=f"user-{app_user_id}",
        app_user_id=app_user_id,
        display_label="Account",
        anki_runtime_id="primary",
        anki_profile_name=f"AnkiBuilderUser-{app_user_id}",
        registration_status="registered",
        sync_status="idle",
        last_sync_at="",
        last_sync_error="",
        registration_payload_json='{"syncKey":"before"}',
        created_at="",
        updated_at="",
    )
