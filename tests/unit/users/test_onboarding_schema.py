"""Tests for durable onboarding schema constraints."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.persistence.sqlite import connect_sqlite


class OnboardingSchemaTests(unittest.TestCase):
    def test_status_and_approval_references_are_constrained(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = canonical_user_adapters(path)
            requested = users.identities.create_user("Requested")
            approver = users.identities.create_user("Approver")
            with closing(connect_sqlite(path)) as connection:
                connection.execute(
                    """
                    INSERT INTO user_onboarding_requests (
                        app_user_id, status, approved_by_app_user_id
                    ) VALUES (?, 'approved', ?)
                    """,
                    (requested.id, approver.id),
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    connection.execute(
                        """
                        INSERT INTO user_onboarding_requests (
                            app_user_id, status
                        ) VALUES (?, 'unknown')
                        """,
                        (approver.id,),
                    )
                connection.execute(
                    "DELETE FROM app_users WHERE id = ?",
                    (approver.id,),
                )
                approval = connection.execute(
                    """
                    SELECT approved_by_app_user_id
                    FROM user_onboarding_requests
                    WHERE app_user_id = ?
                    """,
                    (requested.id,),
                ).fetchone()
                connection.execute(
                    "DELETE FROM app_users WHERE id = ?",
                    (requested.id,),
                )
                remaining = connection.execute(
                    "SELECT COUNT(*) FROM user_onboarding_requests"
                ).fetchone()
                connection.commit()

        self.assertIsNone(approval["approved_by_app_user_id"])
        self.assertEqual(int(remaining[0]), 0)


if __name__ == "__main__":
    unittest.main()
