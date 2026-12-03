"""Application-facing persistence contract for study profiles."""

from __future__ import annotations

from typing import Protocol

from .models import StudyProfile


class StudyProfileRepository(Protocol):
    """Study-profile state consumed by application and interface layers."""

    def upsert_profile(self, profile: StudyProfile) -> None: ...

    def profile_by_id(self, profile_id: str) -> StudyProfile | None: ...

    def list_profiles(self) -> list[StudyProfile]: ...

    def profiles_for_app_user(self, app_user_id: int) -> list[StudyProfile]: ...

    def profiles_for_user_language(
        self,
        user_id: int,
        language_pack_id: str,
    ) -> list[StudyProfile]: ...

    def default_profile_for_user_language(
        self,
        user_id: int,
        language_pack_id: str,
    ) -> StudyProfile | None: ...

    def selected_profile_for_user(self, user_id: int) -> StudyProfile | None: ...

    def select_profile_for_user(self, user_id: int, profile_id: str) -> None: ...

    def clear_profile_selection_for_user(self, user_id: int) -> None: ...

    def set_example_difficulty_for_user(
        self, user_id: int, profile_id: str, difficulty: str
    ) -> StudyProfile: ...

    def default_profile(self, fallback: StudyProfile) -> StudyProfile: ...

    def set_default_profile_for_user_language(
        self,
        user_id: int,
        profile_id: str,
    ) -> None: ...
