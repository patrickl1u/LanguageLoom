"""Application-layer dependency contracts for practice use cases."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from anki_builder_app.practice.domain.activity import WritingProgressReport
from anki_builder_app.practice.domain.models import (
    CardProgress,
    PassageDraft,
    PracticeCard,
    PracticePassage,
)


class LLMProviderError(RuntimeError):
    """Raised when a provider cannot complete a generation request."""


class PracticeLLMProvider(Protocol):
    """Minimal text-generation contract for practice LLM backends."""

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        """Return generated text for a system/user prompt pair."""
        ...


class PracticeCardRepository(Protocol):
    """Card lookup and progress reads needed by practice use cases."""

    def find_cards(self, word: str) -> list[PracticeCard]:
        """Return cards matching a user search word."""

    def find_one(self, word: str) -> PracticeCard | None:
        """Return the first card matching a user search word."""

    def get_due_cards(self, limit: int = 10) -> list[tuple[PracticeCard, tuple[CardProgress, ...]]]:
        """Return cards Anki currently reports as due."""

    def count_due_cards(self) -> int:
        """Return the exact number of Anki cards currently due."""

    def get_missed_cards(
        self,
        days: int = 1,
        limit: int = 10,
    ) -> list[tuple[PracticeCard, tuple[CardProgress, ...]]]:
        """Return cards missed in the recent review window."""

    def count_missed_cards(self, days: int = 1) -> int:
        """Return the exact number of Anki cards missed in the recent review window."""

    def get_candidate_weak_cards(
        self,
        limit: int = 50,
    ) -> list[tuple[PracticeCard, tuple[CardProgress, ...]]]:
        """Return cards that can be scored for weakness."""


class PracticeProgressSyncPolicy(Protocol):
    """Progress freshness policy used before progress-sensitive reads."""

    def ensure_fresh_progress(self) -> None:
        """Raise if progress data cannot be made fresh enough."""


@dataclass(frozen=True)
class PracticeAnkiAccess:
    """Repository and sync policy bound to one serialized Anki session."""

    repository: PracticeCardRepository
    sync_policy: PracticeProgressSyncPolicy


class PracticeAnkiUnitOfWork(Protocol):
    """Open one complete practice operation against an owned Anki profile."""

    def open(
        self,
        operation_name: str,
    ) -> AbstractContextManager[PracticeAnkiAccess]:
        """Yield Anki access that remains valid for the operation."""


class PracticeActivityLog(Protocol):
    """Practice activity persistence operations used by application services."""

    def writing_progress_report(self, user_id: int, days: int = 30) -> WritingProgressReport:
        """Return writing progress for one user."""

    def completed_drill_types_for_date(self, user_id: int, local_date: str) -> tuple[str, ...]:
        """Return completed drill types for one user-local date."""

    def completed_quiz_types_for_date(self, user_id: int, local_date: str) -> tuple[str, ...]:
        """Return completed quiz types for one user-local date."""


class PracticePassageCache(Protocol):
    """Prepared passage cache operations used by reading and prefetch use cases."""

    def next_ready_for_cards(self, user_id: int, cards: tuple[PracticeCard, ...]) -> PracticePassage | None:
        """Return the next ready passage for the provided cards."""

    def mark_used(self, passage_id: int) -> None:
        """Mark a prepared passage as used."""

    def ready_count_for_user(self, user_id: int) -> int:
        """Return ready passage count for one user."""

    def insert_ready(self, draft: PassageDraft) -> bool:
        """Insert a prepared passage draft if it is not already present."""

    def update_questions(self, user_id: int, note_id: int, source: str, ref: str, questions_json: str) -> bool:
        """Attach generated questions to a cached passage."""


class ReadingContextProvider(Protocol):
    """Corpus context lookup used to build reading/audio passages."""

    def context_for_card(self, card: PracticeCard) -> str | None:
        """Return one context passage for a card."""

    def contexts_for_card(self, card: PracticeCard, limit: int = 5) -> list[tuple[str, str, str, str]]:
        """Return multiple context passages for prefetching."""
