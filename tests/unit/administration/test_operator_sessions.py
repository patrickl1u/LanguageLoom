"""Tests for anonymous server-side operator session selection."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.administration.operator_sessions import (
    OperatorSessionRepository,
)
from tests.helpers.canonical_users import canonical_user_adapters


class OperatorSessionRepositoryTests(unittest.TestCase):
    def test_selection_and_clear_are_server_side_and_audited(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            selected = users.identities.create_user("Selected")
            repository = OperatorSessionRepository(users.database, users.identities)

            initial = repository.resolve_session("browser-session")
            acting = repository.select_user(
                session_id=initial.session_id,
                selected_app_user_id=selected.id,
            )
            cleared = repository.clear_selection(session_id=initial.session_id)
            events = repository.events_for_session(initial.session_id)

        self.assertIsNone(initial.effective_app_user_id)
        self.assertEqual(acting.effective_app_user_id, selected.id)
        self.assertIsNone(cleared.effective_app_user_id)
        self.assertNotEqual(acting.csrf_token, initial.csrf_token)
        self.assertNotEqual(cleared.csrf_token, acting.csrf_token)
        self.assertEqual([event.action for event in events], ["select", "clear"])
        self.assertIsNone(events[0].previous_app_user_id)
        self.assertEqual(events[0].effective_app_user_id, selected.id)
        self.assertEqual(events[1].previous_app_user_id, selected.id)
        self.assertIsNone(events[1].effective_app_user_id)

    def test_selection_rejects_missing_session_and_invalid_user(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            disabled = users.identities.create_user("Disabled", status="disabled")
            repository = OperatorSessionRepository(users.database, users.identities)
            repository.resolve_session("browser-session")

            with self.assertRaisesRegex(LookupError, "session not found"):
                repository.clear_selection(session_id="missing-session")
            with self.assertRaisesRegex(LookupError, "selected application user"):
                repository.select_user(
                    session_id="browser-session",
                    selected_app_user_id=9999,
                )
            with self.assertRaisesRegex(ValueError, "not active"):
                repository.select_user(
                    session_id="browser-session",
                    selected_app_user_id=disabled.id,
                )
            with self.assertRaisesRegex(ValueError, "session id"):
                repository.session_by_id("  ", max_age_seconds=3600)
            with self.assertRaisesRegex(ValueError, "max age"):
                repository.session_by_id("browser-session", max_age_seconds=0)

    def test_deleting_selected_user_clears_server_side_selection(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            selected = users.identities.create_user("Selected")
            repository = OperatorSessionRepository(users.database, users.identities)
            repository.resolve_session("browser-session")
            repository.select_user(
                session_id="browser-session",
                selected_app_user_id=selected.id,
            )

            users.identities.delete_user(selected.id)
            stored = repository.session_by_id(
                "browser-session",
                max_age_seconds=3600,
            )

        self.assertIsNone(stored.selected_app_user_id)
        self.assertIsNone(stored.effective_app_user_id)

    def test_each_operator_session_has_a_unique_stable_csrf_token(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = OperatorSessionRepository(users.database, users.identities)

            first = repository.resolve_session("first-session")
            refreshed = repository.resolve_session("first-session")
            second = repository.resolve_session("second-session")

        self.assertTrue(first.csrf_token)
        self.assertEqual(refreshed.csrf_token, first.csrf_token)
        self.assertNotEqual(second.csrf_token, first.csrf_token)

    def test_expired_operator_session_is_deleted(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = OperatorSessionRepository(users.database, users.identities)
            repository.resolve_session("expired-session")
            with sqlite3.connect(users.database.path) as connection:
                connection.execute(
                    "UPDATE web_operator_sessions SET last_seen_at = ? WHERE session_id = ?",
                    ("2000-01-01 00:00:00", "expired-session"),
                )

            expired = repository.session_by_id(
                "expired-session",
                max_age_seconds=3600,
            )
            with sqlite3.connect(users.database.path) as connection:
                row = connection.execute(
                    "SELECT 1 FROM web_operator_sessions WHERE session_id = ?",
                    ("expired-session",),
                ).fetchone()

        self.assertIsNone(expired)
        self.assertIsNone(row)


if __name__ == "__main__":
    unittest.main()
