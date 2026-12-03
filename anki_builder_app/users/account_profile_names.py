"""Migration to bind canonical accounts to physical Anki profile names."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from .profile_names import IDLE_ANKI_PROFILE_NAME

from .identities import DISCORD_IDENTITY_PROVIDER


def add_account_profile_names(connection: sqlite3.Connection) -> None:
    """Backfill explicit physical profile ownership for every account."""

    connection.execute(
        "ALTER TABLE anki_accounts ADD COLUMN anki_profile_name TEXT"
    )
    connection.execute(
        """
        UPDATE anki_accounts
        SET anki_profile_name = (
            SELECT 'AnkiBuilderUser-' || i.provider_subject
            FROM external_identities i
            WHERE i.app_user_id = anki_accounts.app_user_id
              AND i.provider = ?
            LIMIT 1
        )
        WHERE app_user_id IS NOT NULL
        """,
        (DISCORD_IDENTITY_PROVIDER,),
    )
    missing_owned = connection.execute(
        """
        SELECT account_id
        FROM anki_accounts
        WHERE app_user_id IS NOT NULL
          AND COALESCE(TRIM(anki_profile_name), '') = ''
        LIMIT 1
        """
    ).fetchone()
    if missing_owned is not None:
        raise RuntimeError(
            "owned Anki account has no Discord identity: "
            f"{missing_owned['account_id']}"
        )
    connection.execute(
        """
        UPDATE anki_accounts
        SET anki_profile_name = CASE
            WHEN account_id = 'system-primary' THEN ?
            ELSE 'AnkiBuilderSystem-' || account_id
        END
        WHERE app_user_id IS NULL
        """,
        (IDLE_ANKI_PROFILE_NAME,),
    )
    _queue_initial_profile_syncs(connection)
    connection.execute(
        """
        CREATE UNIQUE INDEX uq_anki_accounts_runtime_profile
        ON anki_accounts(anki_runtime_id, anki_profile_name)
        """
    )
    connection.execute(
        """
        CREATE TRIGGER anki_accounts_require_profile_name_insert
        BEFORE INSERT ON anki_accounts
        WHEN NEW.anki_profile_name IS NULL
          OR TRIM(NEW.anki_profile_name) = ''
        BEGIN
            SELECT RAISE(ABORT, 'anki_profile_name is required');
        END
        """
    )
    connection.execute(
        """
        CREATE TRIGGER anki_accounts_require_profile_name_update
        BEFORE UPDATE OF anki_profile_name ON anki_accounts
        WHEN NEW.anki_profile_name IS NULL
          OR TRIM(NEW.anki_profile_name) = ''
        BEGIN
            SELECT RAISE(ABORT, 'anki_profile_name is required');
        END
        """
    )


def _queue_initial_profile_syncs(connection: sqlite3.Connection) -> None:
    """Fence migrated accounts until their isolated profiles are downloaded."""

    accounts = connection.execute(
        """
        SELECT a.app_user_id,
               COUNT(t.target_id) AS profile_count
        FROM anki_accounts a
        JOIN study_targets t ON t.anki_account_id = a.account_id
        WHERE a.app_user_id IS NOT NULL
          AND a.registration_status = 'registered'
          AND t.enabled = 1
        GROUP BY a.app_user_id
        ORDER BY a.app_user_id
        """
    ).fetchall()
    now = datetime.now(UTC).isoformat(timespec="seconds")
    for row in accounts:
        app_user_id = int(row["app_user_id"])
        connection.execute(
            """
            UPDATE anki_accounts
            SET registration_status = 'syncing',
                sync_status = 'pending',
                last_sync_error = '',
                updated_at = CURRENT_TIMESTAMP
            WHERE app_user_id = ?
            """,
            (app_user_id,),
        )
        active = connection.execute(
            """
            SELECT 1
            FROM anki_user_sync_queue
            WHERE app_user_id = ? AND status IN ('pending', 'running')
            LIMIT 1
            """,
            (app_user_id,),
        ).fetchone()
        if active is not None:
            continue
        connection.execute(
            """
            INSERT INTO anki_user_sync_queue (
                id, app_user_id, status, attempts, max_attempts,
                error_text, profile_count, created_at, updated_at,
                started_at, finished_at, lease_token, lease_expires_at
            ) VALUES (?, ?, 'pending', 0, 3, '', ?, ?, ?, '', '', '', '')
            """,
            (
                f"initial-profile-sync-{app_user_id}",
                app_user_id,
                int(row["profile_count"]),
                now,
                now,
            ),
        )
