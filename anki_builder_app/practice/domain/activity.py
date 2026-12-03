"""Practice activity and progress value objects."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class QuizLogEntry:
    """One practice quiz attempt to persist locally."""

    user_id: int
    guild_id: int | None
    note_id: int
    word: str
    quiz_type: str
    prompt: str
    answer: str
    correct: bool
    created_at: str = ""
    local_date: str = ""
    timezone_name: str = ""


@dataclass(frozen=True)
class DrillSessionLogEntry:
    """One practice drill session to persist locally."""

    user_id: int
    guild_id: int | None
    drill_type: str
    score: float
    completed: bool
    cards_used: str
    created_at: str = ""
    local_date: str = ""
    timezone_name: str = ""


@dataclass(frozen=True)
class DrillAttemptItemLogEntry:
    """One graded item inside a practice drill session."""

    user_id: int
    guild_id: int | None
    thread_id: int
    drill_type: str
    item_type: str
    item_index: int
    prompt: str
    answer: str
    correct: bool
    feedback: str
    note_id: int | None = None
    word: str = ""
    score: float = 0.0
    session_started_at: str = ""
    created_at: str = ""
    local_date: str = ""
    timezone_name: str = ""


@dataclass(frozen=True)
class ReminderSendLogEntry:
    """One reminder message sent to Discord."""

    user_id: int
    guild_id: int | None
    stage: str
    local_date: str
    timezone_name: str
    message: str
    created_at: str = ""


@dataclass(frozen=True)
class ReminderUser:
    """One Discord user enrolled for reminders."""

    user_id: int
    guild_id: int | None
    channel_id: int | None
    timezone_name: str
    enabled: bool


@dataclass(frozen=True)
class DrillTypeStats:
    """Aggregated drill session stats for one drill type."""

    drill_type: str
    completed: int
    total: int
    average_score: float


@dataclass(frozen=True)
class PracticeStats:
    """Aggregated practice quiz performance."""

    today_correct: int
    today_total: int
    week_correct: int
    week_total: int
    most_missed: tuple[tuple[str, int], ...]
    drill_types: tuple[DrillTypeStats, ...] = ()
    drill_streak_days: int = 0
    drill_items_correct: int = 0
    drill_items_total: int = 0
    timezone_name: str = "UTC"


@dataclass(frozen=True)
class WritingAttemptLogEntry:
    """One structured writing drill attempt."""

    user_id: int
    guild_id: int | None
    prompt: str
    answer: str
    score: float
    target_words: str
    observations: tuple[str, ...]
    missing_words: tuple[str, ...] = ()
    corrected_sentences: tuple[str, ...] = ()
    created_at: str = ""
    local_date: str = ""
    timezone_name: str = ""


@dataclass(frozen=True)
class WritingProgressReport:
    """Aggregated writing performance for one user."""

    attempts: int
    average_score: float
    recent_average_score: float
    previous_average_score: float
    common_observations: tuple[tuple[str, int], ...]
    common_missing_words: tuple[tuple[str, int], ...]
    latest_feedback: tuple[str, ...]
    timezone_name: str = "UTC"
