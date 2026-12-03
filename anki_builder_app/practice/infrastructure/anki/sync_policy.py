"""Sync policy for progress-sensitive practice actions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from anki_builder_app.libs.anki_connect import AnkiClientProtocol

if TYPE_CHECKING:
    from anki_builder_app.persistence.unit_of_work import CanonicalUnitOfWorkFactory


class PracticeSyncRequiredError(RuntimeError):
    """Raised when practice progress data should not be read before sync."""


class PracticeProgressSyncFence(Protocol):
    """Canonical safety check run inside the acquired runtime lane."""

    def ensure_sync_safe(self) -> None:
        """Raise before sync when durable mutation state still owns the user."""


@dataclass(frozen=True)
class CanonicalPracticeProgressSyncFence:
    """Reject progress sync while mutation or recovery state is unresolved."""

    unit_of_work: CanonicalUnitOfWorkFactory
    app_user_id: int

    def ensure_sync_safe(self) -> None:
        """Read all user-wide sync fences in one canonical transaction."""

        with self.unit_of_work.open() as work:
            if work.sync_queue.has_active_lease(self.app_user_id):
                raise PracticeSyncRequiredError(
                    "Anki 正在执行同步。请等待当前同步完成后再读取练习进度。"
                )
            if work.mutation_outcomes.has_unresolved_for_user(self.app_user_id):
                raise PracticeSyncRequiredError(
                    "存在尚未解决的 Anki 修改。请先完成恢复，再读取练习进度。"
                )
            if work.sync_queue.has_unfinished_mutation_recovery(self.app_user_id):
                raise PracticeSyncRequiredError(
                    "Anki 修改恢复尚未完成。请等待恢复完成后再读取练习进度。"
                )


@dataclass(frozen=True)
class PracticeProgressSyncPolicy:
    """Run Anki sync before reading progress-sensitive practice data."""

    client: AnkiClientProtocol
    sync_fence: PracticeProgressSyncFence
    sync_before_progress: bool = True
    allow_stale_progress: bool = False

    def ensure_fresh_progress(self) -> None:
        """Sync Anki or raise if stale progress is not allowed."""
        if not self.sync_before_progress:
            return
        self.sync_fence.ensure_sync_safe()
        try:
            self.client.sync_full()
        except Exception as exc:
            if self.allow_stale_progress:
                print(f"  [practice] Anki sync failed; using stale progress: {exc}")
                return
            raise PracticeSyncRequiredError(
                "练习前无法同步 Anki 进度。请打开 Anki Desktop，完成同步或完整同步后再试。"
            ) from exc
