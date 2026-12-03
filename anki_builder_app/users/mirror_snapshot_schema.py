"""Schema migration for sanitized read-only mirror inventories."""

from __future__ import annotations

import sqlite3


def create_mirror_snapshot_schema(connection: sqlite3.Connection) -> None:
    """Persist the last verified inventory without storing sync credentials."""

    connection.execute(
        """
        CREATE TABLE anki_mirror_snapshots (
            account_id TEXT PRIMARY KEY,
            note_count INTEGER NOT NULL CHECK(note_count >= 0),
            card_count INTEGER NOT NULL CHECK(card_count >= 0),
            media_file_count INTEGER NOT NULL CHECK(media_file_count >= 0),
            refreshed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(account_id) REFERENCES anki_accounts(account_id)
                ON DELETE CASCADE
        )
        """
    )
