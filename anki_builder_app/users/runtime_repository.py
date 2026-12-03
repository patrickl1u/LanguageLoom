"""SQLite adapter for configured Anki runtimes."""

from __future__ import annotations

import sqlite3
import uuid

from .models import AnkiRuntime
from .sqlite_base import SqliteRepository
from .sqlite_rows import required_text, runtime_from_row


class SqliteAnkiRuntimeRepository(SqliteRepository):
    """Persist stable runtime identities and endpoints."""

    def upsert_runtime(self, runtime: AnkiRuntime) -> AnkiRuntime:
        runtime_id = required_text(runtime.runtime_id, "Anki runtime id")
        display_name = required_text(
            runtime.display_name,
            "Anki runtime display name",
        )
        anki_connect_url = required_text(
            runtime.anki_connect_url,
            "AnkiConnect URL",
        )
        with self.connection() as connection:
            _upsert_runtime_row(
                connection,
                runtime_id=runtime_id,
                display_name=display_name,
                anki_connect_url=anki_connect_url,
                enabled=runtime.enabled,
            )
            row = connection.execute(
                "SELECT * FROM anki_runtimes WHERE runtime_id = ?",
                (runtime_id,),
            ).fetchone()
            self.commit(connection)
        return runtime_from_row(row)

    def configure_runtime(self, runtime: AnkiRuntime) -> AnkiRuntime:
        runtime_id = required_text(runtime.runtime_id, "Anki runtime id")
        display_name = required_text(
            runtime.display_name,
            "Anki runtime display name",
        )
        anki_connect_url = required_text(
            runtime.anki_connect_url,
            "AnkiConnect URL",
        )
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                endpoint_owner = connection.execute(
                    """
                    SELECT runtime_id, display_name
                    FROM anki_runtimes
                    WHERE anki_connect_url = ?
                    LIMIT 1
                    """,
                    (anki_connect_url,),
                ).fetchone()
                owner_id = (
                    str(endpoint_owner["runtime_id"])
                    if endpoint_owner is not None
                    else None
                )
                if owner_id is not None and owner_id != runtime_id:
                    migration_owned = owner_id.startswith("runtime-") or (
                        owner_id == "primary"
                        and str(endpoint_owner["display_name"]) == "Anki Runtime 1"
                    )
                    if not migration_owned:
                        raise ValueError(
                            "AnkiConnect endpoint is already assigned to "
                            f"configured runtime {owner_id!r}"
                        )
                    placeholder_url = (
                        f"anki-builder-pending://{owner_id}/{uuid.uuid4().hex}"
                    )
                    connection.execute(
                        """
                        UPDATE anki_runtimes
                        SET anki_connect_url = ?
                        WHERE runtime_id = ?
                        """,
                        (placeholder_url, owner_id),
                    )
                    _upsert_runtime_row(
                        connection,
                        runtime_id=runtime_id,
                        display_name=display_name,
                        anki_connect_url=anki_connect_url,
                        enabled=runtime.enabled,
                    )
                    connection.execute(
                        """
                        UPDATE anki_accounts
                        SET anki_runtime_id = ?
                        WHERE anki_runtime_id = ?
                        """,
                        (runtime_id, owner_id),
                    )
                    connection.execute(
                        "DELETE FROM anki_runtimes WHERE runtime_id = ?",
                        (owner_id,),
                    )
                else:
                    _upsert_runtime_row(
                        connection,
                        runtime_id=runtime_id,
                        display_name=display_name,
                        anki_connect_url=anki_connect_url,
                        enabled=runtime.enabled,
                    )
                row = connection.execute(
                    "SELECT * FROM anki_runtimes WHERE runtime_id = ?",
                    (runtime_id,),
                ).fetchone()
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)
        return runtime_from_row(row)

    def runtime_by_id(self, runtime_id: str) -> AnkiRuntime | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM anki_runtimes WHERE runtime_id = ? LIMIT 1",
                (required_text(runtime_id, "Anki runtime id"),),
            ).fetchone()
        return runtime_from_row(row) if row is not None else None

    def list_runtimes(
        self,
        *,
        include_disabled: bool = False,
    ) -> list[AnkiRuntime]:
        where = "" if include_disabled else "WHERE enabled = 1"
        with self.connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM anki_runtimes {where} ORDER BY runtime_id"
            ).fetchall()
        return [runtime_from_row(row) for row in rows]


def _upsert_runtime_row(
    connection: sqlite3.Connection,
    *,
    runtime_id: str,
    display_name: str,
    anki_connect_url: str,
    enabled: bool,
) -> None:
    connection.execute(
        """
        INSERT INTO anki_runtimes (
            runtime_id, display_name, anki_connect_url, enabled
        ) VALUES (?, ?, ?, ?)
        ON CONFLICT(runtime_id) DO UPDATE SET
            display_name = excluded.display_name,
            anki_connect_url = excluded.anki_connect_url,
            enabled = excluded.enabled,
            updated_at = CURRENT_TIMESTAMP
        """,
        (
            runtime_id,
            display_name,
            anki_connect_url,
            int(enabled),
        ),
    )
