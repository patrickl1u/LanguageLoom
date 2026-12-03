"""Tests for SQLite-backed practice activity logging."""

from __future__ import annotations

import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
import unittest

from anki_builder_app.practice.domain.activity import (
    DrillAttemptItemLogEntry,
    DrillSessionLogEntry,
    QuizLogEntry,
    ReminderSendLogEntry,
    ReminderUser,
    WritingAttemptLogEntry,
)
from anki_builder_app.practice.infrastructure.persistence.activity_log import PracticeActivityLog


class PracticeActivityLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name) / "practice.sqlite3"
        self.log = PracticeActivityLog(self.path)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_initialize_migrates_legacy_quiz_table_columns(self) -> None:
        legacy_path = Path(self.temp_dir.name) / "legacy.sqlite3"
        connection = sqlite3.connect(legacy_path)
        try:
            connection.execute(
                """
                CREATE TABLE quiz_attempts (
                    id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, user_id TEXT NOT NULL,
                    guild_id TEXT, note_id INTEGER NOT NULL, word TEXT NOT NULL,
                    quiz_type TEXT NOT NULL, prompt TEXT NOT NULL, answer TEXT NOT NULL,
                    correct INTEGER NOT NULL
                )
                """
            )
            connection.commit()
        finally:
            connection.close()

        PracticeActivityLog(legacy_path)

        connection = sqlite3.connect(legacy_path)
        try:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(quiz_attempts)")}
        finally:
            connection.close()
        self.assertIn("local_date", columns)
        self.assertIn("timezone_name", columns)

    def test_quiz_drill_and_item_records_feed_stats_and_completed_types(self) -> None:
        for word, correct, quiz_type in [
            ("missed", False, "weak"),
            ("missed", False, "weak"),
            ("known", True, "due"),
        ]:
            self.log.record_quiz_attempt(
                QuizLogEntry(
                    user_id=1,
                    guild_id=2,
                    note_id=3,
                    word=word,
                    quiz_type=quiz_type,
                    prompt="prompt",
                    answer="answer",
                    correct=correct,
                    created_at="2026-05-30T12:00:00+00:00",
                )
            )
        for date_value, score in [("2026-05-29", 0.5), ("2026-05-30", 1.0)]:
            self.log.record_drill_session(
                DrillSessionLogEntry(
                    user_id=1,
                    guild_id=None,
                    drill_type="reading",
                    score=score,
                    completed=True,
                    cards_used="one",
                    created_at=f"{date_value}T12:00:00+00:00",
                )
            )
        self.log.record_drill_attempt_items(
            [
                DrillAttemptItemLogEntry(
                    user_id=1,
                    guild_id=None,
                    thread_id=10,
                    drill_type="reading",
                    item_type="question",
                    item_index=1,
                    prompt="prompt",
                    answer="answer",
                    correct=True,
                    feedback="good",
                    score=2.0,
                    created_at="2026-05-30T12:00:00+00:00",
                ),
                DrillAttemptItemLogEntry(
                    user_id=1,
                    guild_id=None,
                    thread_id=10,
                    drill_type="reading",
                    item_type="question",
                    item_index=2,
                    prompt="prompt",
                    answer="answer",
                    correct=False,
                    feedback="retry",
                    score=-1.0,
                    created_at="2026-05-30T12:00:00+00:00",
                ),
            ]
        )

        stats = self.log.stats_for_user(
            1,
            now=datetime(2026, 5, 30, 13, 0, tzinfo=timezone.utc),
        )

        self.assertEqual((stats.today_correct, stats.today_total), (1, 3))
        self.assertEqual((stats.week_correct, stats.week_total), (1, 3))
        self.assertEqual(stats.most_missed, (("missed", 2),))
        self.assertEqual(stats.drill_streak_days, 2)
        self.assertEqual((stats.drill_items_correct, stats.drill_items_total), (1, 2))
        self.assertEqual(stats.drill_types[0].average_score, 0.75)
        self.assertEqual(self.log.completed_drill_types_for_date(1, "2026-05-30"), ("reading",))
        self.assertEqual(self.log.completed_quiz_types_for_date(1, "2026-05-30"), ("due", "weak"))

    def test_timezone_local_date_and_invalid_timezone_fallback_are_stable(self) -> None:
        self.log.record_quiz_attempt(
            QuizLogEntry(
                user_id=1,
                guild_id=None,
                note_id=1,
                word="word",
                quiz_type="due",
                prompt="prompt",
                answer="answer",
                correct=True,
                created_at="2026-05-30T01:00:00+00:00",
            ),
            timezone_name="America/Los_Angeles",
        )

        self.assertEqual(self.log.completed_quiz_types_for_date(1, "2026-05-29"), ("due",))
        stats = self.log.stats_for_user(
            1,
            now=datetime(2026, 5, 30, 1, 30),
            timezone_name="Invalid/Timezone",
        )
        self.assertEqual(stats.timezone_name, "Invalid/Timezone")

    def test_writing_progress_aggregates_periods_and_latest_feedback(self) -> None:
        for created_at, score, observation, missing in [
            ("2026-05-27T12:00:00+00:00", -1.0, "grammar", "one"),
            ("2026-05-28T12:00:00+00:00", 0.5, "grammar", "two"),
            ("2026-05-29T12:00:00+00:00", 2.0, "word choice", "one"),
        ]:
            self.log.record_writing_attempt(
                WritingAttemptLogEntry(
                    user_id=1,
                    guild_id=None,
                    prompt="prompt",
                    answer="answer",
                    score=score,
                    target_words="one two",
                    observations=(observation,),
                    missing_words=(missing,),
                    corrected_sentences=("corrected",),
                    created_at=created_at,
                )
            )

        report = self.log.writing_progress_report(
            1,
            now=datetime(2026, 5, 30, tzinfo=timezone.utc),
            days=7,
        )

        self.assertEqual(report.attempts, 3)
        self.assertAlmostEqual(report.average_score, 0.5)
        self.assertEqual(report.previous_average_score, 0.0)
        self.assertEqual(report.recent_average_score, 0.75)
        self.assertEqual(report.common_observations[0], ("grammar", 2))
        self.assertEqual(report.common_missing_words[0], ("one", 2))
        self.assertEqual(report.latest_feedback, ("word choice",))
        self.assertEqual(self.log.writing_progress_report(99).attempts, 0)

    def test_reminders_are_idempotent_bounded_and_round_trip(self) -> None:
        first = ReminderSendLogEntry(
            user_id=1,
            guild_id=2,
            stage="morning",
            local_date="2026-05-30",
            timezone_name="UTC",
            message="first",
            created_at="2026-05-30T08:00:00+00:00",
        )
        duplicate = ReminderSendLogEntry(
            **{**first.__dict__, "message": "duplicate", "created_at": "2026-05-30T09:00:00+00:00"}
        )
        self.log.record_reminder_sent(first)
        self.log.record_reminder_sent(duplicate)

        self.assertTrue(self.log.reminder_sent(1, "2026-05-30", "morning"))
        self.assertFalse(self.log.reminder_sent(1, "2026-05-30", "evening"))
        reminders = self.log.recent_reminders_for_user(1, limit=0)
        self.assertEqual(len(reminders), 1)
        self.assertEqual(reminders[0].message, "first")

    def test_reminder_enrollment_upserts_disables_and_filters(self) -> None:
        self.log.upsert_reminder_user(ReminderUser(2, None, 20, "UTC", True))
        self.log.upsert_reminder_user(ReminderUser(1, 10, 11, "America/Los_Angeles", True))
        self.log.upsert_reminder_user(ReminderUser(1, 12, 13, "UTC", True))

        users = self.log.enabled_reminder_users()

        self.assertEqual([user.user_id for user in users], [1, 2])
        self.assertEqual((users[0].guild_id, users[0].channel_id, users[0].timezone_name), (12, 13, "UTC"))
        self.log.disable_reminder_user(1)
        self.assertEqual([user.user_id for user in self.log.enabled_reminder_users()], [2])


if __name__ == "__main__":
    unittest.main()
