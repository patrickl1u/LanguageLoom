"""Schema for durable destination-profile recovery receipts."""

from __future__ import annotations

import sqlite3


SERVER_DOWNLOAD_RECOVERY_TABLE = "anki_server_download_recoveries"


def create_server_download_recovery_schema(
    connection: sqlite3.Connection,
) -> None:
    """Create the destination-migration receipt schema for a new database."""

    _create_table(connection)
    _create_indexes(connection)


def migrate_server_download_recovery_to_destination(
    connection: sqlite3.Connection,
) -> None:
    """Replace the same-PVC receipt while retaining completed history.

    An unfinished legacy receipt authorized destruction of its source PVC and
    cannot safely be promoted into the source-preserving contract. Refuse that
    ambiguous state instead of silently granting a new destination authority.
    """

    columns = {
        str(row[1])
        for row in connection.execute(
            f"PRAGMA table_info({SERVER_DOWNLOAD_RECOVERY_TABLE})"
        )
    }
    if "source_runtime_id" in columns:
        return
    active = connection.execute(
        f"""
        SELECT COUNT(*)
        FROM {SERVER_DOWNLOAD_RECOVERY_TABLE}
        WHERE phase <> 'completed'
        """
    ).fetchone()
    if active is not None and int(active[0]) != 0:
        raise RuntimeError(
            "unfinished legacy server-download recovery requires explicit disposition"
        )

    legacy_table = f"{SERVER_DOWNLOAD_RECOVERY_TABLE}_legacy_v1"
    connection.execute(
        f"ALTER TABLE {SERVER_DOWNLOAD_RECOVERY_TABLE} RENAME TO {legacy_table}"
    )
    _create_table(connection)
    connection.execute(
        f"""
        INSERT INTO {SERVER_DOWNLOAD_RECOVERY_TABLE} (
            sync_job_id, schema_version, app_user_id, operation_id,
            discord_user_id, maintenance_owner, account_id, source_runtime_id,
            destination_runtime_id, destination_pvc_name, profile_name,
            target_id, deck_name, model_name, source_inventory_sha256,
            registration_state_sha256, target_snapshot_sha256,
            authorization_sha256, expected_local_note_count,
            minimum_authoritative_card_count, phase,
            collection_inventory_sha256, media_inventory_sha256, result_json,
            last_error_code, last_error_type, created_at,
            destination_prepared_at, collection_downloaded_at,
            media_pending_at, completed_at, updated_at
        )
        SELECT
            sync_job_id, 1, app_user_id, operation_id, discord_user_id,
            maintenance_owner, account_id, runtime_id, runtime_id,
            'legacy-same-pvc', profile_name, target_id, deck_name, model_name,
            request_sha256, registration_state_sha256, target_snapshot_sha256,
            request_sha256, expected_local_note_count,
            minimum_authoritative_card_count, 'completed', request_sha256,
            request_sha256, result_json, last_error_code, last_error_type,
            created_at, destructive_started_at, completed_at, completed_at,
            completed_at, updated_at
        FROM {legacy_table}
        WHERE phase = 'completed'
        """
    )
    connection.execute(f"DROP TABLE {legacy_table}")
    _create_indexes(connection)


def reserve_active_server_download_recovery_destinations(
    connection: sqlite3.Connection,
) -> None:
    """Reserve each active recovery destination for exactly one receipt.

    Existing duplicate reservations cannot be assigned an owner safely.  Stop
    the migration before creating either index so an operator must explicitly
    disposition the conflicting recoveries instead of choosing one implicitly.
    """

    duplicate_runtime_count = _duplicate_active_destination_count(
        connection,
        column="destination_runtime_id",
    )
    duplicate_pvc_count = _duplicate_active_destination_count(
        connection,
        column="destination_pvc_name",
    )
    if duplicate_runtime_count or duplicate_pvc_count:
        raise RuntimeError(
            "active server-download recovery destinations are duplicated "
            f"(runtime_groups={duplicate_runtime_count}, "
            f"pvc_groups={duplicate_pvc_count}); explicit disposition is required"
        )

    connection.execute(
        f"""
        CREATE UNIQUE INDEX
            uq_anki_server_download_recoveries_active_destination_runtime
        ON {SERVER_DOWNLOAD_RECOVERY_TABLE}(destination_runtime_id)
        WHERE phase <> 'completed'
        """
    )
    connection.execute(
        f"""
        CREATE UNIQUE INDEX
            uq_anki_server_download_recoveries_active_destination_pvc
        ON {SERVER_DOWNLOAD_RECOVERY_TABLE}(destination_pvc_name)
        WHERE phase <> 'completed'
        """
    )


def use_configured_server_download_recovery_destination(
    connection: sqlite3.Connection,
) -> None:
    """Replace the deployment-specific destination check while preserving receipts."""
    previous_table = f"{SERVER_DOWNLOAD_RECOVERY_TABLE}_previous"
    connection.execute(
        f"ALTER TABLE {SERVER_DOWNLOAD_RECOVERY_TABLE} RENAME TO {previous_table}"
    )
    _create_table(connection)
    # Both schemas have the same columns. Preserve identity, digests, and phases.
    connection.execute(
        f"INSERT INTO {SERVER_DOWNLOAD_RECOVERY_TABLE} SELECT * FROM {previous_table}"
    )
    connection.execute(f"DROP TABLE {previous_table}")
    _create_indexes(connection)
    reserve_active_server_download_recovery_destinations(connection)


def _create_table(connection: sqlite3.Connection) -> None:
    connection.execute(
        f"""
        CREATE TABLE {SERVER_DOWNLOAD_RECOVERY_TABLE} (
            sync_job_id TEXT PRIMARY KEY,
            schema_version INTEGER NOT NULL DEFAULT 2
                CHECK(schema_version IN (1, 2)),
            app_user_id INTEGER NOT NULL,
            operation_id TEXT NOT NULL UNIQUE,
            discord_user_id TEXT NOT NULL,
            maintenance_owner TEXT NOT NULL,
            account_id TEXT NOT NULL,
            source_runtime_id TEXT NOT NULL,
            destination_runtime_id TEXT NOT NULL,
            destination_pvc_name TEXT NOT NULL,
            profile_name TEXT NOT NULL,
            target_id TEXT NOT NULL,
            deck_name TEXT NOT NULL,
            model_name TEXT NOT NULL,
            source_inventory_sha256 TEXT NOT NULL
                CHECK(length(source_inventory_sha256) = 64
                    AND source_inventory_sha256 NOT GLOB '*[^0-9a-f]*'),
            registration_state_sha256 TEXT NOT NULL
                CHECK(length(registration_state_sha256) = 64
                    AND registration_state_sha256 NOT GLOB '*[^0-9a-f]*'),
            target_snapshot_sha256 TEXT NOT NULL
                CHECK(length(target_snapshot_sha256) = 64
                    AND target_snapshot_sha256 NOT GLOB '*[^0-9a-f]*'),
            authorization_sha256 TEXT NOT NULL
                CHECK(length(authorization_sha256) = 64
                    AND authorization_sha256 NOT GLOB '*[^0-9a-f]*'),
            expected_local_note_count INTEGER NOT NULL
                CHECK(expected_local_note_count BETWEEN 0 AND 2147483647),
            minimum_authoritative_card_count INTEGER NOT NULL
                CHECK(minimum_authoritative_card_count BETWEEN 1 AND 2147483647),
            phase TEXT NOT NULL DEFAULT 'authorized'
                CHECK(phase IN (
                    'authorized', 'destination_prepared',
                    'collection_downloaded', 'media_pending', 'completed'
                )),
            collection_inventory_sha256 TEXT NOT NULL DEFAULT ''
                CHECK(collection_inventory_sha256 = '' OR (
                    length(collection_inventory_sha256) = 64
                    AND collection_inventory_sha256 NOT GLOB '*[^0-9a-f]*'
                )),
            collection_note_count INTEGER NOT NULL DEFAULT 0
                CHECK(collection_note_count BETWEEN 0 AND 2147483647),
            collection_card_count INTEGER NOT NULL DEFAULT 0
                CHECK(collection_card_count BETWEEN 0 AND 2147483647),
            target_card_count INTEGER NOT NULL DEFAULT 0
                CHECK(target_card_count BETWEEN 0 AND 2147483647),
            media_inventory_sha256 TEXT NOT NULL DEFAULT ''
                CHECK(media_inventory_sha256 = '' OR (
                    length(media_inventory_sha256) = 64
                    AND media_inventory_sha256 NOT GLOB '*[^0-9a-f]*'
                )),
            referenced_media_count INTEGER NOT NULL DEFAULT 0
                CHECK(referenced_media_count BETWEEN 0 AND 2147483647),
            retrievable_media_count INTEGER NOT NULL DEFAULT 0
                CHECK(retrievable_media_count BETWEEN 0 AND 2147483647),
            result_json TEXT NOT NULL DEFAULT '' CHECK(length(result_json) <= 4096),
            last_error_code TEXT NOT NULL DEFAULT ''
                CHECK(length(last_error_code) <= 128),
            last_error_type TEXT NOT NULL DEFAULT ''
                CHECK(length(last_error_type) <= 256),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            destination_prepared_at TEXT NOT NULL DEFAULT '',
            collection_downloaded_at TEXT NOT NULL DEFAULT '',
            media_pending_at TEXT NOT NULL DEFAULT '',
            completed_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK(maintenance_owner = 'maintenance:profile_recovery:' || operation_id),
            CHECK(schema_version = 1 OR destination_runtime_id <> source_runtime_id),
            CHECK(schema_version = 2 OR phase = 'completed'),
            CHECK(
                schema_version = 1
                OR phase IN ('authorized', 'destination_prepared')
                OR (
                    collection_inventory_sha256 <> ''
                    AND target_card_count >= minimum_authoritative_card_count
                )
            ),
            CHECK(
                schema_version = 1
                OR phase <> 'completed'
                OR (
                    media_inventory_sha256 <> ''
                    AND referenced_media_count = retrievable_media_count
                )
            ),
            CHECK(TRIM(sync_job_id) <> '' AND sync_job_id = TRIM(sync_job_id)),
            CHECK(TRIM(operation_id) <> '' AND operation_id = TRIM(operation_id)),
            CHECK(TRIM(discord_user_id) <> '' AND discord_user_id = TRIM(discord_user_id)),
            CHECK(TRIM(account_id) <> '' AND account_id = TRIM(account_id)),
            CHECK(TRIM(source_runtime_id) <> '' AND source_runtime_id = TRIM(source_runtime_id)),
            CHECK(TRIM(destination_runtime_id) <> '' AND destination_runtime_id = TRIM(destination_runtime_id)),
            CHECK(TRIM(destination_pvc_name) <> '' AND destination_pvc_name = TRIM(destination_pvc_name)),
            CHECK(TRIM(profile_name) <> '' AND profile_name = TRIM(profile_name)),
            CHECK(TRIM(target_id) <> '' AND target_id = TRIM(target_id)),
            CHECK(TRIM(deck_name) <> '' AND deck_name = TRIM(deck_name)),
            CHECK(TRIM(model_name) <> '' AND model_name = TRIM(model_name)),
            FOREIGN KEY(sync_job_id)
                REFERENCES anki_user_sync_queue(id) ON DELETE CASCADE,
            FOREIGN KEY(app_user_id)
                REFERENCES app_users(id) ON DELETE CASCADE
        )
        """
    )


def _create_indexes(connection: sqlite3.Connection) -> None:
    connection.execute(
        f"""
        CREATE UNIQUE INDEX uq_anki_server_download_recoveries_active_user
        ON {SERVER_DOWNLOAD_RECOVERY_TABLE}(app_user_id)
        WHERE phase <> 'completed'
        """
    )
    connection.execute(
        f"""
        CREATE INDEX idx_anki_server_download_recoveries_authorization
        ON {SERVER_DOWNLOAD_RECOVERY_TABLE}(
            app_user_id, authorization_sha256, created_at
        )
        """
    )


def _duplicate_active_destination_count(
    connection: sqlite3.Connection,
    *,
    column: str,
) -> int:
    if column not in {"destination_runtime_id", "destination_pvc_name"}:
        raise ValueError("server-download recovery destination column is invalid")
    row = connection.execute(
        f"""
        SELECT COUNT(*)
        FROM (
            SELECT {column}
            FROM {SERVER_DOWNLOAD_RECOVERY_TABLE}
            WHERE phase <> 'completed'
            GROUP BY {column}
            HAVING COUNT(*) > 1
        )
        """
    ).fetchone()
    return 0 if row is None else int(row[0])
