"""Repository-session boundary for Anki-backed deck workflows."""

from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Protocol

from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository


class AnkiNoteRepositorySessionFactory(Protocol):
    """Open a repository for one bounded Anki critical section."""

    def open(self) -> AbstractContextManager[AnkiNoteRepository]:
        """Return a context manager owning the repository's runtime lane."""


class ReadOnlyAnkiNoteRepositorySessionFactory(Protocol):
    """Open a profile-bound gateway session that rejects sync and card writes."""

    def open(self) -> AbstractContextManager[AnkiNoteRepository]:
        """Return a context manager owning one read-only runtime lane."""
