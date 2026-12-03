"""Shared SQLite connection and versioned-migration primitives."""

from __future__ import annotations

import math
import re
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypeAlias, cast


DEFAULT_SQLITE_TIMEOUT_SECONDS = 30.0
_SQLITE_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SqliteIsolationLevel: TypeAlias = Literal[
    "",
    "DEFERRED",
    "EXCLUSIVE",
    "IMMEDIATE",
]


def connect_sqlite(
    path: str | Path,
    *,
    timeout_seconds: float = DEFAULT_SQLITE_TIMEOUT_SECONDS,
    isolation_level: SqliteIsolationLevel | None = "DEFERRED",
) -> sqlite3.Connection:
    """Open one configured SQLite connection for an independently owned store."""

    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("SQLite timeout_seconds must be positive and finite")
    connection = sqlite3.connect(
        Path(path),
        timeout=timeout_seconds,
        isolation_level=cast(Any, isolation_level),
    )
    try:
        connection.execute(
            f"PRAGMA busy_timeout = {max(1, round(timeout_seconds * 1000))}"
        )
        connection.execute("PRAGMA foreign_keys = ON")
        connection.row_factory = sqlite3.Row
    except Exception:
        connection.close()
        raise
    return connection


def sqlite_table_columns(
    connection: sqlite3.Connection,
    table: str,
) -> frozenset[str]:
    """Return the declared columns for one validated SQLite table name."""

    table_name = _validated_identifier(table, "table")
    rows = connection.execute(f'PRAGMA table_info("{table_name}")')
    return frozenset(str(row[1]) for row in rows)


def sqlite_table_exists(connection: sqlite3.Connection, table: str) -> bool:
    """Return whether one validated SQLite table exists."""

    table_name = _validated_identifier(table, "table")
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def ensure_sqlite_column(
    connection: sqlite3.Connection,
    table: str,
    column: str,
    definition: str,
) -> bool:
    """Add one missing column and report whether the schema changed."""

    table_name = _validated_identifier(table, "table")
    column_name = _validated_identifier(column, "column")
    column_definition = definition.strip()
    if not column_definition or ";" in column_definition:
        raise ValueError("SQLite column definition must be one non-empty statement")
    if column_name in sqlite_table_columns(connection, table_name):
        return False
    connection.execute(
        f'ALTER TABLE "{table_name}" ADD COLUMN "{column_name}" {column_definition}'
    )
    return True


@dataclass(frozen=True)
class Migration:
    """One immutable schema migration."""

    version: int
    name: str
    apply: Callable[[sqlite3.Connection], None]


@dataclass(frozen=True)
class MigrationResult:
    """Versions applied by one runner invocation and its optional backup."""

    applied_versions: tuple[int, ...]
    backup_path: Path | None


class SqliteMigrationRunner:
    """Apply ordered migrations transactionally with an initial SQLite backup."""

    def __init__(self, path: str | Path, migrations: Sequence[Migration]) -> None:
        self.path = Path(path)
        self.migrations = _validated_migrations(migrations)

    def run(self) -> MigrationResult:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(
            connect_sqlite(self.path, isolation_level=None)
        ) as connection:
            backup_path: Path | None = None
            applied: list[int] = []
            while True:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    recorded = _recorded_migrations(connection)
                    _validate_recorded_migrations(recorded, self.migrations)
                    pending = tuple(
                        migration
                        for migration in self.migrations
                        if migration.version not in recorded
                    )
                    if not pending:
                        connection.commit()
                        break
                    migration = pending[0]
                    if not applied and _has_application_schema(connection):
                        backup_path = self._backup(connection, migration.version)
                    _create_history_table(connection)
                    migration.apply(connection)
                    connection.execute(
                        "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
                        (migration.version, migration.name),
                    )
                except Exception:
                    connection.rollback()
                    raise
                connection.commit()
                applied.append(migration.version)
        return MigrationResult(tuple(applied), backup_path)

    def _backup(self, source: sqlite3.Connection, version: int) -> Path:
        del source
        backup_path = _available_backup_path(self.path, version)
        with (
            closing(connect_sqlite(self.path)) as snapshot,
            closing(connect_sqlite(backup_path)) as destination,
        ):
            snapshot.backup(destination)
        return backup_path


def validate_sqlite_migrations(
    path: str | Path,
    migrations: Sequence[Migration],
) -> None:
    """Require a database to contain every configured migration exactly once."""

    database_path = Path(path)
    if not database_path.is_file():
        raise RuntimeError(
            f"database is not initialized; run the persistence bootstrap: {database_path}"
        )
    configured = _validated_migrations(migrations)
    with closing(connect_sqlite(database_path)) as connection:
        recorded = _recorded_migrations(connection)
        _validate_recorded_migrations(recorded, configured)
        pending = [
            migration.version
            for migration in configured
            if migration.version not in recorded
        ]
    if pending:
        raise RuntimeError(
            f"database has pending migrations {pending}; run the persistence bootstrap"
        )


def _validated_identifier(value: str, label: str) -> str:
    cleaned = value.strip()
    if not _SQLITE_IDENTIFIER.fullmatch(cleaned):
        raise ValueError(f"SQLite {label} name is invalid: {value!r}")
    return cleaned


def _validated_migrations(
    migrations: Sequence[Migration],
) -> tuple[Migration, ...]:
    ordered = tuple(sorted(migrations, key=lambda migration: migration.version))
    versions = [migration.version for migration in ordered]
    if any(version <= 0 for version in versions):
        raise ValueError("migration versions must be positive")
    if len(versions) != len(set(versions)):
        raise ValueError("migration versions must be unique")
    if any(not migration.name.strip() for migration in ordered):
        raise ValueError("migration names are required")
    return ordered


def _recorded_migrations(connection: sqlite3.Connection) -> dict[int, str]:
    if not sqlite_table_exists(connection, "schema_migrations"):
        return {}
    rows = connection.execute(
        "SELECT version, name FROM schema_migrations ORDER BY version"
    ).fetchall()
    return {int(row[0]): str(row[1]) for row in rows}


def _validate_recorded_migrations(
    recorded: dict[int, str],
    migrations: tuple[Migration, ...],
) -> None:
    configured = {migration.version: migration.name for migration in migrations}
    unknown = sorted(set(recorded) - set(configured))
    if unknown:
        raise RuntimeError(f"database contains unknown migrations: {unknown}")
    changed = [
        version
        for version, name in recorded.items()
        if configured[version] != name
    ]
    if changed:
        raise RuntimeError(f"database migration names do not match code: {changed}")


def _create_history_table(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


def _has_application_schema(connection: sqlite3.Connection) -> bool:
    row = connection.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'table'
          AND name NOT LIKE 'sqlite_%'
          AND name <> 'schema_migrations'
        LIMIT 1
        """
    ).fetchone()
    return row is not None


def _available_backup_path(database_path: Path, version: int) -> Path:
    base = database_path.with_name(
        f"{database_path.name}.pre-migration-v{version}.bak"
    )
    if not base.exists():
        return base
    suffix = 1
    while True:
        candidate = base.with_name(f"{base.name}.{suffix}")
        if not candidate.exists():
            return candidate
        suffix += 1
