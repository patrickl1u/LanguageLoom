"""Durable recovery journal schema for Auto-Split family mutations."""

from __future__ import annotations

import sqlite3


def create_auto_split_mutation_schema(connection: sqlite3.Connection) -> None:
    """Create the compare-and-set family mutation journal."""

    connection.execute(
        """
        CREATE TABLE auto_split_family_mutations (
            operation_id TEXT PRIMARY KEY,
            app_user_id INTEGER NOT NULL,
            profile_id TEXT NOT NULL,
            entrypoint TEXT NOT NULL CHECK(entrypoint IN ('selective_add', 'rebuild')),
            phase TEXT NOT NULL CHECK(phase IN (
                'prepared',
                'notes_created',
                'suspension_verified',
                'preserved_note_updated',
                'committed',
                'recovery_required'
            )),
            payload_json TEXT NOT NULL,
            error_code TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(app_user_id) REFERENCES app_users(id) ON DELETE CASCADE
        )
        """
    )
    connection.execute(
        """
        CREATE INDEX idx_auto_split_family_mutations_recovery
        ON auto_split_family_mutations(app_user_id, phase, updated_at)
        """
    )
    connection.execute(
        """
        CREATE UNIQUE INDEX uq_auto_split_family_mutations_nonterminal_user
        ON auto_split_family_mutations(app_user_id)
        WHERE phase <> 'committed'
        """
    )
