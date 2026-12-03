"""Shared identity creation for legacy persistence migrations."""

from __future__ import annotations

import sqlite3

from .identities import DISCORD_IDENTITY_PROVIDER


def ensure_discord_user(
    connection: sqlite3.Connection,
    subject: str,
    display_name: str | None = None,
) -> int:
    """Return the canonical user for one normalized legacy Discord subject."""

    row = connection.execute(
        """
        SELECT app_user_id FROM external_identities
        WHERE provider = ? AND provider_subject = ?
        """,
        (DISCORD_IDENTITY_PROVIDER, subject),
    ).fetchone()
    if row is not None:
        return int(row[0])
    cursor = connection.execute(
        "INSERT INTO app_users (display_name, status) VALUES (?, 'active')",
        (display_name or f"Discord User {subject}",),
    )
    app_user_id = cursor.lastrowid
    if app_user_id is None:
        raise RuntimeError("SQLite did not return a migrated legacy owner id")
    connection.execute(
        """
        INSERT INTO external_identities (app_user_id, provider, provider_subject)
        VALUES (?, ?, ?)
        """,
        (int(app_user_id), DISCORD_IDENTITY_PROVIDER, subject),
    )
    return int(app_user_id)
