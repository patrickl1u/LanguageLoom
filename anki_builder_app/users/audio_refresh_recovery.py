"""Exact additive migration-37 projection; orchestration must fence all writers first.

Only the application database is changed. Canonical mutations, accounts and Anki
media are never restored from a snapshot. Archives have no ownership foreign keys
so a retained runtime can continue deleting users and profiles normally.
"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Any

from anki_builder_app.persistence.sqlite import Migration, connect_sqlite
from .audio_refresh_schema import create_audio_refresh_tables

TABLES = (
    "audio_refresh_jobs",
    "audio_refresh_items",
    "audio_refresh_recordings",
    "audio_refresh_manual_guards",
)
PREFIX = "recovery_audio_refresh_v37_"
OPERATIONS = PREFIX + "operations"


def _schema(connection: sqlite3.Connection) -> dict[str, str]:
    placeholders = ",".join("?" for _ in TABLES)
    return {
        str(row[0]): str(row[1])
        for row in connection.execute(
            f"SELECT name, sql FROM sqlite_master WHERE tbl_name IN ({placeholders}) AND sql IS NOT NULL",
            TABLES,
        )
    }


def _expected() -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    create_audio_refresh_tables(connection)
    return connection


def _columns(connection: sqlite3.Connection, table: str) -> tuple[str, ...]:
    return tuple(
        str(row[1]) for row in connection.execute(f'PRAGMA table_info("{table}")')
    )


def _archive_statements(expected: sqlite3.Connection) -> tuple[str, ...]:
    statements = [
        f"CREATE TABLE {OPERATIONS} (operation_id TEXT PRIMARY KEY, receipt_json TEXT NOT NULL, restored INTEGER NOT NULL DEFAULT 0 CHECK(restored IN (0,1)))"
    ]
    for table in TABLES:
        columns = ", ".join(
            f'"{row[1]}" {row[2]}'
            for row in expected.execute(f'PRAGMA table_info("{table}")')
        )
        statements.append(
            f"CREATE TABLE {PREFIX}{table} (recovery_operation_id TEXT NOT NULL, {columns})"
        )
    return tuple(statements)


def _ensure_archive_schema(
    connection: sqlite3.Connection, *, create: bool = False
) -> None:
    with closing(_expected()) as expected:
        statements = _archive_statements(expected)
    expected_schema: dict[str, str] = {}
    with closing(sqlite3.connect(":memory:")) as scratch:
        for statement in statements:
            scratch.execute(statement)
        expected_schema = dict(
            scratch.execute("SELECT name,sql FROM sqlite_master WHERE sql IS NOT NULL")
        )
    actual = dict(
        connection.execute(
            "SELECT name,sql FROM sqlite_master WHERE name LIKE ? AND sql IS NOT NULL",
            (PREFIX + "%",),
        )
    )
    if not actual and create:
        for statement in statements:
            connection.execute(statement)
    elif actual != expected_schema:
        raise RuntimeError("audio refresh recovery archive schema mismatch")


def _validate_ledger(
    connection: sqlite3.Connection,
    version: int,
    required_migrations: Sequence[Migration],
) -> None:

    expected = [
        (migration.version, migration.name)
        for migration in required_migrations
        if migration.version <= version
    ]
    actual = [
        tuple(row)
        for row in connection.execute(
            "SELECT version,name FROM schema_migrations ORDER BY version"
        )
    ]
    if actual != expected:
        raise RuntimeError("audio refresh recovery requires exact migration ledger")


def _archive_identity(
    connection: sqlite3.Connection, operation_id: str
) -> dict[str, str]:
    identities = {}
    for table in TABLES:
        digest = hashlib.sha256()
        for row in connection.execute(
            f"SELECT * FROM {PREFIX}{table} WHERE recovery_operation_id=? ORDER BY rowid",
            (operation_id,),
        ):
            digest.update(
                json.dumps(tuple(row), ensure_ascii=True, separators=(",", ":")).encode(
                    "utf-8"
                )
            )
            digest.update(b"\n")
        identities[table] = digest.hexdigest()
    return identities


def _checked_receipt(raw: str, operation_id: str) -> dict[str, Any]:
    receipt = json.loads(raw)
    fields = {
        "schema_version",
        "operation_id",
        "from_schema",
        "to_schema",
        "retained_source_sha",
        "retained_runtime_digest",
        "archived_counts",
        "archive_sha256",
        "replayed",
        "outcome",
    }
    if (
        not isinstance(receipt, dict)
        or set(receipt) != fields
        or receipt["schema_version"] != 1
        or receipt["operation_id"] != operation_id
        or receipt["from_schema"] != 37
        or receipt["to_schema"] != 36
        or receipt["outcome"] != "projected"
        or receipt["replayed"] is not False
        or not isinstance(receipt["archived_counts"], dict)
        or set(receipt["archived_counts"]) != set(TABLES)
        or any(
            type(value) is not int or value < 0
            for value in receipt["archived_counts"].values()
        )
        or not isinstance(receipt["archive_sha256"], dict)
        or set(receipt["archive_sha256"]) != set(TABLES)
        or any(
            not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
            for value in receipt["archive_sha256"].values()
        )
        or not isinstance(receipt["retained_source_sha"], str)
        or not re.fullmatch(r"[0-9a-f]{40}", receipt["retained_source_sha"])
        or not isinstance(receipt["retained_runtime_digest"], str)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", receipt["retained_runtime_digest"])
    ):
        raise RuntimeError("invalid audio refresh recovery receipt")
    return receipt


def _validate_projected(
    connection: sqlite3.Connection, required_migrations: Sequence[Migration]
) -> None:
    _validate_ledger(connection, 36, required_migrations)
    if _schema(connection):
        raise RuntimeError(
            "audio refresh recovery projection contains live feature schema"
        )
    _ensure_archive_schema(connection)


def project_schema_37_to_36(
    path: str | Path,
    *,
    operation_id: str,
    required_migrations: Sequence[Migration],
    retained_source_sha: str,
    retained_runtime_digest: str,
) -> dict[str, Any]:
    """Atomically project exactly schema 37; replay only the same bound operation.

    The caller proves verified suspension, snapshot publication, retained image
    identity and PVC binding before invoking this database-only operation.
    """
    if tuple(migration.version for migration in required_migrations) != tuple(
        range(1, 38)
    ):
        raise ValueError("recovery requires the exact migration-37 policy")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", operation_id):
        raise ValueError("invalid recovery operation ID")
    if not re.fullmatch(r"[0-9a-f]{40}", retained_source_sha) or not re.fullmatch(
        r"sha256:[0-9a-f]{64}", retained_runtime_digest
    ):
        raise ValueError("invalid retained runtime identity")
    database = Path(path)
    if not database.is_file() or database.is_symlink():
        raise RuntimeError("recovery requires an existing regular database")
    with closing(connect_sqlite(database, isolation_level=None)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            archive_exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name=?", (OPERATIONS,)
            ).fetchone()
            if archive_exists:
                _ensure_archive_schema(connection)
                previous = connection.execute(
                    f"SELECT receipt_json,restored FROM {OPERATIONS} WHERE operation_id=?",
                    (operation_id,),
                ).fetchone()
                if previous:
                    receipt = _checked_receipt(previous[0], operation_id)
                    if (
                        receipt["retained_source_sha"] != retained_source_sha
                        or receipt["retained_runtime_digest"] != retained_runtime_digest
                        or previous[1]
                    ):
                        raise RuntimeError(
                            "recovery operation identity or lifecycle mismatch"
                        )
                    _validate_projected(connection, required_migrations)
                    for table, count in receipt["archived_counts"].items():
                        actual = connection.execute(
                            f"SELECT count(*) FROM {PREFIX}{table} WHERE recovery_operation_id=?",
                            (operation_id,),
                        ).fetchone()[0]
                        if actual != count:
                            raise RuntimeError("recovery archive count mismatch")
                    if (
                        _archive_identity(connection, operation_id)
                        != receipt["archive_sha256"]
                    ):
                        raise RuntimeError("recovery archive identity mismatch")
                    connection.commit()
                    return {**receipt, "replayed": True}
            if (
                not archive_exists
                and connection.execute(
                    "SELECT max(version) FROM schema_migrations"
                ).fetchone()[0]
                == 36
            ):
                _validate_ledger(connection, 36, required_migrations)
                if _schema(connection):
                    raise RuntimeError("schema 36 contains unexpected feature schema")
                if connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE name LIKE ?", (PREFIX + "%",)
                ).fetchone():
                    raise RuntimeError("schema 36 contains unexpected recovery archive")
                connection.commit()
                return {
                    "schema_version": 1,
                    "operation_id": operation_id,
                    "from_schema": 36,
                    "to_schema": 36,
                    "retained_source_sha": retained_source_sha,
                    "retained_runtime_digest": retained_runtime_digest,
                    "archived_counts": {table: 0 for table in TABLES},
                    "archive_sha256": {
                        table: hashlib.sha256(b"").hexdigest() for table in TABLES
                    },
                    "replayed": False,
                    "outcome": "already_compatible",
                }
            _validate_ledger(connection, 37, required_migrations)
            with closing(_expected()) as expected:
                if _schema(connection) != _schema(expected):
                    raise RuntimeError(
                        "audio refresh recovery requires exact feature schema"
                    )
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise RuntimeError("audio refresh recovery requires valid foreign keys")
            _ensure_archive_schema(connection, create=True)
            if connection.execute(
                f"SELECT 1 FROM {OPERATIONS} WHERE restored=0"
            ).fetchone():
                raise RuntimeError("another recovery projection is unresolved")
            counts = {}
            for table in TABLES:
                counts[table] = connection.execute(
                    f"SELECT count(*) FROM {table}"
                ).fetchone()[0]
                connection.execute(
                    f"INSERT INTO {PREFIX}{table} SELECT ?,* FROM {table}",
                    (operation_id,),
                )
            for table in (TABLES[1], TABLES[0], *TABLES[2:]):
                connection.execute(f"DROP TABLE {table}")
            connection.execute("DELETE FROM schema_migrations WHERE version=37")
            receipt = {
                "schema_version": 1,
                "operation_id": operation_id,
                "outcome": "projected",
                "from_schema": 37,
                "to_schema": 36,
                "retained_source_sha": retained_source_sha,
                "retained_runtime_digest": retained_runtime_digest,
                "archived_counts": counts,
                "archive_sha256": _archive_identity(connection, operation_id),
                "replayed": False,
            }
            connection.execute(
                f"INSERT INTO {OPERATIONS}(operation_id,receipt_json) VALUES (?,?)",
                (operation_id, json.dumps(receipt, sort_keys=True)),
            )
            _validate_projected(connection, required_migrations)
            connection.commit()
            return receipt
        except BaseException:
            connection.rollback()
            raise


def restore_archived_history(connection: sqlite3.Connection) -> None:
    """Reimport available owners without ever replaying a generation operation."""
    if (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name=?", (OPERATIONS,)
        ).fetchone()
        is None
    ):
        return
    _ensure_archive_schema(connection)
    operations = connection.execute(
        f"SELECT operation_id FROM {OPERATIONS} WHERE restored=0"
    ).fetchall()
    if len(operations) > 1:
        raise RuntimeError("ambiguous audio refresh recovery archive")
    for (operation_id,) in operations:
        receipt = _checked_receipt(
            connection.execute(
                f"SELECT receipt_json FROM {OPERATIONS} WHERE operation_id=?",
                (operation_id,),
            ).fetchone()[0],
            operation_id,
        )
        if _archive_identity(connection, operation_id) != receipt["archive_sha256"]:
            raise RuntimeError("recovery archive identity mismatch")
        for table in TABLES:
            columns = _columns(connection, table)
            names = ",".join(f'"{name}"' for name in columns)
            if table == "audio_refresh_items":
                ownership = (
                    "EXISTS (SELECT 1 FROM audio_refresh_jobs j WHERE j.id=a.job_id)"
                )
            elif table == "audio_refresh_jobs":
                ownership = "EXISTS (SELECT 1 FROM study_targets t JOIN anki_accounts k ON k.account_id=t.anki_account_id WHERE t.target_id=a.profile_id AND t.app_user_id=a.app_user_id AND k.app_user_id=a.app_user_id AND k.account_id=json_extract(a.snapshot_json,'$.account_id'))"
            else:
                ownership = "EXISTS (SELECT 1 FROM study_targets t JOIN anki_accounts k ON k.account_id=t.anki_account_id WHERE t.target_id=a.profile_id AND t.app_user_id=a.app_user_id AND k.account_id=a.account_id AND k.app_user_id=a.app_user_id)"
            connection.execute(
                f"INSERT INTO {table} ({names}) SELECT {','.join('a.' + name for name in columns)} FROM {PREFIX}{table} a WHERE recovery_operation_id=? AND {ownership}",
                (operation_id,),
            )
        connection.execute(
            "UPDATE audio_refresh_jobs SET state='cancelled',cancel_requested=1,reason_code='retained_runtime_restore' WHERE state NOT IN ('completed','completed_with_errors','cancelled')"
        )
        connection.execute(
            "UPDATE audio_refresh_jobs SET lease_token='',lease_expires_at='',not_before_at=''"
        )
        connection.execute(
            "UPDATE audio_refresh_items SET generation_state=CASE WHEN mutation_id='' THEN 'cancelled' ELSE 'uncertain' END,reason_code='retained_runtime_restore' WHERE generation_state IN ('pending','running')"
        )
        connection.execute(
            f"UPDATE {OPERATIONS} SET restored=1 WHERE operation_id=?", (operation_id,)
        )
