"""SQLite adapter for canonical users and external identities."""

from __future__ import annotations

from .models import AppUser, ExternalIdentity
from .sqlite_base import SqliteRepository
from .sqlite_rows import identity_from_row, required_text, user_from_row, user_status


class SqliteUserIdentityRepository(SqliteRepository):
    """Persist application users and their external identities."""

    def create_user(self, display_name: str, *, status: str = "active") -> AppUser:
        label = required_text(display_name, "display name")
        cleaned_status = user_status(status)
        with self.connection() as connection:
            cursor = connection.execute(
                "INSERT INTO app_users (display_name, status) VALUES (?, ?)",
                (label, cleaned_status),
            )
            user_id = cursor.lastrowid
            if user_id is None:
                raise RuntimeError("SQLite did not return an app user id")
            row = connection.execute(
                "SELECT * FROM app_users WHERE id = ?",
                (int(user_id),),
            ).fetchone()
            self.commit(connection)
        return user_from_row(row)

    def user_by_id(self, app_user_id: int) -> AppUser | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM app_users WHERE id = ? LIMIT 1",
                (int(app_user_id),),
            ).fetchone()
        return user_from_row(row) if row is not None else None

    def list_users(self) -> list[AppUser]:
        with self.connection() as connection:
            rows = connection.execute("SELECT * FROM app_users ORDER BY id").fetchall()
        return [user_from_row(row) for row in rows]

    def update_user(
        self,
        app_user_id: int,
        display_name: str,
        *,
        status: str = "active",
    ) -> AppUser:
        label = required_text(display_name, "display name")
        cleaned_status = user_status(status)
        with self.connection() as connection:
            connection.execute(
                """
                UPDATE app_users
                SET display_name = ?, status = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (label, cleaned_status, int(app_user_id)),
            )
            row = connection.execute(
                "SELECT * FROM app_users WHERE id = ?",
                (int(app_user_id),),
            ).fetchone()
            self.commit(connection)
        if row is None:
            raise LookupError(f"application user not found: {app_user_id}")
        return user_from_row(row)

    def delete_user(self, app_user_id: int) -> None:
        with self.connection() as connection:
            connection.execute(
                "DELETE FROM app_users WHERE id = ?",
                (int(app_user_id),),
            )
            self.commit(connection)

    def user_for_identity(
        self,
        provider: str,
        provider_subject: str,
    ) -> AppUser | None:
        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT u.*
                FROM app_users u
                JOIN external_identities i ON i.app_user_id = u.id
                WHERE i.provider = ? AND i.provider_subject = ?
                LIMIT 1
                """,
                (
                    required_text(provider, "identity provider"),
                    required_text(provider_subject, "provider subject"),
                ),
            ).fetchone()
        return user_from_row(row) if row is not None else None

    def add_identity(
        self,
        app_user_id: int,
        provider: str,
        provider_subject: str,
    ) -> ExternalIdentity:
        cleaned_provider = required_text(provider, "identity provider")
        cleaned_subject = required_text(provider_subject, "provider subject")
        with self.connection() as connection:
            connection.execute(
                """
                INSERT INTO external_identities (
                    app_user_id, provider, provider_subject
                ) VALUES (?, ?, ?)
                """,
                (int(app_user_id), cleaned_provider, cleaned_subject),
            )
            row = connection.execute(
                """
                SELECT app_user_id, provider, provider_subject, created_at
                FROM external_identities
                WHERE provider = ? AND provider_subject = ?
                """,
                (cleaned_provider, cleaned_subject),
            ).fetchone()
            self.commit(connection)
        return identity_from_row(row)

    def ensure_user_for_identity(
        self,
        provider: str,
        provider_subject: str,
        display_name: str,
    ) -> AppUser:
        cleaned_provider = required_text(provider, "identity provider")
        cleaned_subject = required_text(provider_subject, "provider subject")
        label = required_text(display_name, "display name")
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT u.*
                FROM app_users u
                JOIN external_identities i ON i.app_user_id = u.id
                WHERE i.provider = ? AND i.provider_subject = ?
                LIMIT 1
                """,
                (cleaned_provider, cleaned_subject),
            ).fetchone()
            if row is None:
                cursor = connection.execute(
                    "INSERT INTO app_users (display_name, status) VALUES (?, 'active')",
                    (label,),
                )
                app_user_id = cursor.lastrowid
                if app_user_id is None:
                    raise RuntimeError("SQLite did not return an app user id")
                connection.execute(
                    """
                    INSERT INTO external_identities (
                        app_user_id, provider, provider_subject
                    ) VALUES (?, ?, ?)
                    """,
                    (int(app_user_id), cleaned_provider, cleaned_subject),
                )
                row = connection.execute(
                    "SELECT * FROM app_users WHERE id = ?",
                    (int(app_user_id),),
                ).fetchone()
            self.commit(connection)
        return user_from_row(row)

    def identity_for_user(
        self,
        app_user_id: int,
        provider: str,
    ) -> ExternalIdentity | None:
        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT app_user_id, provider, provider_subject, created_at
                FROM external_identities
                WHERE app_user_id = ? AND provider = ?
                LIMIT 1
                """,
                (
                    int(app_user_id),
                    required_text(provider, "identity provider"),
                ),
            ).fetchone()
        return identity_from_row(row) if row is not None else None

    def replace_identity_subject(
        self,
        provider: str,
        old_provider_subject: str,
        new_provider_subject: str,
    ) -> ExternalIdentity:
        cleaned_provider = required_text(provider, "identity provider")
        old_subject = required_text(old_provider_subject, "old provider subject")
        new_subject = required_text(new_provider_subject, "new provider subject")
        with self.connection() as connection:
            cursor = connection.execute(
                """
                UPDATE external_identities
                SET provider_subject = ?
                WHERE provider = ? AND provider_subject = ?
                """,
                (new_subject, cleaned_provider, old_subject),
            )
            row = connection.execute(
                """
                SELECT app_user_id, provider, provider_subject, created_at
                FROM external_identities
                WHERE provider = ? AND provider_subject = ?
                """,
                (cleaned_provider, new_subject),
            ).fetchone()
            self.commit(connection)
        if cursor.rowcount != 1 or row is None:
            raise LookupError(
                f"external identity not found: {cleaned_provider}:{old_subject}"
            )
        return identity_from_row(row)
