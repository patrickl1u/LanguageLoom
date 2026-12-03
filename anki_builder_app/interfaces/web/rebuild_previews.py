"""Session-bound storage for web rebuild previews awaiting confirmation."""

from __future__ import annotations

import logging
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from threading import RLock
from typing import Callable

from anki_builder_app.deck_content.workflows.rebuild import RebuildPreview

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class WebRebuildPreviewReference:
    """One generated preview owned by an exact browser and target context."""

    session_id: str
    profile_id: str
    deck_name: str
    note_id: int
    note_revision: str
    preview: RebuildPreview
    discard_preview: Callable[[RebuildPreview], None] = field(
        repr=False,
        compare=False,
    )


@dataclass(frozen=True)
class _PreviewEntry:
    reference: WebRebuildPreviewReference
    created_at: float


class WebRebuildPreviewRepository:
    """Store bounded rebuild previews behind opaque, single-use tokens."""

    def __init__(
        self,
        *,
        max_entries: int = 128,
        max_age_seconds: float = 1800,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be positive")
        if max_age_seconds <= 0:
            raise ValueError("max_age_seconds must be positive")
        self._max_entries = max_entries
        self._max_age_seconds = max_age_seconds
        self._clock = clock
        self._entries: OrderedDict[str, _PreviewEntry] = OrderedDict()
        self._lock = RLock()

    def register(
        self,
        *,
        session_id: str,
        profile_id: str,
        deck_name: str,
        note_id: int,
        note_revision: str,
        preview: RebuildPreview,
        discard_preview: Callable[[RebuildPreview], None],
    ) -> str:
        """Store a preview, replacing an older preview for the same note context."""

        reference = WebRebuildPreviewReference(
            session_id=_required(session_id, "session id"),
            profile_id=_required(profile_id, "profile id"),
            deck_name=_required(deck_name, "deck name"),
            note_id=_positive_note_id(note_id),
            note_revision=_required(note_revision, "note revision"),
            preview=preview,
            discard_preview=discard_preview,
        )
        discarded: list[WebRebuildPreviewReference] = []
        with self._lock:
            discarded.extend(self._prune(self._clock()))
            for token, entry in list(self._entries.items()):
                if _same_owner(entry.reference, reference):
                    discarded.append(self._entries.pop(token).reference)
            while len(self._entries) >= self._max_entries:
                _token, entry = self._entries.popitem(last=False)
                discarded.append(entry.reference)
            token = secrets.token_urlsafe(24)
            while token in self._entries:
                token = secrets.token_urlsafe(24)
            self._entries[token] = _PreviewEntry(reference, self._clock())
        _discard_references(discarded)
        return token

    def resolve(
        self,
        token: str,
        *,
        session_id: str,
        profile_id: str,
        deck_name: str,
        note_id: int,
    ) -> WebRebuildPreviewReference | None:
        """Return a current preview only to its exact browser and note context."""

        discarded: list[WebRebuildPreviewReference]
        with self._lock:
            discarded = self._prune(self._clock())
            entry = self._entries.get(token)
            reference = entry.reference if entry is not None else None
            if reference is not None and not _matches(
                reference,
                session_id=session_id,
                profile_id=profile_id,
                deck_name=deck_name,
                note_id=note_id,
            ):
                reference = None
        _discard_references(discarded)
        return reference

    def consume(
        self,
        token: str,
        *,
        session_id: str,
        profile_id: str,
        deck_name: str,
        note_id: int,
    ) -> WebRebuildPreviewReference | None:
        """Atomically remove and return one owned preview for save or discard."""

        discarded: list[WebRebuildPreviewReference]
        with self._lock:
            discarded = self._prune(self._clock())
            entry = self._entries.get(token)
            reference = entry.reference if entry is not None else None
            if reference is None or not _matches(
                reference,
                session_id=session_id,
                profile_id=profile_id,
                deck_name=deck_name,
                note_id=note_id,
            ):
                reference = None
            else:
                self._entries.pop(token)
        _discard_references(discarded)
        return reference

    def close(self) -> None:
        """Discard every preview still owned by this process."""

        with self._lock:
            discarded = [entry.reference for entry in self._entries.values()]
            self._entries.clear()
        _discard_references(discarded)

    def _prune(self, now: float) -> list[WebRebuildPreviewReference]:
        oldest_allowed = now - self._max_age_seconds
        removed: list[WebRebuildPreviewReference] = []
        while self._entries:
            _token, entry = next(iter(self._entries.items()))
            if entry.created_at >= oldest_allowed:
                break
            _token, entry = self._entries.popitem(last=False)
            removed.append(entry.reference)
        return removed


def _required(value: str, label: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{label} is required")
    return cleaned


def _positive_note_id(note_id: int) -> int:
    if note_id <= 0:
        raise ValueError("note id must be positive")
    return note_id


def _same_owner(
    left: WebRebuildPreviewReference,
    right: WebRebuildPreviewReference,
) -> bool:
    return (
        left.session_id,
        left.profile_id,
        left.deck_name,
        left.note_id,
    ) == (
        right.session_id,
        right.profile_id,
        right.deck_name,
        right.note_id,
    )


def _matches(
    reference: WebRebuildPreviewReference,
    *,
    session_id: str,
    profile_id: str,
    deck_name: str,
    note_id: int,
) -> bool:
    return (
        reference.session_id == session_id.strip()
        and reference.profile_id == profile_id.strip()
        and reference.deck_name == deck_name.strip()
        and reference.note_id == note_id
    )


def _discard_references(references: list[WebRebuildPreviewReference]) -> None:
    for reference in references:
        try:
            reference.discard_preview(reference.preview)
        except Exception:
            logger.exception(
                "web rebuild preview cleanup failed profile_id=%s note_id=%s",
                reference.profile_id,
                reference.note_id,
            )
