"""SQLite persistence for browser VNC registration sessions."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

from anki_builder_app.registration.config import RegistrationInstanceConfig
from anki_builder_app.users.database import RuntimeDatabase

from .models import (
    RegistrationCleanupClaim,
    RegistrationInstance,
    RegistrationResetTicket,
    RegistrationSession,
    RegistrationStartResult,
)

_CLEANUP_LEASE_SECONDS = 15 * 60
_FINISH_LEASE_SECONDS = 15 * 60


class SqliteRegistrationRepository:
    """SQLite-backed VNC registration session store."""

    def __init__(
        self,
        database: RuntimeDatabase,
        *,
        session_ttl_seconds: int,
        waiting_capacity: int = 20,
        waiting_presence_seconds: int = 2 * 60,
        turn_offer_seconds: int = 60,
        max_new_entries_per_hour: int = 5,
    ) -> None:
        self._database = database
        self._session_ttl_seconds = max(1, int(session_ttl_seconds))
        self._waiting_capacity = max(1, int(waiting_capacity))
        self._waiting_presence_seconds = max(5, int(waiting_presence_seconds))
        self._turn_offer_seconds = max(5, int(turn_offer_seconds))
        self._max_new_entries_per_hour = max(1, int(max_new_entries_per_hour))

    def seed_instances(
        self,
        instances: tuple[RegistrationInstanceConfig, ...],
    ) -> None:
        """Reconcile the complete configured inventory, retaining retired history."""

        configured = {instance.id for instance in instances}
        if (len(configured) != len(instances)
                or not all(_valid_instance(instance) for instance in instances)):
            raise ValueError("invalid registration inventory")
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            omitted = [str(row[0]) for row in connection.execute(
                "SELECT id FROM web_registration_instances",
            ) if row[0] not in configured]
            for instance_id in omitted:
                busy = connection.execute(
                    """
                    SELECT 1 FROM web_registration_instances i WHERE i.id = ? AND (
                        i.lifecycle_status NOT IN ('available', 'cleanup_required', 'retired')
                        OR i.reserved_session_id != '' OR i.cleanup_claim_token != ''
                        OR EXISTS (SELECT 1 FROM web_registration_sessions s
                                   WHERE s.instance_id = i.id AND s.status IN ('active', 'finishing'))
                        OR EXISTS (SELECT 1 FROM web_registration_admissions a
                                   WHERE a.instance_id = i.id AND a.status IN ('turn_ready', 'signing_in'))
                        OR EXISTS (SELECT 1 FROM web_registration_connections c
                                   JOIN web_registration_sessions s ON s.id = c.session_id
                                   WHERE s.instance_id = i.id)
                        OR EXISTS (SELECT 1 FROM web_registration_resets r WHERE r.instance_id = i.id)
                    )
                    """,
                    (instance_id,),
                ).fetchone()
                if busy is not None:
                    raise ValueError("cannot retire registration instance with outstanding ownership")
                connection.execute(
                    """
                    UPDATE web_registration_instances
                    SET lifecycle_status = 'retired', updated_at = ?
                    WHERE id = ? AND lifecycle_status != 'retired'
                    """,
                    (_utc_now(), instance_id),
                )
            self._seed_instances(connection, instances)
            connection.commit()

    def list_instances(self) -> tuple[RegistrationInstance, ...]:
        """Return configured registration instances."""

        with closing(self._database.connect()) as connection:
            rows = connection.execute(
                """
                SELECT id, anki_connect_url, vnc_host, vnc_port,
                       lifecycle_status, reserved_session_id, cleanup_error,
                       updated_at
                FROM web_registration_instances
                WHERE lifecycle_status != 'retired'
                ORDER BY id
                """
            ).fetchall()
        return tuple(_instance_from_row(row) for row in rows)

    def active_sessions(self) -> tuple[RegistrationSession, ...]:
        """Return all active registration sessions."""

        self.mark_expired_sessions_for_cleanup()
        with closing(self._database.connect()) as connection:
            rows = connection.execute(
                """
                SELECT id, web_session_id, app_user_id, instance_id, status,
                       started_at, last_seen_at, ended_at
                FROM web_registration_sessions
                WHERE status = 'active'
                ORDER BY started_at ASC
                """
            ).fetchall()
        return tuple(_session_from_row(row) for row in rows)

    def active_session_for_web_session(
        self,
        *,
        web_session_id: str,
        app_user_id: int,
    ) -> tuple[RegistrationSession, RegistrationInstance] | None:
        """Return this browser session's active registration session."""

        self.mark_expired_sessions_for_cleanup()
        with closing(self._database.connect()) as connection:
            row = connection.execute(
                """
                SELECT s.id,
                       s.web_session_id,
                       s.app_user_id,
                       s.instance_id,
                       s.status,
                       s.started_at,
                       s.last_seen_at,
                       s.ended_at,
                       i.id AS instance_row_id,
                       i.anki_connect_url,
                       i.vnc_host,
                       i.vnc_port,
                       i.lifecycle_status AS instance_lifecycle_status,
                       i.reserved_session_id AS instance_reserved_session_id,
                       i.cleanup_error AS instance_cleanup_error,
                       i.updated_at AS instance_updated_at
                FROM web_registration_sessions s
                JOIN web_registration_instances i ON i.id = s.instance_id
                WHERE s.web_session_id = ?
                  AND s.app_user_id = ?
                  AND s.status = 'active'
                ORDER BY s.started_at DESC
                LIMIT 1
                """,
                (web_session_id, int(app_user_id)),
            ).fetchone()
        if row is None:
            return None
        return _session_from_row(row), _instance_from_joined_row(row)

    def request_session(
        self, *, app_user_id: int, web_session_id: str
    ) -> RegistrationStartResult:
        """Join the durable FIFO once, preserving position across browsers."""

        self.mark_expired_sessions_for_cleanup()
        now = _utc_now()
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._advance_admissions(connection, now=now)
            existing = self._outstanding_admission_row(connection, app_user_id)
            if existing is not None:
                token = ""
                if str(existing["status"]) == "signing_in":
                    session = self._active_session_row(connection, app_user_id)
                    if session is None or session["status"] == "finishing":
                        connection.commit()
                        return self._admission_result(
                            connection, existing,
                            unavailable_reason="Your registration is being saved; wait for it to finish.",
                        )
                    token = secrets.token_urlsafe(32)
                    connection.execute(
                        """
                        UPDATE web_registration_sessions
                        SET token_hash = ?, last_seen_at = ?, web_session_id = ?
                        WHERE id = ? AND status = 'active'
                        """,
                        (_hash_token(token), now, web_session_id, str(session["id"])),
                    )
                connection.execute(
                    """
                    UPDATE web_registration_admissions
                    SET web_session_id = ?,
                        last_seen_at = CASE WHEN status = 'waiting' THEN ? ELSE last_seen_at END
                    WHERE id = ?
                    """,
                    (web_session_id, now, str(existing["admission_id"])),
                )
                existing = self._admission_row(connection, str(existing["admission_id"]))
                result = self._admission_result(connection, existing, token=token)
                connection.commit()
                return result
            hour_cutoff = (datetime.now(UTC) - timedelta(hours=1)).isoformat(
                timespec="seconds"
            )
            recent = connection.execute(
                """
                SELECT COUNT(*) FROM web_registration_admissions
                WHERE app_user_id = ? AND created_at >= ?
                """,
                (int(app_user_id), hour_cutoff),
            ).fetchone()[0]
            if int(recent) >= self._max_new_entries_per_hour:
                connection.commit()
                return RegistrationStartResult(
                    False, None, None, state="failed",
                    unavailable_reason=(
                        "Too many new registration requests were made this hour; "
                        "refreshing an existing request does not use this limit."
                    ),
                )
            waiting = int(connection.execute(
                "SELECT COUNT(*) FROM web_registration_admissions WHERE status = 'waiting'"
            ).fetchone()[0])
            if waiting >= self._waiting_capacity:
                connection.commit()
                return RegistrationStartResult(
                    False, None, None, state="failed",
                    unavailable_reason=(
                        f"The registration queue is full ({self._waiting_capacity} waiting); "
                        "try again after someone finishes."
                    ),
                )
            request_id = secrets.token_urlsafe(24)
            connection.execute(
                """
                INSERT INTO web_registration_admissions (
                    id, app_user_id, web_session_id, status, created_at, last_seen_at
                )
                VALUES (?, ?, ?, 'waiting', ?, ?)
                """,
                (request_id, int(app_user_id), web_session_id, now, now),
            )
            self._advance_admissions(connection, now=now)
            result = self._admission_result(
                connection, self._admission_row(connection, request_id)
            )
            connection.commit()
        return result

    def registration_status(
        self, *, app_user_id: int, web_session_id: str,
    ) -> RegistrationStartResult:
        """Refresh waiting presence and return the user's current queue state."""

        self.mark_expired_sessions_for_cleanup()
        now = _utc_now()
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._advance_admissions(connection, now=now)
            row = self._outstanding_admission_row(connection, app_user_id)
            if row is None:
                connection.commit()
                return RegistrationStartResult(False, None, None)
            connection.execute(
                """
                UPDATE web_registration_admissions
                SET web_session_id = ?,
                    last_seen_at = CASE WHEN status = 'waiting' THEN ? ELSE last_seen_at END
                WHERE id = ?
                """,
                (web_session_id, now, str(row["admission_id"])),
            )
            row = self._admission_row(connection, str(row["admission_id"]))
            result = self._admission_result(connection, row)
            connection.commit()
        return result

    def accept_session(
        self, *, app_user_id: int, web_session_id: str,
    ) -> RegistrationStartResult:
        """Accept one live offer; only now does the five-minute session start."""

        self.mark_expired_sessions_for_cleanup()
        now = _utc_now()
        token = secrets.token_urlsafe(32)
        session_id = secrets.token_urlsafe(24)
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._advance_admissions(connection, now=now)
            admission = self._outstanding_admission_row(connection, app_user_id)
            if admission is None or str(admission["status"]) != "turn_ready":
                connection.commit()
                return RegistrationStartResult(
                    False, None, None,
                    state=str(admission["status"]) if admission is not None else "",
                    unavailable_reason="No registration turn is ready to accept.",
                )
            if str(admission["web_session_id"]) != web_session_id:
                connection.commit()
                return RegistrationStartResult(
                    False, None, None, state="turn_ready",
                    unavailable_reason="Refresh this browser before accepting the turn.",
                )
            instance_id = str(admission["instance_id"])
            connection.execute(
                """
                INSERT INTO web_registration_sessions (
                    id, web_session_id, app_user_id, instance_id, token_hash,
                    status, started_at, last_seen_at
                ) VALUES (?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (session_id, web_session_id, int(app_user_id), instance_id,
                 _hash_token(token), now, now),
            )
            reserved = connection.execute(
                """
                UPDATE web_registration_instances
                SET lifecycle_status = 'reserved', reserved_session_id = ?, updated_at = ?
                WHERE id = ? AND lifecycle_status = 'offered'
                  AND reserved_session_id = ?
                """,
                (session_id, now, instance_id, str(admission["admission_id"])),
            )
            accepted = connection.execute(
                """
                UPDATE web_registration_admissions
                SET status = 'signing_in', session_id = ?, accepted_at = ?, last_seen_at = ?
                WHERE id = ? AND status = 'turn_ready' AND web_session_id = ?
                """,
                (session_id, now, now, str(admission["admission_id"]), web_session_id),
            )
            if reserved.rowcount != 1 or accepted.rowcount != 1:
                connection.rollback()
                raise RuntimeError("registration turn acceptance was lost")
            row = self._admission_row(connection, str(admission["admission_id"]))
            result = self._admission_result(connection, row, token=token)
            connection.commit()
        return result

    def cancel_waiting_request(
        self, *, app_user_id: int, web_session_id: str,
    ) -> bool:
        """Cancel waiting/offered admission without treating an unused desktop as dirty."""

        now = _utc_now()
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._outstanding_admission_row(connection, app_user_id)
            if (row is None or str(row["status"]) not in {"waiting", "turn_ready"}
                    or str(row["web_session_id"]) != web_session_id):
                connection.commit()
                return False
            if str(row["status"]) == "turn_ready":
                connection.execute(
                    """
                    UPDATE web_registration_instances
                    SET lifecycle_status = 'available', reserved_session_id = '', updated_at = ?
                    WHERE id = ? AND lifecycle_status = 'offered'
                      AND reserved_session_id = ?
                    """,
                    (now, str(row["instance_id"]), str(row["admission_id"])),
                )
            connection.execute(
                """
                UPDATE web_registration_admissions
                SET status = 'canceled', ended_at = ?, last_seen_at = ?
                WHERE id = ? AND status IN ('waiting', 'turn_ready')
                """,
                (now, now, str(row["admission_id"])),
            )
            self._advance_admissions(connection, now=now)
            connection.commit()
        return True

    def validate_session_token(
        self,
        *,
        session_id: str,
        token: str,
        web_session_id: str,
        app_user_id: int,
    ) -> tuple[RegistrationSession, RegistrationInstance] | None:
        """Return the active session and instance when the VNC cookie is valid."""

        self.mark_expired_sessions_for_cleanup()
        with closing(self._database.connect()) as connection:
            row = connection.execute(
                """
                SELECT s.id,
                       s.web_session_id,
                       s.app_user_id,
                       s.instance_id,
                       s.status,
                       s.started_at,
                       s.last_seen_at,
                       s.ended_at,
                       s.token_hash,
                       i.id AS instance_row_id,
                       i.anki_connect_url,
                       i.vnc_host,
                       i.vnc_port,
                       i.lifecycle_status AS instance_lifecycle_status,
                       i.reserved_session_id AS instance_reserved_session_id,
                       i.cleanup_error AS instance_cleanup_error,
                       i.updated_at AS instance_updated_at
                FROM web_registration_sessions s
                JOIN web_registration_instances i ON i.id = s.instance_id
                WHERE s.id = ?
                  AND s.web_session_id = ?
                  AND s.app_user_id = ?
                  AND s.status = 'active'
                  AND i.lifecycle_status = 'reserved'
                  AND i.reserved_session_id = s.id
                LIMIT 1
                """,
                (session_id, web_session_id, int(app_user_id)),
            ).fetchone()
            if row is None:
                return None
            if not secrets.compare_digest(str(row["token_hash"]), _hash_token(token)):
                return None
            connection.execute(
                "UPDATE web_registration_sessions SET last_seen_at = ? WHERE id = ?",
                (_utc_now(), session_id),
            )
            connection.commit()
        return _session_from_row(row), _instance_from_joined_row(row)

    def claim_vnc_connection(
        self, *, session_id: str, token: str, web_session_id: str, app_user_id: int,
    ) -> str | None:
        """Atomically admit one relay per user, including across server processes."""

        connection_id = secrets.token_urlsafe(24)
        cutoff = (datetime.now(UTC) - timedelta(
            seconds=self._session_ttl_seconds,
        )).isoformat(timespec="seconds")
        with closing(self._database.connect()) as connection:
            claimed = connection.execute(
                """
                INSERT INTO web_registration_connections
                    (session_id, connection_id, app_user_id, token_hash)
                SELECT s.id, ?, s.app_user_id, s.token_hash
                FROM web_registration_sessions s
                JOIN web_registration_instances i ON i.id = s.instance_id
                WHERE s.id = ? AND s.web_session_id = ? AND s.app_user_id = ?
                  AND s.token_hash = ? AND s.status = 'active' AND s.started_at > ?
                  AND i.lifecycle_status = 'reserved' AND i.reserved_session_id = s.id
                ON CONFLICT DO NOTHING
                """,
                (connection_id, session_id, web_session_id, int(app_user_id),
                 _hash_token(token), cutoff),
            )
            connection.commit()
        return connection_id if claimed.rowcount == 1 else None

    def vnc_connection_is_active(self, connection_id: str) -> bool:
        """Check the reservation and original capability without renewing its TTL."""

        cutoff = (datetime.now(UTC) - timedelta(
            seconds=self._session_ttl_seconds,
        )).isoformat(timespec="seconds")
        with closing(self._database.connect()) as connection:
            row = connection.execute(
                """
                SELECT 1 FROM web_registration_connections c
                JOIN web_registration_sessions s ON s.id = c.session_id
                JOIN web_registration_instances i ON i.id = s.instance_id
                WHERE c.connection_id = ? AND c.token_hash = s.token_hash
                  AND s.status = 'active' AND s.started_at > ?
                  AND i.lifecycle_status = 'reserved' AND i.reserved_session_id = s.id
                """,
                (connection_id, cutoff),
            ).fetchone()
        return row is not None

    def release_vnc_connection(self, connection_id: str) -> None:
        """Release only the caller's relay after closing its upstream socket."""

        with closing(self._database.connect()) as connection:
            connection.execute(
                "DELETE FROM web_registration_connections WHERE connection_id = ?",
                (connection_id,),
            )
            connection.commit()

    def begin_finish_session(
        self,
        *,
        session_id: str,
        web_session_id: str,
        app_user_id: int,
    ) -> bool:
        """Claim an active session so timeout cleanup cannot race its save."""

        now = _utc_now()
        with closing(self._database.connect()) as connection:
            cursor = connection.execute(
                """
                UPDATE web_registration_sessions
                SET status = 'finishing', last_seen_at = ?
                WHERE id = ?
                  AND web_session_id = ?
                  AND app_user_id = ?
                  AND status = 'active'
                """,
                (now, session_id, web_session_id, int(app_user_id)),
            )
            connection.commit()
        return cursor.rowcount == 1

    def publication_completed(
        self,
        *,
        session_id: str,
        token: str,
        web_session_id: str,
        app_user_id: int,
    ) -> bool:
        """Recognize only an exact already-published browser capability replay."""

        with closing(self._database.connect()) as connection:
            row = connection.execute(
                """
                SELECT s.token_hash
                FROM web_registration_publications p
                JOIN web_registration_sessions s ON s.id = p.session_id
                WHERE p.session_id = ? AND p.app_user_id = ?
                  AND s.app_user_id = p.app_user_id
                  AND s.web_session_id = ? AND s.status = 'finished'
                """,
                (session_id, int(app_user_id), web_session_id),
            ).fetchone()
        return row is not None and secrets.compare_digest(
            str(row["token_hash"]), _hash_token(token),
        )

    def finish_session(self, session_id: str, app_user_id: int) -> None:
        """Finish a session and quarantine its desktop for trusted replacement."""

        now = _utc_now()
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            _finish_session(connection, session_id, app_user_id, now=now)
            connection.commit()

    def recover_failed_finish(self, session: RegistrationSession) -> bool:
        """Resume an unexpired save or quarantine it when its deadline passed."""

        now = datetime.now(UTC)
        terminal_status = (
            "active"
            if self.session_seconds_remaining(session, now=now) > 0
            else "expired"
        )
        now_text = now.isoformat(timespec="seconds")
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE web_registration_sessions
                SET status = ?,
                    ended_at = CASE WHEN ? = 'expired' THEN ? ELSE '' END,
                    last_seen_at = ?
                WHERE id = ?
                  AND app_user_id = ?
                  AND status = 'finishing'
                """,
                (
                    terminal_status,
                    terminal_status,
                    now_text,
                    now_text,
                    session.id,
                    int(session.app_user_id),
                ),
            )
            if cursor.rowcount != 1:
                connection.commit()
                return False
            if terminal_status == "expired":
                quarantined = connection.execute(
                    """
                    UPDATE web_registration_instances
                    SET lifecycle_status = 'cleanup_required',
                        cleanup_claim_token = '',
                        cleanup_claimed_at = '',
                        cleanup_error = '',
                        updated_at = ?
                    WHERE reserved_session_id = ?
                      AND lifecycle_status = 'reserved'
                    """,
                    (now_text, session.id),
                )
                if quarantined.rowcount != 1:
                    connection.rollback()
                    raise RuntimeError("failed finish cleanup quarantine was lost")
                connection.execute(
                    """
                    UPDATE web_registration_admissions
                    SET status = 'expired', ended_at = ?, last_seen_at = ?
                    WHERE session_id = ? AND app_user_id = ? AND status = 'signing_in'
                    """,
                    (now_text, now_text, session.id, int(session.app_user_id)),
                )
            connection.commit()
        return terminal_status == "expired"

    def require_cleanup(
        self,
        *,
        session_id: str,
        web_session_id: str,
        app_user_id: int,
        terminal_status: str,
    ) -> bool:
        """End an owned session while keeping its instance quarantined."""

        if terminal_status not in {"canceled", "expired"}:
            raise ValueError("registration cleanup status must be canceled or expired")

        now = _utc_now()
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE web_registration_sessions
                SET status = ?, ended_at = ?, last_seen_at = ?
                WHERE id = ?
                  AND web_session_id = ?
                  AND app_user_id = ?
                  AND status = 'active'
                """,
                (
                    terminal_status,
                    now,
                    now,
                    session_id,
                    web_session_id,
                    int(app_user_id),
                ),
            )
            if cursor.rowcount < 1:
                connection.commit()
                return False
            quarantined = connection.execute(
                """
                UPDATE web_registration_instances
                SET lifecycle_status = 'cleanup_required',
                    cleanup_claim_token = '',
                    cleanup_claimed_at = '',
                    cleanup_error = '',
                    updated_at = ?
                WHERE reserved_session_id = ?
                  AND lifecycle_status = 'reserved'
                """,
                (now, session_id),
            )
            if quarantined.rowcount != 1:
                connection.rollback()
                raise RuntimeError("registration cleanup quarantine was lost")
            connection.execute(
                """
                UPDATE web_registration_admissions
                SET status = ?, ended_at = ?, last_seen_at = ?
                WHERE session_id = ? AND app_user_id = ? AND status = 'signing_in'
                """,
                (terminal_status, now, now, session_id, int(app_user_id)),
            )
            connection.commit()
        return cursor.rowcount > 0

    def session_seconds_remaining(
        self,
        session: RegistrationSession,
        *,
        now: datetime | None = None,
    ) -> float:
        """Return the authoritative remaining lifetime for one session."""

        started_at = datetime.fromisoformat(session.started_at)
        if started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=UTC)
        current = now or datetime.now(UTC)
        if current.tzinfo is None:
            current = current.replace(tzinfo=UTC)
        expires_at = started_at + timedelta(seconds=max(1, self._session_ttl_seconds))
        return max(0.0, (expires_at - current).total_seconds())

    def mark_expired_sessions_for_cleanup(self) -> None:
        """Expire stale sessions while keeping their instances quarantined."""

        current = datetime.now(UTC)
        active_cutoff = current - timedelta(seconds=max(1, self._session_ttl_seconds))
        finish_cutoff = current - timedelta(seconds=_FINISH_LEASE_SECONDS)
        now = _utc_now()
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            stale_rows = connection.execute(
                """
                SELECT id
                FROM web_registration_sessions
                WHERE (status = 'active' AND started_at < ?)
                   OR (status = 'finishing' AND last_seen_at < ?)
                """,
                (
                    active_cutoff.isoformat(timespec="seconds"),
                    finish_cutoff.isoformat(timespec="seconds"),
                ),
            ).fetchall()
            stale_ids = tuple(str(row["id"]) for row in stale_rows)
            if stale_ids:
                placeholders = ", ".join("?" for _ in stale_ids)
                connection.execute(
                    f"""
                    UPDATE web_registration_sessions
                    SET status = 'expired', ended_at = ?, last_seen_at = ?
                    WHERE id IN ({placeholders})
                      AND status IN ('active', 'finishing')
                    """,
                    (now, now, *stale_ids),
                )
                connection.execute(
                    f"""
                    UPDATE web_registration_instances
                    SET lifecycle_status = 'cleanup_required',
                        cleanup_claim_token = '',
                        cleanup_claimed_at = '',
                        cleanup_error = '',
                        updated_at = ?
                    WHERE reserved_session_id IN ({placeholders})
                      AND lifecycle_status = 'reserved'
                    """,
                    (now, *stale_ids),
                )
                connection.execute(
                    f"""
                    UPDATE web_registration_admissions
                    SET status = 'expired', ended_at = ?, last_seen_at = ?
                    WHERE session_id IN ({placeholders}) AND status = 'signing_in'
                    """,
                    (now, now, *stale_ids),
                )
            connection.execute(
                """
                UPDATE web_registration_instances
                SET lifecycle_status = 'cleanup_required',
                    cleanup_claim_token = '',
                    cleanup_claimed_at = '',
                    cleanup_error = 'reserved session record is missing',
                    updated_at = ?
                WHERE lifecycle_status = 'reserved'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM web_registration_sessions s
                      WHERE s.id = web_registration_instances.reserved_session_id
                        AND s.status IN ('active', 'finishing')
                  )
                """,
                (now,),
            )
            self._advance_admissions(connection, now=now)
            connection.commit()

    def cleanup_required_instance_ids(self) -> tuple[str, ...]:
        """Return quarantined instances that are eligible for reset."""

        self.mark_expired_sessions_for_cleanup()
        with closing(self._database.connect()) as connection:
            rows = connection.execute(
                """
                SELECT id
                FROM web_registration_instances
                WHERE lifecycle_status IN ('cleanup_required', 'cleaning')
                ORDER BY id
                """
            ).fetchall()
        return tuple(str(row["id"]) for row in rows)

    def claim_instance_cleanup(
        self,
        instance_id: str,
        *,
        lease_seconds: int = _CLEANUP_LEASE_SECONDS,
    ) -> RegistrationCleanupClaim | None:
        """Acquire an exclusive, expiring lease to reset one instance."""

        now = datetime.now(UTC)
        now_text = now.isoformat(timespec="seconds")
        cutoff = (now - timedelta(seconds=max(1, lease_seconds))).isoformat(
            timespec="seconds"
        )
        token = secrets.token_urlsafe(32)
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                UPDATE web_registration_instances
                SET lifecycle_status = 'cleanup_required',
                    cleanup_claim_token = '',
                    cleanup_claimed_at = '',
                    cleanup_error = CASE
                        WHEN cleanup_error = ''
                        THEN 'cleanup lease expired'
                        ELSE cleanup_error
                    END,
                    updated_at = ?
                WHERE id = ?
                  AND lifecycle_status = 'cleaning'
                  AND cleanup_claimed_at < ?
                """,
                (now_text, instance_id, cutoff),
            )
            claimed = connection.execute(
                """
                UPDATE web_registration_instances
                SET lifecycle_status = 'cleaning',
                    cleanup_claim_token = ?,
                    cleanup_claimed_at = ?,
                    updated_at = ?
                WHERE id = ?
                  AND lifecycle_status = 'cleanup_required'
                """,
                (token, now_text, now_text, instance_id),
            )
            if claimed.rowcount != 1:
                connection.commit()
                return None
            row = connection.execute(
                """
                SELECT i.id, i.anki_connect_url, i.vnc_host, i.vnc_port,
                       i.lifecycle_status, i.reserved_session_id,
                       i.cleanup_error, i.updated_at,
                       s.app_user_id
                FROM web_registration_instances i
                LEFT JOIN web_registration_sessions s
                  ON s.id = i.reserved_session_id
                WHERE i.id = ?
                """,
                (instance_id,),
            ).fetchone()
            connection.commit()
        if row is None:
            raise RuntimeError("claimed registration instance disappeared")
        return RegistrationCleanupClaim(
            instance=_instance_from_row(row),
            claim_token=token,
            app_user_id=(
                int(row["app_user_id"]) if row["app_user_id"] is not None else None
            ),
        )

    def reset_completed(self, claim: RegistrationCleanupClaim) -> bool:
        """A repeated completed request is read-only, even after reassignment."""

        if not claim.claim_token:
            return False
        with closing(self._database.connect()) as connection:
            return connection.execute(
                """
                SELECT 1 FROM web_registration_instances
                WHERE id = ? AND completed_reset_token = ?
                """,
                (claim.instance.id, claim.claim_token),
            ).fetchone() is not None

    def reset_ticket(self, claim: RegistrationCleanupClaim) -> RegistrationResetTicket | None:
        """Verify lease ownership before exposing the persisted deletion target."""

        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN")
            self._require_cleanup_claim(connection, claim)
            return self._reset_ticket(connection, claim.instance.id)

    def save_reset_ticket(
        self, claim: RegistrationCleanupClaim, ticket: RegistrationResetTicket,
    ) -> None:
        """Pin the old pod before DELETE; retries may not select a replacement."""

        if (ticket.instance_id != claim.instance.id or not ticket.deployment_uid
                or not ticket.pod_name or not ticket.pod_uid):
            raise ValueError("invalid registration reset target")
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_cleanup_claim(connection, claim)
            connection.execute(
                """
                INSERT INTO web_registration_resets
                    (instance_id, deployment_uid, pod_name, pod_uid)
                VALUES (?, ?, ?, ?) ON CONFLICT(instance_id) DO NOTHING
                """,
                (ticket.instance_id, ticket.deployment_uid, ticket.pod_name, ticket.pod_uid),
            )
            if self._reset_ticket(connection, claim.instance.id) != ticket:
                raise ValueError("registration reset target changed")
            connection.commit()

    def complete_instance_replacement(
        self, claim: RegistrationCleanupClaim, ticket: RegistrationResetTicket,
        replacement_uid: str,
    ) -> bool:
        """Release old relay fences only after the trusted replacement proof."""

        if not replacement_uid or replacement_uid == ticket.pod_uid:
            raise ValueError("registration replacement must have a different UID")
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_cleanup_claim(connection, claim)
            if self._reset_ticket(connection, claim.instance.id) != ticket:
                raise ValueError("registration reset target changed")
            connection.execute(
                """
                DELETE FROM web_registration_connections
                WHERE session_id IN (
                    SELECT id FROM web_registration_sessions WHERE instance_id = ?
                )
                """,
                (claim.instance.id,),
            )
            connection.execute(
                """
                UPDATE web_registration_instances
                SET lifecycle_status = 'available', reserved_session_id = '',
                    cleanup_claim_token = '', cleanup_claimed_at = '', cleanup_error = '',
                    completed_reset_token = ?, updated_at = ?
                WHERE id = ?
                """,
                (claim.claim_token, _utc_now(), claim.instance.id),
            )
            connection.execute(
                "DELETE FROM web_registration_resets WHERE instance_id = ?",
                (claim.instance.id,),
            )
            self._advance_admissions(connection, now=_utc_now())
            connection.commit()
        return True

    @staticmethod
    def _require_cleanup_claim(
        connection: sqlite3.Connection, claim: RegistrationCleanupClaim,
    ) -> None:
        row = connection.execute(
            """
            SELECT 1 FROM web_registration_instances
            WHERE id = ? AND lifecycle_status = 'cleaning' AND cleanup_claim_token = ?
            """,
            (claim.instance.id, claim.claim_token),
        ).fetchone()
        if not claim.claim_token or row is None:
            raise ValueError("registration cleanup lease was lost")

    @staticmethod
    def _reset_ticket(
        connection: sqlite3.Connection, instance_id: str,
    ) -> RegistrationResetTicket | None:
        row = connection.execute(
            """
            SELECT instance_id, deployment_uid, pod_name, pod_uid
            FROM web_registration_resets WHERE instance_id = ?
            """,
            (instance_id,),
        ).fetchone()
        return RegistrationResetTicket(**dict(row)) if row is not None else None

    def fail_instance_cleanup(
        self,
        claim: RegistrationCleanupClaim,
        error: str,
    ) -> bool:
        """Return a failed lease to quarantine for an explicit retry."""

        now = _utc_now()
        with closing(self._database.connect()) as connection:
            cursor = connection.execute(
                """
                UPDATE web_registration_instances
                SET lifecycle_status = 'cleanup_required',
                    cleanup_claim_token = '',
                    cleanup_claimed_at = '',
                    cleanup_error = ?,
                    updated_at = ?
                WHERE id = ?
                  AND lifecycle_status = 'cleaning'
                  AND cleanup_claim_token = ?
                """,
                (error.strip()[:1000], now, claim.instance.id, claim.claim_token),
            )
            connection.commit()
        return cursor.rowcount == 1

    def _active_session_row(
        self,
        connection: sqlite3.Connection,
        app_user_id: int,
    ) -> sqlite3.Row | None:
        return connection.execute(
            """
            SELECT s.id,
                   s.web_session_id,
                   s.app_user_id,
                   s.instance_id,
                   s.status,
                   s.started_at,
                   s.last_seen_at,
                   s.ended_at,
                   i.id AS instance_row_id,
                   i.anki_connect_url,
                   i.vnc_host,
                   i.vnc_port,
                   i.lifecycle_status AS instance_lifecycle_status,
                   i.reserved_session_id AS instance_reserved_session_id,
                   i.cleanup_error AS instance_cleanup_error,
                   i.updated_at AS instance_updated_at
            FROM web_registration_sessions s
            JOIN web_registration_instances i ON i.id = s.instance_id
            WHERE s.app_user_id = ?
              AND s.status IN ('active', 'finishing')
            ORDER BY s.started_at DESC
            LIMIT 1
            """,
            (int(app_user_id),),
        ).fetchone()

    def _outstanding_admission_row(
        self, connection: sqlite3.Connection, app_user_id: int,
    ) -> sqlite3.Row | None:
        return connection.execute(
            """
            SELECT a.id AS admission_id, a.*
            FROM web_registration_admissions a
            WHERE a.app_user_id = ?
              AND a.status IN ('waiting', 'turn_ready', 'signing_in')
            LIMIT 1
            """,
            (int(app_user_id),),
        ).fetchone()

    @staticmethod
    def _admission_row(
        connection: sqlite3.Connection, request_id: str,
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT a.id AS admission_id, a.* FROM web_registration_admissions a WHERE a.id = ?",
            (request_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError("registration admission disappeared")
        return row

    def _admission_result(
        self,
        connection: sqlite3.Connection,
        admission: sqlite3.Row,
        *,
        token: str = "",
        unavailable_reason: str = "",
    ) -> RegistrationStartResult:
        state = str(admission["status"])
        session: RegistrationSession | None = None
        instance: RegistrationInstance | None = None
        if str(admission["session_id"]):
            joined = connection.execute(
                """
                SELECT s.id, s.web_session_id, s.app_user_id, s.instance_id,
                       s.status, s.started_at, s.last_seen_at, s.ended_at,
                       i.id AS instance_row_id, i.anki_connect_url, i.vnc_host,
                       i.vnc_port, i.lifecycle_status AS instance_lifecycle_status,
                       i.reserved_session_id AS instance_reserved_session_id,
                       i.cleanup_error AS instance_cleanup_error,
                       i.updated_at AS instance_updated_at
                FROM web_registration_sessions s
                JOIN web_registration_instances i ON i.id = s.instance_id
                WHERE s.id = ?
                """,
                (str(admission["session_id"]),),
            ).fetchone()
            if joined is not None:
                session = _session_from_row(joined)
                instance = _instance_from_joined_row(joined)
        elif str(admission["instance_id"]):
            row = connection.execute(
                """
                SELECT id, anki_connect_url, vnc_host, vnc_port,
                       lifecycle_status, reserved_session_id, cleanup_error, updated_at
                FROM web_registration_instances WHERE id = ?
                """,
                (str(admission["instance_id"]),),
            ).fetchone()
            if row is not None:
                instance = _instance_from_row(row)
        position = 0
        if state == "waiting":
            position = int(connection.execute(
                """
                SELECT COUNT(*) FROM web_registration_admissions
                WHERE status = 'waiting'
                  AND sequence <= ?
                """,
                (int(admission["sequence"]),),
            ).fetchone()[0])
        seconds_remaining = 0
        if state == "turn_ready":
            seconds_remaining = _seconds_until(
                str(admission["offered_at"]), self._turn_offer_seconds,
            )
        elif state == "signing_in" and session is not None:
            seconds_remaining = max(0, int(self.session_seconds_remaining(session)))
        reason = unavailable_reason
        if not reason:
            if state == "waiting":
                reason = f"Waiting for a registration desktop (position {position})."
            elif state == "turn_ready":
                reason = "A registration desktop is ready; accept this turn to start your timer."
            elif state == "signing_in" and token == "":
                reason = "Registration is active; reopen it from the browser that accepted the turn."
        return RegistrationStartResult(
            started=(
                state == "signing_in"
                and session is not None
                and session.status == "active"
                and not unavailable_reason
            ),
            session=session,
            instance=instance,
            token=token,
            unavailable_reason=reason,
            state=state,
            request_id=str(admission["admission_id"]),
            position=position,
            seconds_remaining=seconds_remaining,
        )

    def _advance_admissions(self, connection: sqlite3.Connection, *, now: str) -> None:
        """Expire absent users/offers and offer free desktops in FIFO order."""

        current = datetime.fromisoformat(now)
        waiting_cutoff = (current - timedelta(
            seconds=self._waiting_presence_seconds,
        )).isoformat(timespec="seconds")
        offer_cutoff = (current - timedelta(
            seconds=self._turn_offer_seconds,
        )).isoformat(timespec="seconds")
        expired_offers = connection.execute(
            """
            SELECT id, instance_id FROM web_registration_admissions
            WHERE status = 'turn_ready' AND offered_at < ?
            ORDER BY sequence
            """,
            (offer_cutoff,),
        ).fetchall()
        for row in expired_offers:
            connection.execute(
                """
                UPDATE web_registration_instances
                SET lifecycle_status = 'available', reserved_session_id = '', updated_at = ?
                WHERE id = ? AND lifecycle_status = 'offered' AND reserved_session_id = ?
                """,
                (now, str(row["instance_id"]), str(row["id"])),
            )
        connection.execute(
            """
            UPDATE web_registration_admissions
            SET status = 'expired', ended_at = ?
            WHERE status = 'turn_ready' AND offered_at < ?
            """,
            (now, offer_cutoff),
        )
        connection.execute(
            """
            UPDATE web_registration_admissions
            SET status = 'expired', ended_at = ?
            WHERE status = 'waiting' AND last_seen_at < ?
            """,
            (now, waiting_cutoff),
        )
        available = connection.execute(
            """
            SELECT id FROM web_registration_instances
            WHERE lifecycle_status = 'available' ORDER BY id
            """
        ).fetchall()
        waiting = connection.execute(
            """
            SELECT id FROM web_registration_admissions
            WHERE status = 'waiting' ORDER BY sequence LIMIT ?
            """,
            (len(available),),
        ).fetchall()
        for instance_row, admission_row in zip(
            available,
            waiting,
            strict=False,
        ):
            instance_id = str(instance_row["id"])
            request_id = str(admission_row["id"])
            held = connection.execute(
                """
                UPDATE web_registration_instances
                SET lifecycle_status = 'offered', reserved_session_id = ?, updated_at = ?
                WHERE id = ? AND lifecycle_status = 'available'
                """,
                (request_id, now, instance_id),
            )
            offered = connection.execute(
                """
                UPDATE web_registration_admissions
                SET status = 'turn_ready', instance_id = ?, offered_at = ?
                WHERE id = ? AND status = 'waiting'
                """,
                (instance_id, now, request_id),
            )
            if held.rowcount != 1 or offered.rowcount != 1:
                raise RuntimeError("registration queue advancement was lost")

    def _available_instance(
        self, connection: sqlite3.Connection
    ) -> RegistrationInstance | None:
        row = connection.execute(
            """
            SELECT i.id, i.anki_connect_url, i.vnc_host, i.vnc_port,
                   i.lifecycle_status, i.reserved_session_id, i.cleanup_error,
                   i.updated_at
            FROM web_registration_instances i
            WHERE i.lifecycle_status = 'available'
            ORDER BY i.id
            LIMIT 1
            """
        ).fetchone()
        return _instance_from_row(row) if row is not None else None

    def _seed_instances(
        self,
        connection: sqlite3.Connection,
        instances: tuple[RegistrationInstanceConfig, ...],
    ) -> None:
        now = _utc_now()
        for instance in instances:
            connection.execute(
                """
                INSERT INTO web_registration_instances (
                    id, anki_connect_url, vnc_host, vnc_port,
                    lifecycle_status, cleanup_error, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, 'cleanup_required',
                        'initial lifecycle cleanup required', ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    anki_connect_url = excluded.anki_connect_url,
                    vnc_host = excluded.vnc_host,
                    vnc_port = excluded.vnc_port,
                    lifecycle_status = CASE WHEN lifecycle_status = 'retired'
                        THEN 'cleanup_required' ELSE lifecycle_status END,
                    cleanup_error = CASE WHEN lifecycle_status = 'retired'
                        THEN 'reintroduced desktop requires replacement' ELSE cleanup_error END,
                    completed_reset_token = CASE WHEN lifecycle_status = 'retired'
                        THEN '' ELSE completed_reset_token END,
                    updated_at = excluded.updated_at
                """,
                (
                    instance.id,
                    instance.anki_connect_url,
                    instance.vnc_host,
                    instance.vnc_port,
                    now,
                    now,
                ),
            )


def _finish_session(
    connection: sqlite3.Connection,
    session_id: str,
    app_user_id: int,
    *,
    now: str,
) -> None:
    cursor = connection.execute(
        """
        UPDATE web_registration_sessions
        SET status = 'finished', ended_at = ?, last_seen_at = ?
        WHERE id = ? AND app_user_id = ? AND status = 'finishing'
        """,
        (now, now, session_id, int(app_user_id)),
    )
    if cursor.rowcount != 1:
        raise ValueError("registration session is not being finished")
    released = connection.execute(
        """
        UPDATE web_registration_instances
        SET lifecycle_status = 'cleanup_required',
            cleanup_claim_token = '', cleanup_claimed_at = '',
            cleanup_error = '', updated_at = ?
        WHERE reserved_session_id = ? AND lifecycle_status = 'reserved'
        """,
        (now, session_id),
    )
    if released.rowcount != 1:
        raise ValueError("registration instance is not reserved by this session")
    completed = connection.execute(
        """
        UPDATE web_registration_admissions
        SET status = 'completed', ended_at = ?, last_seen_at = ?
        WHERE session_id = ? AND app_user_id = ? AND status = 'signing_in'
        """,
        (now, now, session_id, int(app_user_id)),
    )
    if completed.rowcount != 1:
        raise ValueError("registration admission is not signing in")


def _instance_from_row(row: sqlite3.Row) -> RegistrationInstance:
    return RegistrationInstance(
        id=str(row["id"]),
        anki_connect_url=str(row["anki_connect_url"]),
        vnc_host=str(row["vnc_host"]),
        vnc_port=int(row["vnc_port"]),
        lifecycle_status=str(row["lifecycle_status"]),
        reserved_session_id=str(row["reserved_session_id"]),
        cleanup_error=str(row["cleanup_error"]),
        updated_at=str(row["updated_at"]),
    )


def _instance_from_joined_row(row: sqlite3.Row) -> RegistrationInstance:
    return RegistrationInstance(
        id=str(row["instance_row_id"]),
        anki_connect_url=str(row["anki_connect_url"]),
        vnc_host=str(row["vnc_host"]),
        vnc_port=int(row["vnc_port"]),
        lifecycle_status=str(row["instance_lifecycle_status"]),
        reserved_session_id=str(row["instance_reserved_session_id"]),
        cleanup_error=str(row["instance_cleanup_error"]),
        updated_at=str(row["instance_updated_at"]),
    )


def _session_from_row(row: sqlite3.Row) -> RegistrationSession:
    return RegistrationSession(
        id=str(row["id"]),
        web_session_id=str(row["web_session_id"]),
        app_user_id=int(row["app_user_id"]),
        instance_id=str(row["instance_id"]),
        status=str(row["status"]),
        started_at=str(row["started_at"]),
        last_seen_at=str(row["last_seen_at"]),
        ended_at=str(row["ended_at"] or ""),
    )


def _valid_instance(instance: RegistrationInstanceConfig) -> bool:
    return bool(
        instance.id
        and instance.anki_connect_url
        and instance.vnc_host
        and instance.vnc_port
    )


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _seconds_until(started_at: str, lifetime_seconds: int) -> int:
    if not started_at:
        return 0
    started = datetime.fromisoformat(started_at)
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    return max(
        0,
        int((started + timedelta(seconds=lifetime_seconds) - datetime.now(UTC)).total_seconds()),
    )
