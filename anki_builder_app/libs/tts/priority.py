"""Explicit admission policy for foreground and opportunistic TTS work."""

from enum import StrEnum


class TtsPriority(StrEnum):
    INTERACTIVE = "interactive"
    BACKGROUND = "background"


class TtsBusyError(RuntimeError):
    """No background synthesis was admitted; the caller may defer this item."""
