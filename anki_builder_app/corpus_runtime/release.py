"""Fast activation checks for an immutable published corpus release."""

from __future__ import annotations

import hashlib
import json
import threading
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

from anki_builder_app.content.corpora.release_contract import (
    ACTIVE_CORPUS_FILES,
    MANIFEST_FILENAME,
    MANIFEST_FORMAT_VERSION,
)
from anki_builder_app.content.corpora.sqlite import connect_immutable


class CorpusReleaseUnavailableError(RuntimeError):
    """Raised when no valid immutable corpus release is active."""


@dataclass(frozen=True, slots=True)
class CorpusReleaseSnapshot:
    """Current release metadata exposed by health and query services."""

    available: bool
    release_id: str = ""
    created_at: str = ""
    total_bytes: int = 0
    files: tuple[str, ...] = ()
    error: str = ""


@dataclass(frozen=True, slots=True)
class CorpusReleaseActivation:
    """One lock-consistent release snapshot and its verified file paths."""

    snapshot: CorpusReleaseSnapshot
    paths: Mapping[str, Path]

    def __post_init__(self) -> None:
        object.__setattr__(self, "paths", MappingProxyType(dict(self.paths)))


class CorpusReleaseCatalog:
    """Activate an atomically published release without rehashing 150 GiB."""

    def __init__(self, release_dir: Path) -> None:
        self.release_dir = release_dir
        self._lock = threading.Lock()
        self._manifest_identity: tuple[int, int, int] | None = None
        self._snapshot = CorpusReleaseSnapshot(
            available=False, error="corpus release is not installed"
        )

    def snapshot(self) -> CorpusReleaseSnapshot:
        """Return current metadata, reloading when the manifest changes."""

        with self._lock:
            self._refresh_locked()
            return self._snapshot

    def paths(self) -> dict[str, Path]:
        """Return verified active paths or raise when no release is available."""

        return dict(self.activate().paths)

    def activate(self) -> CorpusReleaseActivation:
        """Return one verified release identity and path set under the catalog lock."""

        with self._lock:
            self._refresh_locked()
            snapshot = self._snapshot
            if not snapshot.available:
                raise CorpusReleaseUnavailableError(snapshot.error)
            return CorpusReleaseActivation(
                snapshot=snapshot,
                paths={name: self.release_dir / name for name in snapshot.files},
            )

    def _refresh_locked(self) -> None:
        manifest_path = self.release_dir / MANIFEST_FILENAME
        try:
            stat = manifest_path.stat()
        except FileNotFoundError:
            self._manifest_identity = None
            self._snapshot = CorpusReleaseSnapshot(
                available=False,
                error=f"corpus manifest not found: {manifest_path}",
            )
            return
        identity = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
        if identity == self._manifest_identity:
            return
        try:
            self._snapshot = _load_snapshot(self.release_dir, manifest_path)
        except Exception as exc:
            self._snapshot = CorpusReleaseSnapshot(
                available=False,
                error=f"corpus release validation failed: {exc}",
            )
        self._manifest_identity = identity


def _load_snapshot(release_dir: Path, manifest_path: Path) -> CorpusReleaseSnapshot:
    raw_manifest = manifest_path.read_bytes()
    document = json.loads(raw_manifest)
    if not isinstance(document, dict):
        raise ValueError("manifest must be a JSON object")
    if document.get("format_version") != MANIFEST_FORMAT_VERSION:
        raise ValueError("manifest version is unsupported")
    entries = document.get("files")
    if not isinstance(entries, list):
        raise ValueError("manifest files must be a list")
    names = [entry.get("name") for entry in entries if isinstance(entry, dict)]
    if names != sorted(ACTIVE_CORPUS_FILES):
        raise ValueError("manifest does not contain the exact active file set")

    total_bytes = 0
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("manifest file entry must be an object")
        name = str(entry["name"])
        path = release_dir / name
        initial_stat = path.stat()
        expected_bytes = entry.get("bytes")
        if expected_bytes != initial_stat.st_size:
            raise ValueError(f"corpus file size does not match manifest: {name}")
        _verify_schema(path, name, entry.get("required_schema"))
        final_stat = path.stat()
        if (
            initial_stat.st_ino,
            initial_stat.st_size,
            initial_stat.st_mtime_ns,
        ) != (
            final_stat.st_ino,
            final_stat.st_size,
            final_stat.st_mtime_ns,
        ):
            raise RuntimeError(f"corpus file changed during activation: {name}")
        total_bytes += final_stat.st_size
    if document.get("total_bytes") != total_bytes:
        raise ValueError("corpus release total size does not match manifest")

    return CorpusReleaseSnapshot(
        available=True,
        release_id=hashlib.sha256(raw_manifest).hexdigest(),
        created_at=str(document.get("created_at") or ""),
        total_bytes=total_bytes,
        files=tuple(str(name) for name in names),
    )


def _verify_schema(path: Path, name: str, manifest_schema: Any) -> None:
    expected = ACTIVE_CORPUS_FILES[name]
    if not isinstance(manifest_schema, dict):
        raise ValueError(f"corpus manifest schema is invalid: {name}")
    with closing(connect_immutable(path)) as connection:
        for table, required_columns in expected.items():
            manifest_columns = manifest_schema.get(table)
            if not isinstance(manifest_columns, list) or any(
                column not in manifest_columns for column in required_columns
            ):
                raise ValueError(
                    f"corpus manifest schema does not satisfy {name}:{table}"
                )
            actual_columns = [
                str(row[1])
                for row in connection.execute(f'PRAGMA table_info("{table}")')
            ]
            missing = [
                column for column in required_columns if column not in actual_columns
            ]
            if missing:
                raise ValueError(
                    f"corpus file {name} is missing required columns in {table}: "
                    + ", ".join(missing)
                )


__all__ = [
    "CorpusReleaseActivation",
    "CorpusReleaseCatalog",
    "CorpusReleaseSnapshot",
    "CorpusReleaseUnavailableError",
]
