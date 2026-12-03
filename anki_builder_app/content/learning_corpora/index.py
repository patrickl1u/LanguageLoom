"""Immutable manual-source index, with bounded reads and no runtime downloads."""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import closing
from dataclasses import asdict
import gzip
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from threading import Lock
import time

from anki_builder_app.content.examples.beginner import INITIAL_BEGINNER_POLICY, preliminary_score
from anki_builder_app.languages.chinese.script import to_simplified

from .models import LearningSentence, SOURCE_BY_ID

SCHEMA = "manual-learning-corpora-v1"
MAX_INDEX_BYTES = 256 * 1024 * 1024


def build_index(
    records: Iterable[LearningSentence], *, purpose: str, inputs: dict[str, str],
) -> bytes:
    """Return reproducible compressed SQLite bytes, preserving each source's terms."""
    if purpose not in {"bot", "research"}:
        raise ValueError("purpose must be bot or research")
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.executescript(
            "CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
            "CREATE TABLE originals (digest TEXT PRIMARY KEY, text TEXT NOT NULL);"
            "CREATE TABLE sentences (id INTEGER PRIMARY KEY, source TEXT, written TEXT, normalized TEXT, "
            "quality REAL, original_digest TEXT, record TEXT, UNIQUE(source, written));"
            "CREATE TABLE grams (gram TEXT, id INTEGER, PRIMARY KEY(gram, id)) WITHOUT ROWID;"
        )
        sources: set[str] = set()
        for record in records:
            source = SOURCE_BY_ID[record.source_id]
            if purpose == "bot" and not source.bot_distribution:
                raise ValueError(f"{source.source_id} is not cleared for bot distribution")
            normalized = to_simplified(record.text.strip())
            if not normalized:
                continue
            _defect, score = preliminary_score(record.text, record.translation, "", INITIAL_BEGINNER_POLICY)
            original_digest = hashlib.sha256(record.original.encode()).hexdigest()
            stored = asdict(record)
            del stored["original"]
            cursor = connection.execute(
                "INSERT OR IGNORE INTO sentences(source, written, normalized, quality, original_digest, record) VALUES (?,?,?,?,?,?)",
                (record.source_id, record.text.strip(), normalized, score, original_digest, json.dumps(stored, ensure_ascii=False, sort_keys=True)),
            )
            if not cursor.rowcount:
                continue
            sources.add(record.source_id)
            connection.execute("INSERT OR IGNORE INTO originals VALUES (?,?)", (original_digest, record.original))
            grams = set(re.findall(r"[\u3400-\u9fff]", normalized))
            grams.update(normalized[index:index + 2] for index in range(len(normalized) - 1))
            connection.executemany("INSERT INTO grams VALUES (?,?)", ((gram, cursor.lastrowid) for gram in sorted(grams)))
        metadata = {
            "schema": SCHEMA, "purpose": purpose, "sources": sorted(sources), "inputs": inputs,
            "counts": dict(connection.execute("SELECT source, count(*) FROM sentences GROUP BY source")),
            "source_policy": [asdict(SOURCE_BY_ID[source]) for source in sorted(sources)],
        }
        connection.execute("INSERT INTO metadata VALUES ('manifest', ?)", (json.dumps(metadata, sort_keys=True),))
        connection.commit()
        return gzip.compress(connection.serialize(), mtime=0)


class LearningCorpusIndex:
    """One application-owned read-only connection; serialized, deadline-bound access."""

    def __init__(self, payload: bytes, *, purpose: str) -> None:
        self.bundle_sha256 = hashlib.sha256(payload).hexdigest()
        self._connection = sqlite3.connect(":memory:", check_same_thread=False)
        self._lock = Lock()
        self._closed = False
        try:
            import io
            with gzip.GzipFile(fileobj=io.BytesIO(payload)) as stream:
                data = stream.read(MAX_INDEX_BYTES + 1)
            if len(data) > MAX_INDEX_BYTES:
                raise ValueError("learning index exceeds size limit")
            self._connection.deserialize(data)
            self._connection.execute("PRAGMA query_only=ON")
            row = self._connection.execute("SELECT value FROM metadata WHERE key='manifest'").fetchone()
            self.manifest = json.loads(row[0])
            if self.manifest["schema"] != SCHEMA or self.manifest["purpose"] != purpose:
                raise ValueError("learning corpus purpose/schema mismatch")
            self.source_ids = tuple(self.manifest["sources"])
            if any(source not in SOURCE_BY_ID for source in self.source_ids):
                raise ValueError("unknown learning corpus source")
            if purpose == "bot" and any(not SOURCE_BY_ID[source].bot_distribution for source in self.source_ids):
                raise ValueError("learning corpus is not cleared for bot distribution")
        except Exception:
            self._connection.close()
            raise

    @classmethod
    def from_directory(cls, resources: Path) -> LearningCorpusIndex:
        payload = resources.joinpath("sentences.sqlite3.gz").read_bytes()
        expected = json.loads(resources.joinpath("sentences.manifest.json").read_text(encoding="utf-8"))
        if hashlib.sha256(payload).hexdigest() != expected["sha256"]:
            raise ValueError("learning corpus bundle digest mismatch")
        index = cls(payload, purpose="bot")
        if index.manifest != expected["manifest"]:
            index.close()
            raise ValueError("learning corpus bundle manifest mismatch")
        return index

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._connection.close()
                self._closed = True

    def find_sentence(self, source_id: str, text: str, *, deadline_monotonic: float) -> LearningSentence:
        """Read an exact source-backed startup control, without scanning passages."""
        remaining = deadline_monotonic - time.monotonic()
        if remaining <= 0 or not self._lock.acquire(timeout=remaining):
            raise TimeoutError("learning corpus control deadline expired")
        try:
            if self._closed:
                raise ValueError("learning corpus index is closed")
            row = self._connection.execute(
                "SELECT s.record, o.text FROM sentences s JOIN originals o "
                "ON o.digest=s.original_digest WHERE s.source=? AND s.written=?",
                (source_id, text),
            ).fetchone()
            if row is None:
                raise ValueError(f"learning corpus control is missing source={source_id}")
            return LearningSentence(**json.loads(row[0]), original=row[1])
        finally:
            self._lock.release()

    def lookup(
        self, terms: tuple[str, ...], *, deadline_monotonic: float,
        prefer_low_levels: bool, per_source: int = 12,
        source_ids: frozenset[str] | None = None,
    ) -> tuple[LearningSentence, ...]:
        """Query only the selected sources; omitted selection retains all sources."""
        if source_ids is not None and any(source not in SOURCE_BY_ID for source in source_ids):
            return ()
        sources = tuple(source for source in self.source_ids if source_ids is None or source in source_ids)
        remaining = deadline_monotonic - time.monotonic()
        if not sources or remaining <= 0 or not terms or not self._lock.acquire(timeout=remaining):
            return ()
        try:
            if self._closed:
                return ()
            self._connection.set_progress_handler(lambda: int(time.monotonic() >= deadline_monotonic), 500)
            result: dict[tuple[str, str], LearningSentence] = {}
            for source in sources:
                pool: list[LearningSentence] = []
                for term in dict.fromkeys(to_simplified(term.strip()) for term in terms if term.strip()):
                    if time.monotonic() >= deadline_monotonic:
                        return tuple(result.values())
                    rows = self._connection.execute(
                        "SELECT s.record, o.text FROM grams g JOIN sentences s ON s.id=g.id "
                        "JOIN originals o ON o.digest=s.original_digest "
                        "WHERE g.gram=? AND s.source=? AND instr(s.normalized,?)>0 "
                        "ORDER BY CASE WHEN ? AND json_extract(s.record,'$.level') IN ('1','2','3') "
                        "THEN 0 ELSE 1 END, s.quality DESC, s.id LIMIT ?",
                        (term[:2], source, term, prefer_low_levels, min(24, max(1, per_source))),
                    )
                    pool.extend(LearningSentence(**json.loads(row[0]), original=row[1]) for row in rows)
                for record in pool[:per_source]:
                    # Dictionary-form checks must run before cross-script deduplication.
                    result.setdefault((source, record.text.strip()), record)
            return tuple(result.values())
        except sqlite3.OperationalError:
            # A deadline interruption yields the sources completed so far.
            return tuple(result.values())
        finally:
            try:
                if not self._closed:
                    self._connection.set_progress_handler(None, 0)
            finally:
                self._lock.release()


def sentence_identity(record: LearningSentence) -> str:
    value = f"{record.source_id}\0{record.ref}\0{record.text}".encode()
    return hashlib.sha256(value).hexdigest()[:20]
