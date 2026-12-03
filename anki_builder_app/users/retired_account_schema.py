"""Source-preserving metadata for explicitly replaced Anki connections."""

from __future__ import annotations

import sqlite3


def create_retired_account_schema(connection: sqlite3.Connection) -> None:
    """Add storage only; never rewrite existing account or profile bindings."""

    connection.execute(
        """
        CREATE TABLE retired_anki_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            app_user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
            runtime_id TEXT NOT NULL,
            profile_name TEXT NOT NULL,
            replacement_profile_name TEXT NOT NULL,
            account_json TEXT NOT NULL,
            targets_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(runtime_id, profile_name)
        )
        """
    )
