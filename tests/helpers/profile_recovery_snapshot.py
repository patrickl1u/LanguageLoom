"""Deterministic fixtures shared across test owners."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def _normalized_collection(
    path: Path,
    *,
    exact_parent: bool = True,
    version: int = 18,
) -> None:
    with sqlite3.connect(path) as connection:
        connection.create_collation(
            "unicase",
            lambda left, right: (left > right) - (left < right),
        )
        _base_schema(connection, decks="", models="", version=version)
        connection.execute(
            "CREATE TABLE decks ("
            "id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE unicase, "
            "common BLOB NOT NULL, kind BLOB NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE notetypes ("
            "id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE unicase, "
            "config BLOB NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE fields ("
            "ntid INTEGER NOT NULL, ord INTEGER NOT NULL, "
            "name TEXT NOT NULL COLLATE unicase, config BLOB NOT NULL, "
            "PRIMARY KEY (ntid, ord)) WITHOUT ROWID"
        )
        connection.execute(
            "CREATE TABLE templates ("
            "ntid INTEGER NOT NULL, ord INTEGER NOT NULL, "
            "name TEXT NOT NULL COLLATE unicase, config BLOB NOT NULL, "
            "PRIMARY KEY (ntid, ord)) WITHOUT ROWID"
        )
        connection.execute(
            "CREATE TABLE deck_config ("
            "id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE unicase, "
            "config BLOB NOT NULL)"
        )
        connection.executemany(
            "INSERT INTO decks (id, name, common, kind) VALUES (?, ?, ?, ?)",
            (
                (10, "Chinese" if exact_parent else "CHINESE", b"common", b"normal"),
                (11, "Chinese\x1fChild", b"common", b"normal"),
                (12, "Chinese Extended", b"common", b"normal"),
                (13, "CHINESE\x1fCase Child", b"common", b"normal"),
                (20, "Filtered", b"common", b"filtered"),
            ),
        )
        connection.executemany(
            "INSERT INTO notetypes (id, name, config) VALUES (?, ?, ?)",
            ((30, "Owned Model", b"owned-css"), (31, "Other Model", b"other-css")),
        )
        connection.executemany(
            "INSERT INTO fields (ntid, ord, name, config) VALUES (?, ?, ?, ?)",
            (
                (30, 0, "Expression", b"field-expression"),
                (30, 1, "Audio", b"field-audio"),
                (31, 0, "Front", b"field-front"),
            ),
        )
        connection.executemany(
            "INSERT INTO templates (ntid, ord, name, config) VALUES (?, ?, ?, ?)",
            (
                (30, 0, "Recognition", b"front={{Expression}};back={{Audio}}"),
                (31, 0, "Card 1", b"front={{Front}};back={{FrontSide}}"),
            ),
        )
        connection.execute(
            "INSERT INTO deck_config (id, name, config) VALUES (1, 'Default', ?)",
            (b"new-per-day=20",),
        )
        _inventory_rows(connection)


def _base_schema(
    connection: sqlite3.Connection,
    *,
    decks: str,
    models: str,
    dconf: str = "",
    version: int,
) -> None:
    connection.execute(
        "CREATE TABLE col ("
        "id INTEGER PRIMARY KEY, ver INTEGER NOT NULL, "
        "models TEXT NOT NULL, decks TEXT NOT NULL, dconf TEXT NOT NULL)"
    )
    connection.execute(
        "INSERT INTO col (id, ver, models, decks, dconf) VALUES (1, ?, ?, ?, ?)",
        (version, models, decks, dconf),
    )
    connection.execute(
        "CREATE TABLE notes ("
        "id INTEGER PRIMARY KEY, mid INTEGER NOT NULL, "
        "tags TEXT NOT NULL, flds TEXT NOT NULL)"
    )
    connection.execute(
        "CREATE TABLE cards ("
        "id INTEGER PRIMARY KEY, nid INTEGER NOT NULL, did INTEGER NOT NULL, "
        "ord INTEGER NOT NULL, type INTEGER NOT NULL, queue INTEGER NOT NULL, "
        "due INTEGER NOT NULL, ivl INTEGER NOT NULL, factor INTEGER NOT NULL, "
        "reps INTEGER NOT NULL, lapses INTEGER NOT NULL, left INTEGER NOT NULL, "
        "odue INTEGER NOT NULL, odid INTEGER NOT NULL, flags INTEGER NOT NULL, "
        "data TEXT NOT NULL)"
    )


def _inventory_rows(connection: sqlite3.Connection) -> None:
    connection.executemany(
        "INSERT INTO notes (id, mid, tags, flds) VALUES (?, ?, ?, ?)",
        (
            (1, 30, " recovered ", "one\x1f[sound:one.mp3]"),
            (2, 30, " tagged recovered ", "two\x1f[sound:two.mp3]"),
            (3, 30, "", "three\x1f"),
        ),
    )
    connection.executemany(
        "INSERT INTO cards ("
        "id, nid, did, ord, type, queue, due, ivl, factor, reps, lapses, "
        "left, odue, odid, flags, data) "
        "VALUES (?, ?, ?, 0, 2, ?, ?, 14, 2500, 12, 1, 0, 0, ?, 0, '')",
        (
            (101, 1, 10, 2, 7, 0),
            (102, 1, 11, -1, 8, 0),
            (103, 2, 12, 2, 9, 0),
            (104, 2, 20, 2, 10, 0),
            (105, 3, 20, 2, 11, 11),
            (106, 3, 13, 0, 12, 0),
        ),
    )
