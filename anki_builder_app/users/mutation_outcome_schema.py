"""Durable committed-mutation and post-write sync outcomes."""

from __future__ import annotations

import sqlite3


def create_mutation_outcome_schema(connection: sqlite3.Connection) -> None:
    """Create the durable post-write synchronization outcome ledger."""

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS anki_mutation_outcomes (
            mutation_id TEXT PRIMARY KEY,
            app_user_id INTEGER NOT NULL,
            operation_name TEXT NOT NULL,
            commit_state TEXT NOT NULL,
            sync_state TEXT NOT NULL,
            sync_job_id TEXT NOT NULL DEFAULT '',
            error_code TEXT NOT NULL DEFAULT '',
            error_type TEXT NOT NULL DEFAULT '',
            error_text TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(app_user_id) REFERENCES app_users(id) ON DELETE CASCADE
        )
        """
    )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_anki_mutation_outcomes_user_updated
        ON anki_mutation_outcomes(app_user_id, updated_at)
        """
    )
