"""Work-kind and scheduling fields for the durable Anki sync queue."""

from __future__ import annotations

import sqlite3

from anki_builder_app.persistence.sqlite import sqlite_table_columns


SYNC_QUEUE_TABLE = "anki_user_sync_queue"


def add_sync_queue_work_kinds(connection: sqlite3.Connection) -> None:
    """Separate account, committed-mutation, and media-continuation work."""

    columns = sqlite_table_columns(connection, SYNC_QUEUE_TABLE)
    if "work_kind" not in columns:
        connection.execute(
            f"ALTER TABLE {SYNC_QUEUE_TABLE} "
            "ADD COLUMN work_kind TEXT NOT NULL DEFAULT 'account'"
        )
    if "not_before_at" not in columns:
        connection.execute(
            f"ALTER TABLE {SYNC_QUEUE_TABLE} "
            "ADD COLUMN not_before_at TEXT NOT NULL DEFAULT ''"
        )
    _reconcile_duplicate_legacy_jobs(connection)
    connection.execute(
        f"""
        CREATE INDEX IF NOT EXISTS idx_anki_user_sync_queue_scheduled
        ON {SYNC_QUEUE_TABLE}(status, not_before_at, created_at)
        """
    )
    connection.execute(
        f"""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_anki_user_sync_queue_pending_kind
        ON {SYNC_QUEUE_TABLE}(app_user_id, work_kind)
        WHERE status = 'pending'
        """
    )
    connection.execute(
        f"""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_anki_user_sync_queue_running_kind
        ON {SYNC_QUEUE_TABLE}(app_user_id, work_kind)
        WHERE status = 'running'
        """
    )


def _reconcile_duplicate_legacy_jobs(connection: sqlite3.Connection) -> None:
    """Make pre-v19 drift safe before enforcing per-kind active uniqueness."""

    now = str(
        connection.execute(
            "SELECT strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now')"
        ).fetchone()[0]
    )
    groups = connection.execute(
        f"""
        SELECT app_user_id, status
        FROM {SYNC_QUEUE_TABLE}
        WHERE status IN ('pending', 'running')
        GROUP BY app_user_id, status
        HAVING COUNT(*) > 1
        ORDER BY app_user_id, status
        """
    ).fetchall()
    for group in groups:
        app_user_id = int(group[0])
        status = str(group[1])
        order = (
            "lease_expires_at DESC, updated_at DESC, created_at, id"
            if status == "running"
            else "created_at, id"
        )
        rows = connection.execute(
            f"""
            SELECT id
            FROM {SYNC_QUEUE_TABLE}
            WHERE app_user_id = ? AND status = ?
            ORDER BY {order}
            """,
            (app_user_id, status),
        ).fetchall()
        survivor_job_id = str(rows[0][0])
        duplicate_ids = tuple(str(row[0]) for row in rows[1:])
        placeholders = ", ".join("?" for _job_id in duplicate_ids)
        cursor = connection.execute(
            f"""
            UPDATE {SYNC_QUEUE_TABLE}
            SET status = 'superseded',
                error_text = ?,
                updated_at = ?,
                finished_at = ?,
                lease_token = '',
                lease_expires_at = '',
                not_before_at = ''
            WHERE id IN ({placeholders}) AND status = ?
            """,
            (
                f"coalesced into sync job {survivor_job_id} by migration 19",
                now,
                now,
                *duplicate_ids,
                status,
            ),
        )
        if cursor.rowcount != len(duplicate_ids):
            raise RuntimeError(
                "legacy sync queue changed during migration reconciliation"
            )
