"""SQLite activity logging for practice quiz attempts."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from anki_builder_app.persistence.sqlite import (
    connect_sqlite,
    ensure_sqlite_column,
)
from anki_builder_app.practice.domain.activity import (
    PracticeStats,
    DrillAttemptItemLogEntry,
    DrillSessionLogEntry,
    DrillTypeStats,
    QuizLogEntry,
    ReminderSendLogEntry,
    ReminderUser,
    WritingAttemptLogEntry,
    WritingProgressReport,
)


class PracticeActivityLog:
    """Persist practice activity in an environment-local SQLite database."""

    def __init__(self, path: Path, *, default_timezone_name: str = "UTC") -> None:
        self.path = path
        self.default_timezone_name = default_timezone_name
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def initialize(self) -> None:
        """Create practice log tables when missing."""
        with closing(connect_sqlite(self.path)) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS quiz_attempts (
                    id INTEGER PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    local_date TEXT,
                    timezone_name TEXT,
                    user_id TEXT NOT NULL,
                    guild_id TEXT,
                    note_id INTEGER NOT NULL,
                    word TEXT NOT NULL,
                    quiz_type TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    answer TEXT NOT NULL,
                    correct INTEGER NOT NULL
                )
                """
            )
            ensure_sqlite_column(connection, "quiz_attempts", "local_date", "TEXT")
            ensure_sqlite_column(
                connection,
                "quiz_attempts",
                "timezone_name",
                "TEXT",
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS drill_sessions (
                    id INTEGER PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    local_date TEXT NOT NULL,
                    timezone_name TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    guild_id TEXT,
                    drill_type TEXT NOT NULL,
                    score REAL NOT NULL,
                    completed INTEGER NOT NULL,
                    cards_used TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS drill_attempt_items (
                    id INTEGER PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    local_date TEXT NOT NULL,
                    timezone_name TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    guild_id TEXT,
                    thread_id TEXT NOT NULL,
                    session_started_at TEXT NOT NULL,
                    drill_type TEXT NOT NULL,
                    item_type TEXT NOT NULL,
                    item_index INTEGER NOT NULL,
                    note_id INTEGER,
                    word TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    answer TEXT NOT NULL,
                    correct INTEGER NOT NULL,
                    score REAL NOT NULL,
                    feedback TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS reminder_sends (
                    id INTEGER PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    local_date TEXT NOT NULL,
                    timezone_name TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    guild_id TEXT,
                    stage TEXT NOT NULL,
                    message TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS writing_attempts (
                    id INTEGER PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    local_date TEXT NOT NULL,
                    timezone_name TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    guild_id TEXT,
                    prompt TEXT NOT NULL,
                    answer TEXT NOT NULL,
                    score REAL NOT NULL,
                    target_words TEXT NOT NULL,
                    observations TEXT NOT NULL,
                    missing_words TEXT NOT NULL,
                    corrected_sentences TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS reminder_users (
                    user_id TEXT PRIMARY KEY,
                    guild_id TEXT,
                    channel_id TEXT,
                    timezone_name TEXT NOT NULL,
                    enabled INTEGER NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_quiz_attempts_created_at "
                "ON quiz_attempts(created_at)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_quiz_attempts_user_local "
                "ON quiz_attempts(user_id, local_date)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_quiz_attempts_user_created "
                "ON quiz_attempts(user_id, created_at)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_drill_sessions_user_local "
                "ON drill_sessions(user_id, local_date)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_drill_attempt_items_user_local "
                "ON drill_attempt_items(user_id, local_date)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_drill_attempt_items_note "
                "ON drill_attempt_items(note_id, user_id, created_at)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_writing_attempts_user_created "
                "ON writing_attempts(user_id, created_at)"
            )
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_reminder_sends_once "
                "ON reminder_sends(user_id, local_date, stage)"
            )
            connection.commit()

    def record_drill_attempt_items(
        self,
        entries: tuple[DrillAttemptItemLogEntry, ...] | list[DrillAttemptItemLogEntry],
        timezone_name: str | None = None,
    ) -> None:
        """Persist graded drill items for later per-card progress analysis."""
        if not entries:
            return
        rows = []
        for entry in entries:
            created_at = entry.created_at or _utc_now_iso()
            timezone_value = entry.timezone_name or timezone_name or self.default_timezone_name
            local_date = entry.local_date or _local_date(created_at, timezone_value)
            session_started_at = entry.session_started_at or created_at
            rows.append(
                (
                    created_at,
                    local_date,
                    timezone_value,
                    str(entry.user_id),
                    str(entry.guild_id) if entry.guild_id is not None else None,
                    str(entry.thread_id),
                    session_started_at,
                    entry.drill_type,
                    entry.item_type,
                    entry.item_index,
                    entry.note_id,
                    entry.word,
                    entry.prompt,
                    entry.answer,
                    1 if entry.correct else 0,
                    max(0.0, min(entry.score, 1.0)),
                    entry.feedback,
                )
            )
        with closing(connect_sqlite(self.path)) as connection:
            connection.executemany(
                """
                INSERT INTO drill_attempt_items (
                    created_at, local_date, timezone_name, user_id, guild_id,
                    thread_id, session_started_at, drill_type, item_type,
                    item_index, note_id, word, prompt, answer, correct, score, feedback
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            connection.commit()

    def record_quiz_attempt(self, entry: QuizLogEntry, timezone_name: str | None = None) -> None:
        """Persist one practice quiz attempt."""
        created_at = entry.created_at or _utc_now_iso()
        timezone_value = entry.timezone_name or timezone_name or self.default_timezone_name
        local_date = entry.local_date or _local_date(created_at, timezone_value)
        with closing(connect_sqlite(self.path)) as connection:
            connection.execute(
                """
                INSERT INTO quiz_attempts (
                    created_at, local_date, timezone_name, user_id, guild_id, note_id, word, quiz_type,
                    prompt, answer, correct
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at,
                    local_date,
                    timezone_value,
                    str(entry.user_id),
                    str(entry.guild_id) if entry.guild_id is not None else None,
                    entry.note_id,
                    entry.word,
                    entry.quiz_type,
                    entry.prompt,
                    entry.answer,
                    1 if entry.correct else 0,
                ),
            )
            connection.commit()

    def record_drill_session(self, entry: DrillSessionLogEntry, timezone_name: str | None = None) -> None:
        """Persist one practice drill session."""
        created_at = entry.created_at or _utc_now_iso()
        timezone_value = entry.timezone_name or timezone_name or self.default_timezone_name
        local_date = entry.local_date or _local_date(created_at, timezone_value)
        with closing(connect_sqlite(self.path)) as connection:
            connection.execute(
                """
                INSERT INTO drill_sessions (
                    created_at, local_date, timezone_name, user_id, guild_id, drill_type,
                    score, completed, cards_used
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at,
                    local_date,
                    timezone_value,
                    str(entry.user_id),
                    str(entry.guild_id) if entry.guild_id is not None else None,
                    entry.drill_type,
                    entry.score,
                    1 if entry.completed else 0,
                    entry.cards_used,
                ),
            )
            connection.commit()

    def record_writing_attempt(self, entry: WritingAttemptLogEntry, timezone_name: str | None = None) -> None:
        """Persist one structured writing attempt."""
        created_at = entry.created_at or _utc_now_iso()
        timezone_value = entry.timezone_name or timezone_name or self.default_timezone_name
        local_date = entry.local_date or _local_date(created_at, timezone_value)
        with closing(connect_sqlite(self.path)) as connection:
            connection.execute(
                """
                INSERT INTO writing_attempts (
                    created_at, local_date, timezone_name, user_id, guild_id,
                    prompt, answer, score, target_words, observations,
                    missing_words, corrected_sentences
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at,
                    local_date,
                    timezone_value,
                    str(entry.user_id),
                    str(entry.guild_id) if entry.guild_id is not None else None,
                    entry.prompt,
                    entry.answer,
                    max(0.0, min(entry.score, 1.0)),
                    entry.target_words,
                    "\n".join(entry.observations),
                    "\n".join(entry.missing_words),
                    "\n".join(entry.corrected_sentences),
                ),
            )
            connection.commit()

    def writing_progress_report(
        self,
        user_id: int,
        days: int = 30,
        *,
        now: datetime | None = None,
        timezone_name: str | None = None,
    ) -> WritingProgressReport:
        """Return aggregated writing progress for one Discord user."""
        timezone_value = timezone_name or self.default_timezone_name
        current = _coerce_aware(now or datetime.now(timezone.utc))
        since_iso = datetime.fromtimestamp(
            current.timestamp() - (max(1, days) * 24 * 60 * 60),
            timezone.utc,
        ).isoformat()
        with closing(connect_sqlite(self.path)) as connection:
            rows = connection.execute(
                """
                SELECT created_at, score, observations, missing_words
                FROM writing_attempts
                WHERE user_id = ? AND created_at >= ?
                ORDER BY created_at ASC
                """,
                (str(user_id), since_iso),
            ).fetchall()
            latest_feedback = _latest_writing_feedback(connection, user_id)
        if not rows:
            return WritingProgressReport(0, 0.0, 0.0, 0.0, (), (), (), timezone_value)
        scores = [float(row[1] or 0.0) for row in rows]
        midpoint = max(1, len(scores) // 2)
        previous_scores = scores[:midpoint]
        recent_scores = scores[midpoint:] or scores
        observations = _count_lines(row[2] for row in rows)
        missing_words = _count_lines(row[3] for row in rows)
        return WritingProgressReport(
            attempts=len(rows),
            average_score=sum(scores) / len(scores),
            recent_average_score=sum(recent_scores) / len(recent_scores),
            previous_average_score=sum(previous_scores) / len(previous_scores),
            common_observations=tuple(observations[:5]),
            common_missing_words=tuple(missing_words[:5]),
            latest_feedback=latest_feedback,
            timezone_name=timezone_value,
        )

    def record_reminder_sent(self, entry: ReminderSendLogEntry) -> None:
        """Persist that a reminder was sent, ignoring duplicate stage sends."""
        created_at = entry.created_at or _utc_now_iso()
        with closing(connect_sqlite(self.path)) as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO reminder_sends (
                    created_at, local_date, timezone_name, user_id, guild_id,
                    stage, message
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at,
                    entry.local_date,
                    entry.timezone_name,
                    str(entry.user_id),
                    str(entry.guild_id) if entry.guild_id is not None else None,
                    entry.stage,
                    entry.message,
                ),
            )
            connection.commit()

    def recent_reminders_for_user(self, user_id: int, limit: int = 3) -> tuple[ReminderSendLogEntry, ...]:
        """Return recent sent reminders for practice context."""
        safe_limit = max(1, min(limit, 10))
        with closing(connect_sqlite(self.path)) as connection:
            rows = connection.execute(
                """
                SELECT user_id, guild_id, stage, local_date, timezone_name, message, created_at
                FROM reminder_sends
                WHERE user_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (str(user_id), safe_limit),
            ).fetchall()
        return tuple(_reminder_send_from_row(row) for row in rows)

    def reminder_sent(self, user_id: int, local_date: str, stage: str) -> bool:
        """Return whether a reminder was already sent for the user/date/stage."""
        with closing(connect_sqlite(self.path)) as connection:
            cursor = connection.execute(
                """
                SELECT 1
                FROM reminder_sends
                WHERE user_id = ? AND local_date = ? AND stage = ?
                LIMIT 1
                """,
                (str(user_id), local_date, stage),
            )
            return cursor.fetchone() is not None

    def stats_for_user(
        self,
        user_id: int,
        now: datetime | None = None,
        timezone_name: str | None = None,
    ) -> PracticeStats:
        """Return today/week quiz stats for one Discord user."""
        timezone_value = timezone_name or self.default_timezone_name
        current = _coerce_aware(now or datetime.now(timezone.utc))
        today_local = current.astimezone(_zoneinfo(timezone_value)).date().isoformat()
        week_start = current.timestamp() - (7 * 24 * 60 * 60)
        week_start_iso = datetime.fromtimestamp(week_start, timezone.utc).isoformat()
        with closing(connect_sqlite(self.path)) as connection:
            today_correct, today_total = _count_stats(
                connection,
                user_id=user_id,
                local_date=today_local,
            )
            week_correct, week_total = _count_stats(
                connection,
                user_id=user_id,
                since_iso=week_start_iso,
            )
            most_missed = tuple(_most_missed(connection, user_id, week_start_iso))
            drill_types = tuple(_drill_type_stats(connection, user_id, week_start_iso))
            drill_streak_days = _drill_streak_days(connection, user_id, today_local)
            drill_items_correct, drill_items_total = _drill_item_stats(connection, user_id, week_start_iso)
        return PracticeStats(
            today_correct=today_correct,
            today_total=today_total,
            week_correct=week_correct,
            week_total=week_total,
            most_missed=most_missed,
            drill_types=drill_types,
            drill_streak_days=drill_streak_days,
            drill_items_correct=drill_items_correct,
            drill_items_total=drill_items_total,
            timezone_name=timezone_value,
        )

    def completed_drill_types_for_date(self, user_id: int, local_date: str) -> tuple[str, ...]:
        """Return completed drill types for one user-local date."""
        with closing(connect_sqlite(self.path)) as connection:
            cursor = connection.execute(
                """
                SELECT DISTINCT drill_type
                FROM drill_sessions
                WHERE user_id = ? AND local_date = ? AND completed = 1
                ORDER BY drill_type ASC
                """,
                (str(user_id), local_date),
            )
            return tuple(str(row[0]) for row in cursor.fetchall())

    def completed_quiz_types_for_date(self, user_id: int, local_date: str) -> tuple[str, ...]:
        """Return quiz types attempted by one user on one local date."""
        with closing(connect_sqlite(self.path)) as connection:
            cursor = connection.execute(
                """
                SELECT DISTINCT quiz_type
                FROM quiz_attempts
                WHERE user_id = ? AND COALESCE(local_date, substr(created_at, 1, 10)) = ?
                ORDER BY quiz_type ASC
                """,
                (str(user_id), local_date),
            )
            return tuple(str(row[0]) for row in cursor.fetchall())

    def upsert_reminder_user(self, user: ReminderUser) -> None:
        """Create or update one reminder enrollment."""
        with closing(connect_sqlite(self.path)) as connection:
            connection.execute(
                """
                INSERT INTO reminder_users (user_id, guild_id, channel_id, timezone_name, enabled)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    guild_id = excluded.guild_id,
                    channel_id = excluded.channel_id,
                    timezone_name = excluded.timezone_name,
                    enabled = excluded.enabled
                """,
                (
                    str(user.user_id),
                    str(user.guild_id) if user.guild_id is not None else None,
                    str(user.channel_id) if user.channel_id is not None else None,
                    user.timezone_name,
                    1 if user.enabled else 0,
                ),
            )
            connection.commit()

    def disable_reminder_user(self, user_id: int) -> None:
        """Disable reminder enrollment for one user."""
        with closing(connect_sqlite(self.path)) as connection:
            connection.execute(
                "UPDATE reminder_users SET enabled = 0 WHERE user_id = ?",
                (str(user_id),),
            )
            connection.commit()

    def enabled_reminder_users(self) -> tuple[ReminderUser, ...]:
        """Return users enrolled for reminders."""
        with closing(connect_sqlite(self.path)) as connection:
            cursor = connection.execute(
                """
                SELECT user_id, guild_id, channel_id, timezone_name, enabled
                FROM reminder_users
                WHERE enabled = 1
                ORDER BY user_id ASC
                """
            )
            return tuple(_reminder_user_from_row(row) for row in cursor.fetchall())

def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _zoneinfo(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def _coerce_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _local_date(created_at: str, timezone_name: str) -> str:
    parsed = _coerce_aware(datetime.fromisoformat(created_at))
    return parsed.astimezone(_zoneinfo(timezone_name)).date().isoformat()


def _count_stats(
    connection: sqlite3.Connection,
    *,
    user_id: int,
    local_date: str | None = None,
    since_iso: str | None = None,
) -> tuple[int, int]:
    if local_date is not None:
        cursor = connection.execute(
            """
            SELECT COALESCE(SUM(correct), 0), COUNT(*)
            FROM quiz_attempts
            WHERE user_id = ? AND COALESCE(local_date, substr(created_at, 1, 10)) = ?
            """,
            (str(user_id), local_date),
        )
    else:
        cursor = connection.execute(
            """
            SELECT COALESCE(SUM(correct), 0), COUNT(*)
            FROM quiz_attempts
            WHERE user_id = ? AND created_at >= ?
            """,
            (str(user_id), since_iso),
        )
    correct, total = cursor.fetchone()
    return int(correct or 0), int(total or 0)


def _most_missed(
    connection: sqlite3.Connection,
    user_id: int,
    since_iso: str,
) -> list[tuple[str, int]]:
    cursor = connection.execute(
        """
        SELECT word, COUNT(*) AS misses
        FROM quiz_attempts
        WHERE user_id = ? AND created_at >= ? AND correct = 0
        GROUP BY word
        ORDER BY misses DESC, word ASC
        LIMIT 5
        """,
        (str(user_id), since_iso),
    )
    return [(str(word), int(count)) for word, count in cursor.fetchall()]


def _drill_type_stats(
    connection: sqlite3.Connection,
    user_id: int,
    since_iso: str,
) -> list[DrillTypeStats]:
    cursor = connection.execute(
        """
        SELECT drill_type, COALESCE(SUM(completed), 0), COUNT(*), COALESCE(AVG(score), 0)
        FROM drill_sessions
        WHERE user_id = ? AND created_at >= ?
        GROUP BY drill_type
        ORDER BY drill_type ASC
        """,
        (str(user_id), since_iso),
    )
    return [
        DrillTypeStats(str(drill_type), int(completed or 0), int(total or 0), float(average or 0.0))
        for drill_type, completed, total, average in cursor.fetchall()
    ]


def _drill_item_stats(
    connection: sqlite3.Connection,
    user_id: int,
    since_iso: str,
) -> tuple[int, int]:
    cursor = connection.execute(
        """
        SELECT COALESCE(SUM(correct), 0), COUNT(*)
        FROM drill_attempt_items
        WHERE user_id = ? AND created_at >= ?
        """,
        (str(user_id), since_iso),
    )
    correct, total = cursor.fetchone()
    return int(correct or 0), int(total or 0)


def _drill_streak_days(
    connection: sqlite3.Connection,
    user_id: int,
    today_local: str,
) -> int:
    cursor = connection.execute(
        """
        SELECT DISTINCT local_date
        FROM drill_sessions
        WHERE user_id = ? AND completed = 1 AND local_date <= ?
        ORDER BY local_date DESC
        """,
        (str(user_id), today_local),
    )
    completed_dates = {str(row[0]) for row in cursor.fetchall()}
    if today_local not in completed_dates:
        return 0
    streak = 0
    current = datetime.fromisoformat(today_local).date()
    while current.isoformat() in completed_dates:
        streak += 1
        current = current.fromordinal(current.toordinal() - 1)
    return streak


def _count_lines(values: Iterable[object]) -> list[tuple[str, int]]:
    counts: dict[str, int] = {}
    for value in values:
        for line in str(value or "").splitlines():
            cleaned = line.strip()
            if not cleaned:
                continue
            counts[cleaned] = counts.get(cleaned, 0) + 1
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def _latest_writing_feedback(connection: sqlite3.Connection, user_id: int) -> tuple[str, ...]:
    cursor = connection.execute(
        """
        SELECT observations
        FROM writing_attempts
        WHERE user_id = ?
        ORDER BY created_at DESC
        LIMIT 1
        """,
        (str(user_id),),
    )
    row = cursor.fetchone()
    if row is None:
        return ()
    return tuple(line.strip() for line in str(row[0] or "").splitlines() if line.strip())


def _reminder_send_from_row(row: tuple) -> ReminderSendLogEntry:
    user_id, guild_id, stage, local_date, timezone_name, message, created_at = row
    return ReminderSendLogEntry(
        user_id=int(user_id),
        guild_id=int(guild_id) if guild_id is not None else None,
        stage=str(stage),
        local_date=str(local_date),
        timezone_name=str(timezone_name),
        message=str(message),
        created_at=str(created_at),
    )


def _reminder_user_from_row(row: tuple) -> ReminderUser:
    user_id, guild_id, channel_id, timezone_name, enabled = row
    return ReminderUser(
        user_id=int(user_id),
        guild_id=int(guild_id) if guild_id is not None else None,
        channel_id=int(channel_id) if channel_id is not None else None,
        timezone_name=str(timezone_name),
        enabled=bool(enabled),
    )
