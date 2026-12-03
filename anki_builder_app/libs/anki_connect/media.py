"""Anki 25.09.2 media filename and sync-size invariants."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable


MAX_MEDIA_FILENAME_BYTES = 120
MAX_SYNCABLE_MEDIA_BYTES = 100 * 1024 * 1024

_DISALLOWED_CHARACTERS = frozenset('[]<>:"/?*^\\|')
_WINDOWS_DEVICE_NAME_RE = re.compile(
    r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)",
    re.IGNORECASE,
)
_NONSYNCABLE_FILENAMES = frozenset({"thumbs.db", ".ds_store"})


def require_normalized_media_filename(value: object) -> str:
    """Return a syncable basename that Anki 25.09.2 preserves byte-for-byte."""

    if not isinstance(value, str):
        raise ValueError("media filename must be text")
    if (
        not value
        or len(value.encode("utf-8")) > MAX_MEDIA_FILENAME_BYTES
        or unicodedata.normalize("NFC", value) != value
        or any(_character_requires_anki_normalization(character) for character in value)
        or "\N{NO-BREAK SPACE}" in value
        or _WINDOWS_DEVICE_NAME_RE.match(value) is not None
        or value.endswith((" ", "."))
        or value.casefold() in _NONSYNCABLE_FILENAMES
    ):
        raise ValueError(f"unsafe or non-normalized Anki media filename: {value!r}")
    return value


def require_syncable_media_size(value: object) -> int:
    """Return a media size accepted by Anki media sync, or raise ValueError."""

    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not 1 <= value <= MAX_SYNCABLE_MEDIA_BYTES
    ):
        raise ValueError(
            "media content size must be between 1 byte and 100 MiB inclusive"
        )
    return value


def require_syncable_media_content(value: object) -> bytes:
    """Return immutable media bytes after enforcing Anki's sync-size limit."""

    if not isinstance(value, bytes):
        raise ValueError("media content must be bytes")
    require_syncable_media_size(len(value))
    return value


def require_no_casefold_media_collisions(
    values: Iterable[str],
) -> tuple[str, ...]:
    """Return normalized names, rejecting exact or casefold-equivalent duplicates."""

    names = tuple(require_normalized_media_filename(value) for value in values)
    seen: dict[str, str] = {}
    for name in names:
        key = name.casefold()
        previous = seen.get(key)
        if previous is not None:
            raise ValueError(
                "media filenames contain an exact or case-insensitive collision: "
                f"{previous!r}, {name!r}"
            )
        seen[key] = name
    return names


def _character_requires_anki_normalization(character: str) -> bool:
    return (
        character in _DISALLOWED_CHARACTERS
        or ord(character) <= 0x1F
        or ord(character) == 0x7F
        or unicodedata.category(character) == "Cn"
    )
