"""SQLite cache for prepared practice reading passages."""

from __future__ import annotations

import hashlib
import html
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from anki_builder_app.persistence.sqlite import (
    connect_sqlite,
    ensure_sqlite_column,
)
from anki_builder_app.practice.domain.models import PracticeCard, PracticePassage, PassageDraft


READY = "ready"
USED = "used"
REJECTED = "rejected"
MAX_CACHED_PASSAGE_SENTENCES = 5


class PracticePassageCache:
    """Persist and retrieve prepared reading/audio passages."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def initialize(self) -> None:
        """Create passage cache tables when missing."""
        with closing(connect_sqlite(self.path)) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS practice_passages (
                    id INTEGER PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    used_at TEXT,
                    user_id TEXT NOT NULL,
                    note_id INTEGER NOT NULL,
                    word TEXT NOT NULL,
                    pos TEXT NOT NULL,
                    definition_hash TEXT NOT NULL,
                    source TEXT NOT NULL,
                    ref TEXT NOT NULL,
                    passage TEXT NOT NULL,
                    anchor_sentence TEXT NOT NULL,
                    questions_json TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL
                )
                """
            )
            ensure_sqlite_column(
                connection,
                "practice_passages",
                "questions_json",
                "TEXT NOT NULL DEFAULT ''",
            )
            connection.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_practice_passages_unique
                ON practice_passages(user_id, note_id, source, ref)
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_practice_passages_ready
                ON practice_passages(user_id, note_id, status, id)
                """
            )
            connection.commit()

    def insert_ready(self, draft: PassageDraft) -> bool:
        """Store a ready passage candidate, returning whether it was inserted."""
        with closing(connect_sqlite(self.path)) as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO practice_passages (
                    created_at, used_at, user_id, note_id, word, pos, definition_hash,
                    source, ref, passage, anchor_sentence, questions_json, status
                )
                VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _utc_now_iso(),
                    str(draft.user_id),
                    draft.card.note_id,
                    draft.card.simplified or draft.card.traditional,
                    draft.card.pos,
                    definition_hash(draft.card.definition_text),
                    draft.source,
                    draft.ref,
                    _clean_cached_text(draft.passage),
                    _clean_cached_text(draft.anchor_sentence),
                    draft.questions_json,
                    READY,
                ),
            )
            connection.commit()
            return cursor.rowcount > 0

    def update_questions(self, user_id: int, note_id: int, source: str, ref: str, questions_json: str) -> bool:
        """Attach prefetched questions to an existing ready passage."""
        if not questions_json.strip():
            return False
        with closing(connect_sqlite(self.path)) as connection:
            cursor = connection.execute(
                """
                UPDATE practice_passages
                SET questions_json = ?
                WHERE user_id = ?
                  AND note_id = ?
                  AND source = ?
                  AND ref = ?
                  AND status = ?
                  AND COALESCE(questions_json, '') = ''
                """,
                (questions_json, str(user_id), note_id, source, ref, READY),
            )
            connection.commit()
            return cursor.rowcount > 0

    def next_ready_for_cards(self, user_id: int, cards: tuple[PracticeCard, ...]) -> PracticePassage | None:
        """Return the oldest ready passage for any selected card."""
        note_ids = [card.note_id for card in cards]
        if not note_ids:
            return None
        placeholders = ", ".join("?" for _ in note_ids)
        with closing(connect_sqlite(self.path)) as connection:
            cursor = connection.execute(
                f"""
                SELECT id, user_id, note_id, word, pos, definition_hash, source, ref,
                       passage, anchor_sentence, questions_json, status, created_at, COALESCE(used_at, '')
                FROM practice_passages
                WHERE user_id = ?
                  AND status = ?
                  AND note_id IN ({placeholders})
                ORDER BY id ASC
                LIMIT 1
                """,
                (str(user_id), READY, *note_ids),
            )
            row = cursor.fetchone()
        return _passage_from_row(row) if row else None

    def mark_used(self, passage_id: int) -> None:
        """Mark a cached passage as used."""
        with closing(connect_sqlite(self.path)) as connection:
            connection.execute(
                """
                UPDATE practice_passages
                SET status = ?, used_at = ?
                WHERE id = ?
                """,
                (USED, _utc_now_iso(), passage_id),
            )
            connection.commit()

    def ready_count_for_user(self, user_id: int) -> int:
        """Return how many ready passages are cached for a user."""
        with closing(connect_sqlite(self.path)) as connection:
            cursor = connection.execute(
                """
                SELECT COUNT(*)
                FROM practice_passages
                WHERE user_id = ? AND status = ?
                """,
                (str(user_id), READY),
            )
            return int(cursor.fetchone()[0])

def definition_hash(definition: str) -> str:
    """Return a stable short hash for a card definition."""
    return hashlib.sha1(definition.strip().encode("utf-8")).hexdigest()[:16]


def _passage_from_row(row: tuple) -> PracticePassage:
    return PracticePassage(
        id=int(row[0]),
        user_id=int(row[1]),
        note_id=int(row[2]),
        word=str(row[3]),
        pos=str(row[4]),
        definition_hash=str(row[5]),
        source=str(row[6]),
        ref=str(row[7]),
        passage=_clean_cached_text(str(row[8])),
        anchor_sentence=_clean_cached_text(str(row[9])),
        questions_json=str(row[10] or ""),
        status=str(row[11]),
        created_at=str(row[12]),
        used_at=str(row[13]),
    )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean_cached_text(value: str) -> str:
    cleaned = html.unescape(value).strip()
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if len(lines) <= MAX_CACHED_PASSAGE_SENTENCES:
        return "\n".join(lines) if lines else cleaned
    return "\n".join(lines[:MAX_CACHED_PASSAGE_SENTENCES])
