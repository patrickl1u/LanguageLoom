"""Exact contextual Japanese reading alignment from an immutable offline index."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Protocol


@dataclass(frozen=True)
class FuriganaSegment:
    text: str
    kana: str = ""


class FuriganaAlignment(Protocol):
    def segments(self, text: str, reading: str) -> tuple[FuriganaSegment, ...]: ...


def normalize_kana(value: str) -> str:
    return "".join(chr(ord(char) - 0x60) if "ァ" <= char <= "ヶ" else char for char in value)


def validated_segments(text: str, reading: str, values: object) -> tuple[FuriganaSegment, ...]:
    """Reject alignment which does not account for the entire word and reading."""
    if not isinstance(values, list) or not values:
        return ()
    result = []
    for value in values:
        if not isinstance(value, dict):
            return ()
        base, kana = value.get("ruby"), value.get("rt", "")
        if not isinstance(base, str) or not base or not isinstance(kana, str):
            return ()
        result.append(FuriganaSegment(base, normalize_kana(kana)))
    if "".join(part.text for part in result) != text:
        return ()
    if normalize_kana("".join(part.kana or part.text for part in result)) != normalize_kana(reading):
        return ()
    return tuple(result)


class IndexedFuriganaAlignment:
    """Read-only, thread-independent queries; index failure is a reading fallback."""

    def __init__(self, path: Path, expected_sha256: str) -> None:
        self._path = path
        try:
            self._verified = hashlib.sha256(path.read_bytes()).hexdigest() == expected_sha256
        except OSError:
            self._verified = False

    def segments(self, text: str, reading: str) -> tuple[FuriganaSegment, ...]:
        if not self._verified:
            return ()
        try:
            with closing(sqlite3.connect(self._path.as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
                row = connection.execute(
                    "SELECT segments FROM alignment WHERE text = ? AND reading = ?",
                    (text, normalize_kana(reading)),
                ).fetchone()
            return validated_segments(text, reading, json.loads(row[0])) if row else ()
        except (OSError, sqlite3.Error, ValueError, TypeError):
            return ()
