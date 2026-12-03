"""SQLite adapter for per-user Anki accounts."""

from __future__ import annotations

from dataclasses import asdict
import json

from .models import AnkiAccount
from .sqlite_base import SqliteRepository
from .sqlite_rows import account_from_row, required_text


class SqliteAnkiAccountRepository(SqliteRepository):
    """Persist account registration and sync state."""

    def retain_replaced_account(
        self, account: AnkiAccount, *, replacement_profile_name: str
    ) -> None:
        """Retain exactly one source binding within registration publication.

        Collection and media files remain in place. Their absence from the
        mutation ledger is not evidence that they are safe to delete.
        """

        if self._transaction_connection is None:
            raise RuntimeError("account retirement requires atomic publication")
        connection = self._transaction_connection
        current = connection.execute(
            "SELECT * FROM anki_accounts WHERE account_id = ? AND app_user_id = ?",
            (account.account_id, account.app_user_id),
        ).fetchone()
        if current is None or account_from_row(current) != account:
            raise PermissionError("Anki account changed before replacement")
        if replacement_profile_name == account.anki_profile_name:
            raise ValueError("replacement must use an isolated profile")
        targets = connection.execute(
            "SELECT * FROM study_targets WHERE app_user_id = ? AND anki_account_id = ?",
            (account.app_user_id, account.account_id),
        ).fetchall()
        connection.execute(
            """
            INSERT INTO retired_anki_accounts (
                app_user_id, runtime_id, profile_name, replacement_profile_name,
                account_json, targets_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                account.app_user_id,
                account.anki_runtime_id,
                account.anki_profile_name,
                replacement_profile_name,
                json.dumps(asdict(account), sort_keys=True),
                json.dumps([dict(row) for row in targets], sort_keys=True),
            ),
        )

    def retained_profile_count(self, app_user_id: int) -> int:
        """Return only the requesting user's retained-profile count, no secrets."""

        with self.connection() as connection:
            row = connection.execute(
                "SELECT count(*) FROM retired_anki_accounts WHERE app_user_id = ?",
                (int(app_user_id),),
            ).fetchone()
            return int(row[0])

    def upsert_account(self, account: AnkiAccount) -> AnkiAccount:
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            account_id = required_text(account.account_id, "account id")
            try:
                existing = connection.execute(
                    """
                    SELECT account_id, app_user_id
                    FROM anki_accounts
                    WHERE account_id = ?
                    """,
                    (account_id,),
                ).fetchone()
                if (
                    existing is not None
                    and existing["app_user_id"] != account.app_user_id
                ):
                    raise PermissionError(
                        f"Anki account ownership cannot be changed: {account_id}"
                    )
                if account.app_user_id is not None:
                    existing_for_user = connection.execute(
                        """
                        SELECT account_id
                        FROM anki_accounts
                        WHERE app_user_id = ?
                        """,
                        (int(account.app_user_id),),
                    ).fetchone()
                    if (
                        existing_for_user is not None
                        and str(existing_for_user["account_id"]) != account_id
                    ):
                        raise PermissionError(
                            "application user already owns another Anki account: "
                            f"{account.app_user_id}"
                        )
                connection.execute(
                    """
                    INSERT INTO anki_accounts (
                        account_id, app_user_id, display_label, anki_runtime_id,
                        anki_profile_name, registration_status, sync_status,
                        last_sync_at, last_sync_error, registration_payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(account_id) DO UPDATE SET
                        display_label = excluded.display_label,
                        anki_runtime_id = excluded.anki_runtime_id,
                        anki_profile_name = excluded.anki_profile_name,
                        registration_status = excluded.registration_status,
                        sync_status = excluded.sync_status,
                        last_sync_at = excluded.last_sync_at,
                        last_sync_error = excluded.last_sync_error,
                        registration_payload_json =
                            excluded.registration_payload_json,
                        last_successful_sync_at = CASE
                            WHEN anki_accounts.anki_profile_name = excluded.anki_profile_name
                             AND anki_accounts.anki_runtime_id = excluded.anki_runtime_id
                            THEN anki_accounts.last_successful_sync_at
                            ELSE ''
                        END,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        account_id,
                        account.app_user_id,
                        account.display_label.strip(),
                        required_text(account.anki_runtime_id, "Anki runtime id"),
                        required_text(
                            account.anki_profile_name,
                            "Anki profile name",
                        ),
                        required_text(
                            account.registration_status,
                            "registration status",
                        ),
                        required_text(account.sync_status, "sync status"),
                        account.last_sync_at,
                        account.last_sync_error,
                        account.registration_payload_json or "{}",
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM anki_accounts WHERE account_id = ?",
                    (account_id,),
                ).fetchone()
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)
        return account_from_row(row)

    def account_for_user(self, app_user_id: int) -> AnkiAccount | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM anki_accounts WHERE app_user_id = ? LIMIT 1",
                (int(app_user_id),),
            ).fetchone()
        return account_from_row(row) if row is not None else None

    def account_by_id(self, account_id: str) -> AnkiAccount | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM anki_accounts WHERE account_id = ? LIMIT 1",
                (account_id.strip(),),
            ).fetchone()
        return account_from_row(row) if row is not None else None

    def list_accounts(
        self,
        *,
        registered_only: bool = True,
    ) -> list[AnkiAccount]:
        where = "WHERE registration_status = 'registered'" if registered_only else ""
        with self.connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM anki_accounts {where} "
                "ORDER BY app_user_id, account_id"
            ).fetchall()
        return [account_from_row(row) for row in rows]

    def delete_account_for_user(self, app_user_id: int) -> None:
        with self.connection() as connection:
            connection.execute(
                "DELETE FROM anki_accounts WHERE app_user_id = ?",
                (int(app_user_id),),
            )
            self.commit(connection)

    def update_registration_payload(
        self,
        app_user_id: int,
        registration_payload_json: str,
    ) -> AnkiAccount:
        with self.connection() as connection:
            connection.execute(
                """
                UPDATE anki_accounts
                SET registration_payload_json = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE app_user_id = ?
                """,
                (registration_payload_json, int(app_user_id)),
            )
            row = connection.execute(
                "SELECT * FROM anki_accounts WHERE app_user_id = ?",
                (int(app_user_id),),
            ).fetchone()
            self.commit(connection)
        if row is None:
            raise LookupError(
                f"registered Anki account not found for app user: {app_user_id}"
            )
        return account_from_row(row)

    def record_account_sync_result(
        self,
        app_user_id: int,
        status: str,
        error_text: str = "",
    ) -> None:
        with self.connection() as connection:
            connection.execute(
                """
                UPDATE anki_accounts
                SET last_sync_at = CURRENT_TIMESTAMP,
                    last_successful_sync_at = CASE WHEN ? = 'succeeded'
                        THEN CURRENT_TIMESTAMP ELSE last_successful_sync_at END,
                    sync_status = ?,
                    last_sync_error = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE app_user_id = ?
                """,
                (status.strip(), status.strip(), error_text[:2000], int(app_user_id)),
            )
            self.commit(connection)
