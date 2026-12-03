"""Transaction-scoped persistence for atomic registration publication."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime


class SqliteRegistrationPublicationRepository:
    """Complete registration inside the canonical unit-of-work transaction."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def complete_publication(
        self,
        *,
        session_id: str,
        app_user_id: int,
        sync_job_id: str,
    ) -> None:
        now = datetime.now(UTC).isoformat(timespec="seconds")
        inserted = self._connection.execute(
            """
            INSERT INTO web_registration_publications (
                session_id, app_user_id, sync_job_id, published_at
            ) VALUES (?, ?, ?, ?)
            ON CONFLICT(session_id) DO NOTHING
            """,
            (session_id, int(app_user_id), sync_job_id, now),
        )
        if inserted.rowcount != 1:
            existing = self._connection.execute(
                """
                SELECT app_user_id, sync_job_id
                FROM web_registration_publications
                WHERE session_id = ?
                """,
                (session_id,),
            ).fetchone()
            if (
                existing is None
                or int(existing["app_user_id"]) != int(app_user_id)
                or str(existing["sync_job_id"]) != sync_job_id
            ):
                raise PermissionError(
                    "registration publication replay changed identity"
                )
            return
        self._finish_session(
            session_id=session_id,
            app_user_id=app_user_id,
            now=now,
        )

    def _finish_session(
        self,
        *,
        session_id: str,
        app_user_id: int,
        now: str,
    ) -> None:
        session = self._connection.execute(
            """
            UPDATE web_registration_sessions
            SET status = 'finished', ended_at = ?, last_seen_at = ?
            WHERE id = ? AND app_user_id = ? AND status = 'finishing'
            """,
            (now, now, session_id, int(app_user_id)),
        )
        if session.rowcount != 1:
            raise ValueError("registration session is not being finished")
        instance = self._connection.execute(
            """
            UPDATE web_registration_instances
            SET lifecycle_status = 'cleanup_required',
                cleanup_claim_token = '', cleanup_claimed_at = '',
                cleanup_error = '', updated_at = ?
            WHERE reserved_session_id = ? AND lifecycle_status = 'reserved'
            """,
            (now, session_id),
        )
        if instance.rowcount != 1:
            raise ValueError(
                "registration instance is not reserved by this session"
            )
        admission = self._connection.execute(
            """
            UPDATE web_registration_admissions
            SET status = 'completed', ended_at = ?, last_seen_at = ?
            WHERE session_id = ? AND app_user_id = ? AND status = 'signing_in'
            """,
            (now, now, session_id, int(app_user_id)),
        )
        if admission.rowcount != 1:
            raise ValueError("registration admission is not signing in")
