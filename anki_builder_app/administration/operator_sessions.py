"""Server-side operator session selection and audit persistence."""

from __future__ import annotations

import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.ports import UserIdentityRepository


@dataclass(frozen=True)
class OperatorSession:
    """One browser operator session with an optional acting-user selection."""

    session_id: str
    selected_app_user_id: int | None
    csrf_token: str
    created_at: str
    last_seen_at: str

    @property
    def effective_app_user_id(self) -> int | None:
        return self.selected_app_user_id


@dataclass(frozen=True)
class OperatorSessionEvent:
    """One immutable acting-user selection audit event."""

    event_id: int
    session_id: str
    action: str
    previous_app_user_id: int | None
    effective_app_user_id: int | None
    created_at: str


class OperatorSessionRepository:
    """Persist browser acting-user state against canonical application users."""

    def __init__(
        self,
        database: RuntimeDatabase,
        identities: UserIdentityRepository,
    ) -> None:
        self.database = database
        self.identities = identities

    def resolve_session(self, session_id: str) -> OperatorSession:
        """Create or refresh an anonymous trusted browser session."""

        cleaned_session_id = _required_session_id(session_id)
        now = _utc_now()
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM web_operator_sessions WHERE session_id = ?",
                (cleaned_session_id,),
            ).fetchone()
            if row is None:
                connection.execute(
                    """
                    INSERT INTO web_operator_sessions (
                        session_id, csrf_token, created_at, last_seen_at
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        cleaned_session_id,
                        secrets.token_urlsafe(32),
                        now,
                        now,
                    ),
                )
            else:
                connection.execute(
                    """
                    UPDATE web_operator_sessions
                    SET last_seen_at = ?
                    WHERE session_id = ?
                    """,
                    (now, cleaned_session_id),
                )
            stored = connection.execute(
                "SELECT * FROM web_operator_sessions WHERE session_id = ?",
                (cleaned_session_id,),
            ).fetchone()
            connection.commit()
        return _session_from_row(stored)

    def session_by_id(
        self,
        session_id: str,
        *,
        max_age_seconds: int,
    ) -> OperatorSession | None:
        if max_age_seconds < 1:
            raise ValueError("operator session max age must be positive")
        with closing(self.database.connect()) as connection:
            row = connection.execute(
                "SELECT * FROM web_operator_sessions WHERE session_id = ?",
                (_required_session_id(session_id),),
            ).fetchone()
            if row is not None and _is_expired(row, max_age_seconds):
                connection.execute(
                    "DELETE FROM web_operator_sessions WHERE session_id = ?",
                    (str(row["session_id"]),),
                )
                connection.commit()
                return None
        return _session_from_row(row) if row is not None else None

    def select_user(
        self,
        *,
        session_id: str,
        selected_app_user_id: int,
    ) -> OperatorSession:
        """Select an acting user and append its audit event."""

        selected_user = self.identities.user_by_id(selected_app_user_id)
        if selected_user is None:
            raise LookupError(f"selected application user not found: {selected_app_user_id}")
        if selected_user.status != "active":
            raise ValueError(f"selected application user is not active: {selected_app_user_id}")
        return self._change_selection(
            session_id=session_id,
            selected_app_user_id=selected_app_user_id,
            action="select",
        )

    def clear_selection(
        self,
        *,
        session_id: str,
    ) -> OperatorSession:
        """Clear the selected user and append its audit event."""

        return self._change_selection(
            session_id=session_id,
            selected_app_user_id=None,
            action="clear",
        )

    def events_for_session(self, session_id: str) -> tuple[OperatorSessionEvent, ...]:
        with closing(self.database.connect()) as connection:
            rows = connection.execute(
                """
                SELECT * FROM web_operator_session_events
                WHERE session_id = ?
                ORDER BY event_id
                """,
                (_required_session_id(session_id),),
            ).fetchall()
        return tuple(_event_from_row(row) for row in rows)

    def _change_selection(
        self,
        *,
        session_id: str,
        selected_app_user_id: int | None,
        action: str,
    ) -> OperatorSession:
        cleaned_session_id = _required_session_id(session_id)
        now = _utc_now()
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM web_operator_sessions WHERE session_id = ?",
                (cleaned_session_id,),
            ).fetchone()
            if row is None:
                connection.rollback()
                raise LookupError(f"operator session not found: {cleaned_session_id}")
            previous_app_user_id = _effective_user_id(row)
            effective_app_user_id = selected_app_user_id
            connection.execute(
                """
                UPDATE web_operator_sessions
                SET selected_app_user_id = ?, csrf_token = ?, last_seen_at = ?
                WHERE session_id = ?
                """,
                (
                    selected_app_user_id,
                    secrets.token_urlsafe(32),
                    now,
                    cleaned_session_id,
                ),
            )
            _insert_event(
                connection,
                session_id=cleaned_session_id,
                action=action,
                previous_app_user_id=previous_app_user_id,
                effective_app_user_id=effective_app_user_id,
                created_at=now,
            )
            stored = connection.execute(
                "SELECT * FROM web_operator_sessions WHERE session_id = ?",
                (cleaned_session_id,),
            ).fetchone()
            connection.commit()
        return _session_from_row(stored)


def _insert_event(
    connection: sqlite3.Connection,
    *,
    session_id: str,
    action: str,
    previous_app_user_id: int | None,
    effective_app_user_id: int | None,
    created_at: str,
) -> None:
    connection.execute(
        """
        INSERT INTO web_operator_session_events (
            session_id, action, previous_app_user_id,
            effective_app_user_id, created_at
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (
            session_id,
            action,
            previous_app_user_id,
            effective_app_user_id,
            created_at,
        ),
    )


def _session_from_row(row: sqlite3.Row) -> OperatorSession:
    return OperatorSession(
        session_id=str(row["session_id"]),
        selected_app_user_id=(
            int(row["selected_app_user_id"])
            if row["selected_app_user_id"] is not None
            else None
        ),
        csrf_token=str(row["csrf_token"]),
        created_at=str(row["created_at"]),
        last_seen_at=str(row["last_seen_at"]),
    )


def _event_from_row(row: sqlite3.Row) -> OperatorSessionEvent:
    return OperatorSessionEvent(
        event_id=int(row["event_id"]),
        session_id=str(row["session_id"]),
        action=str(row["action"]),
        previous_app_user_id=_optional_int(row["previous_app_user_id"]),
        effective_app_user_id=_optional_int(row["effective_app_user_id"]),
        created_at=str(row["created_at"]),
    )


def _effective_user_id(row: sqlite3.Row) -> int | None:
    selected = row["selected_app_user_id"]
    return int(selected) if selected is not None else None


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if not isinstance(value, (int, str, bytes, bytearray)):
        raise TypeError(f"expected SQLite integer value, got {type(value).__name__}")
    return int(value)


def _required_session_id(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("operator session id is required")
    return cleaned


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _is_expired(row: sqlite3.Row, max_age_seconds: int) -> bool:
    last_seen = datetime.fromisoformat(str(row["last_seen_at"]).replace("Z", "+00:00"))
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=UTC)
    return last_seen < datetime.now(UTC) - timedelta(seconds=max_age_seconds)
