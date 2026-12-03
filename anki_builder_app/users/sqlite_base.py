"""Shared connection ownership for canonical SQLite repositories."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from collections.abc import Iterator

from .database import RuntimeDatabase


class SqliteRepository:
    """Base for adapters using either owned or unit-of-work connections."""

    def __init__(
        self,
        database: RuntimeDatabase,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        self.database = database
        self.path = database.path
        self._transaction_connection = connection

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        if self._transaction_connection is not None:
            yield self._transaction_connection
            return
        connection = self.database.connect()
        try:
            yield connection
        finally:
            connection.close()

    def commit(self, connection: sqlite3.Connection) -> None:
        if self._transaction_connection is None:
            connection.commit()
