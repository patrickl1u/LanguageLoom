"""Migration for persisted Anki account access modes."""

from __future__ import annotations

import sqlite3


def add_account_access_modes(connection: sqlite3.Connection) -> None:
    """Mark existing accounts read-write and constrain future values."""

    connection.execute(
        """
        ALTER TABLE anki_accounts
        ADD COLUMN access_mode TEXT NOT NULL DEFAULT 'read_write'
        CHECK(access_mode IN ('read_write', 'read_only'))
        """
    )
