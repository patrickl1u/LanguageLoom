"""Application-facing study-target persistence and cleanup contracts."""

from __future__ import annotations

from typing import Protocol

from .models import StudyTarget


class StudyTargetRepository(Protocol):
    """Study target, default, and selection persistence."""

    def upsert_target(self, target: StudyTarget) -> StudyTarget: ...

    def target_by_id(self, target_id: str) -> StudyTarget | None: ...

    def targets_for_user(self, app_user_id: int) -> list[StudyTarget]: ...

    def list_targets(
        self,
        *,
        include_disabled: bool = False,
    ) -> list[StudyTarget]: ...

    def set_default_target(self, target_id: str) -> None: ...

    def set_example_difficulty(self, target_id: str, difficulty: str) -> None: ...

    def delete_targets(self, target_ids: tuple[str, ...]) -> None: ...

    def delete_targets_for_user(self, app_user_id: int) -> tuple[str, ...]: ...

    def select_target(self, app_user_id: int, target_id: str) -> None: ...

    def selected_target(self, app_user_id: int) -> StudyTarget | None: ...

    def clear_selection(self, app_user_id: int) -> None: ...


class StudyTargetRuntimeCleanup(Protocol):
    """No-throw cleanup performed after durable target deletion."""

    def remove_target(self, target_id: str) -> None: ...
