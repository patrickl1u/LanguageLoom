"""Migration of registered Anki account state into canonical accounts."""

from __future__ import annotations

import sqlite3

from anki_builder_app.persistence.sqlite import (
    ensure_sqlite_column,
    sqlite_table_exists,
)

from .legacy_identity import ensure_discord_user


def migrate_legacy_accounts(connection: sqlite3.Connection) -> None:
    """Backfill canonical account registration and sync metadata."""

    connection.row_factory = sqlite3.Row
    ensure_sqlite_column(
        connection,
        "anki_accounts",
        "display_label",
        "TEXT NOT NULL DEFAULT ''",
    )
    if not sqlite_table_exists(connection, "registered_anki_accounts"):
        return
    for row in connection.execute(
        "SELECT * FROM registered_anki_accounts ORDER BY CAST(discord_user_id AS INTEGER)"
    ):
        subject = str(int(str(row["discord_user_id"])))
        display_label = str(row["display_label"] or f"Discord User {subject}")
        app_user_id = ensure_discord_user(
            connection,
            subject,
            display_label,
        )
        existing_account = connection.execute(
            "SELECT account_id FROM anki_accounts WHERE app_user_id = ?",
            (app_user_id,),
        ).fetchone()
        account_id = (
            str(existing_account["account_id"])
            if existing_account is not None
            else f"user-{app_user_id}"
        )
        registration_status = (
            "registered"
            if str(row["status"] or "active").strip().casefold() == "active"
            else "disabled"
        )
        connection.execute(
            """
            INSERT INTO anki_accounts (
                account_id, app_user_id, display_label, anki_connect_url,
                registration_status, sync_status, last_sync_at,
                last_sync_error, registration_payload_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id) DO UPDATE SET
                display_label = excluded.display_label,
                registration_status = excluded.registration_status,
                sync_status = excluded.sync_status,
                last_sync_at = excluded.last_sync_at,
                last_sync_error = excluded.last_sync_error,
                registration_payload_json = excluded.registration_payload_json,
                created_at = excluded.created_at,
                updated_at = excluded.updated_at
            """,
            (
                account_id,
                app_user_id,
                display_label,
                registration_status,
                str(row["last_sync_status"] or "idle"),
                str(row["last_sync_at"] or ""),
                str(row["last_sync_error"] or ""),
                str(row["sync_state_json"] or "{}"),
                str(row["created_at"]),
                str(row["updated_at"]),
            ),
        )
