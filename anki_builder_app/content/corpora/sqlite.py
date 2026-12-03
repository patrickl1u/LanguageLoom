"""SQLite connection policy for immutable published corpus databases."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def connect_immutable(
    path: Path, *, timeout_seconds: float = 30.0
) -> sqlite3.Connection:
    """Open a corpus database read-only without filesystem locking or journals."""

    return sqlite3.connect(
        f"{path.resolve().as_uri()}?mode=ro&immutable=1",
        uri=True,
        timeout=timeout_seconds,
    )


__all__ = ["connect_immutable"]
