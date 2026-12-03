"""Validated lifecycle boundary for the canonical runtime database."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from anki_builder_app.persistence.sqlite import (
    MigrationResult,
    SqliteIsolationLevel,
    SqliteMigrationRunner,
    connect_sqlite,
    validate_sqlite_migrations,
)

from .schema import USER_MIGRATIONS


@dataclass(frozen=True, slots=True)
class RuntimeDatabase:
    """Canonical database path and applied-migration state."""

    path: Path
    migration_result: MigrationResult

    @classmethod
    def open(cls, path: str | Path) -> RuntimeDatabase:
        """Open an already-migrated runtime database."""

        database_path = Path(path)
        validate_sqlite_migrations(database_path, USER_MIGRATIONS)
        return cls(database_path, MigrationResult((), None))

    @classmethod
    def initialize(cls, path: str | Path) -> RuntimeDatabase:
        """Apply pending migrations and open the runtime database."""

        database_path = Path(path)
        result = SqliteMigrationRunner(database_path, USER_MIGRATIONS).run()
        validate_sqlite_migrations(database_path, USER_MIGRATIONS)
        return cls(database_path, result)

    def connect(
        self,
        *,
        isolation_level: SqliteIsolationLevel | None = "",
    ) -> sqlite3.Connection:
        """Return one configured SQLite connection."""

        return connect_sqlite(self.path, isolation_level=isolation_level)
