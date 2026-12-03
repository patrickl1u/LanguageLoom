"""Atomic publication helpers for non-JSON application files."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def write_bytes_atomic(path: str | Path, value: bytes) -> None:
    """Flush and atomically replace one file with the supplied bytes."""

    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as file_obj:
            file_obj.write(value)
            file_obj.flush()
            os.fsync(file_obj.fileno())
        os.replace(temporary_path, destination)
    except BaseException:
        try:
            os.close(descriptor)
        except OSError:
            pass
        temporary_path.unlink(missing_ok=True)
        raise


def write_text_atomic(
    path: str | Path,
    value: str,
    *,
    encoding: str = "utf-8",
) -> None:
    """Encode and atomically replace one text file."""

    write_bytes_atomic(path, value.encode(encoding))
