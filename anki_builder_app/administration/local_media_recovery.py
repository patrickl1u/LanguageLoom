"""Manifest-bound, additive-only recovery of local Anki media files."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
from collections.abc import Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Literal, Protocol

from anki_builder_app.administration.errors import (
    AdministrationBusyError,
    AdministrationConflictError,
    AdministrationValidationError,
)
from anki_builder_app.administration.study_target_clone_data import (
    extract_local_media_references,
)
from anki_builder_app.libs.anki_connect.media import (
    MAX_SYNCABLE_MEDIA_BYTES,
    require_no_casefold_media_collisions,
    require_normalized_media_filename,
    require_syncable_media_size,
)


MANIFEST_SCHEMA_VERSION = 2
SOURCE_INVENTORY_SCHEMA_VERSION = 1
RECEIPT_SCHEMA_VERSION = 2
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_SHA1_RE = re.compile(r"[0-9a-f]{40}\Z")
_PROVENANCE_KIND_RE = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
_COLLECTION_FILENAME = "collection.anki2"
_MEDIA_DIRECTORY_NAME = "collection.media"
_MEDIA_DATABASE_NAME = "collection.media.db2"
_TRASH_DIRECTORY_NAME = "media.trash"
_RECOVERY_STAGING_DIRECTORY_NAME = ".anki-builder-media-recovery-staging"
_OPERATION_LOCK_FILENAME = ".anki-builder-media-operation.lock"
_EVIDENCE_SCHEMA_VERSION = 1
_MAX_SQLITE_FILE_BYTES = 2 * 1024 * 1024 * 1024
_MAX_SYNCABLE_MEDIA_FILE_BYTES = MAX_SYNCABLE_MEDIA_BYTES
_IGNORED_MEDIA_FILENAMES = frozenset({".ds_store", "thumbs.db"})

_COLLECTION_SCHEMAS: dict[str, tuple[tuple[str, str, int, int], ...]] = {
    "col": (
        ("id", "INTEGER", 0, 1),
        ("crt", "INTEGER", 1, 0),
        ("mod", "INTEGER", 1, 0),
        ("scm", "INTEGER", 1, 0),
        ("ver", "INTEGER", 1, 0),
        ("dty", "INTEGER", 1, 0),
        ("usn", "INTEGER", 1, 0),
        ("ls", "INTEGER", 1, 0),
        ("conf", "TEXT", 1, 0),
        ("models", "TEXT", 1, 0),
        ("decks", "TEXT", 1, 0),
        ("dconf", "TEXT", 1, 0),
        ("tags", "TEXT", 1, 0),
    ),
    "notes": (
        ("id", "INTEGER", 0, 1),
        ("guid", "TEXT", 1, 0),
        ("mid", "INTEGER", 1, 0),
        ("mod", "INTEGER", 1, 0),
        ("usn", "INTEGER", 1, 0),
        ("tags", "TEXT", 1, 0),
        ("flds", "TEXT", 1, 0),
        ("sfld", "INTEGER", 1, 0),
        ("csum", "INTEGER", 1, 0),
        ("flags", "INTEGER", 1, 0),
        ("data", "TEXT", 1, 0),
    ),
    "cards": (
        ("id", "INTEGER", 0, 1),
        ("nid", "INTEGER", 1, 0),
        ("did", "INTEGER", 1, 0),
        ("ord", "INTEGER", 1, 0),
        ("mod", "INTEGER", 1, 0),
        ("usn", "INTEGER", 1, 0),
        ("type", "INTEGER", 1, 0),
        ("queue", "INTEGER", 1, 0),
        ("due", "INTEGER", 1, 0),
        ("ivl", "INTEGER", 1, 0),
        ("factor", "INTEGER", 1, 0),
        ("reps", "INTEGER", 1, 0),
        ("lapses", "INTEGER", 1, 0),
        ("left", "INTEGER", 1, 0),
        ("odue", "INTEGER", 1, 0),
        ("odid", "INTEGER", 1, 0),
        ("flags", "INTEGER", 1, 0),
        ("data", "TEXT", 1, 0),
    ),
    "revlog": (
        ("id", "INTEGER", 0, 1),
        ("cid", "INTEGER", 1, 0),
        ("usn", "INTEGER", 1, 0),
        ("ease", "INTEGER", 1, 0),
        ("ivl", "INTEGER", 1, 0),
        ("lastIvl", "INTEGER", 1, 0),
        ("factor", "INTEGER", 1, 0),
        ("time", "INTEGER", 1, 0),
        ("type", "INTEGER", 1, 0),
    ),
}

AuditStage = Literal["pre-sync", "post-sync"]


@dataclass(frozen=True, slots=True)
class LocalAnkiProfilePaths:
    """Explicit filesystem boundary for one desktop Anki profile."""

    profile_dir: Path
    collection_path: Path
    media_dir: Path
    trash_dir: Path
    media_database_path: Path

    @classmethod
    def from_profile_dir(cls, profile_dir: Path) -> LocalAnkiProfilePaths:
        profile = _safe_directory(profile_dir, label="Anki profile")
        return cls(
            profile_dir=profile,
            collection_path=profile / _COLLECTION_FILENAME,
            media_dir=profile / _MEDIA_DIRECTORY_NAME,
            trash_dir=profile / _TRASH_DIRECTORY_NAME,
            media_database_path=profile / _MEDIA_DATABASE_NAME,
        )


@dataclass(frozen=True, slots=True)
class MediaSourceProvenance:
    """Caller-supplied evidence describing why source bytes are trusted."""

    kind: str
    label: str
    container_sha256: str | None = None

    def payload(self) -> dict[str, object]:
        return {
            "container_sha256": self.container_sha256,
            "kind": self.kind,
            "label": self.label,
        }


@dataclass(frozen=True, slots=True)
class LocalMediaRecoverySource:
    """Expected bytes and provenance for one missing media filename."""

    filename: str
    source_path: Path
    size: int
    sha256: str
    provenance: tuple[MediaSourceProvenance, ...]


@dataclass(frozen=True, slots=True)
class CollectionMediaIdentity:
    """Full collection content identity claimed unchanged by recovery audits."""

    profile_name: str
    collection_created_at: int
    collection_schema_version: int
    collection_metadata_sha256: str
    note_count: int
    note_ids_sha256: str
    note_content_sha256: str
    card_count: int
    card_state_sha256: str
    review_count: int
    review_history_sha256: str
    referenced_media_count: int
    referenced_media_sha256: str
    reference_occurrences_sha256: str

    def payload(self) -> dict[str, object]:
        return {
            "collection_created_at": self.collection_created_at,
            "collection_metadata_sha256": self.collection_metadata_sha256,
            "collection_schema_version": self.collection_schema_version,
            "card_count": self.card_count,
            "card_state_sha256": self.card_state_sha256,
            "note_count": self.note_count,
            "note_content_sha256": self.note_content_sha256,
            "note_ids_sha256": self.note_ids_sha256,
            "profile_name": self.profile_name,
            "reference_occurrences_sha256": self.reference_occurrences_sha256,
            "referenced_media_count": self.referenced_media_count,
            "referenced_media_sha256": self.referenced_media_sha256,
            "review_count": self.review_count,
            "review_history_sha256": self.review_history_sha256,
        }


@dataclass(frozen=True, slots=True)
class LocalMediaBaseline:
    """Exact local filesystem and media-database state used by one attempt."""

    live_file_count: int
    live_filenames_sha256: str
    trash_file_count: int
    trash_filenames_sha256: str
    media_row_count: int
    media_rows_sha256: str
    media_dir_mod: int
    media_last_usn: int

    def payload(self) -> dict[str, object]:
        return {
            "live_file_count": self.live_file_count,
            "live_filenames_sha256": self.live_filenames_sha256,
            "media_dir_mod": self.media_dir_mod,
            "media_last_usn": self.media_last_usn,
            "media_row_count": self.media_row_count,
            "media_rows_sha256": self.media_rows_sha256,
            "trash_file_count": self.trash_file_count,
            "trash_filenames_sha256": self.trash_filenames_sha256,
        }


@dataclass(frozen=True, slots=True)
class LocalMediaRecoveryEntry:
    """One exact file authorized by a recovery manifest."""

    filename: str
    source_path: str
    size: int
    sha1: str
    sha256: str
    provenance: tuple[MediaSourceProvenance, ...]

    def payload(self) -> dict[str, object]:
        return {
            "filename": self.filename,
            "provenance": [value.payload() for value in self.provenance],
            "sha1": self.sha1,
            "sha256": self.sha256,
            "size": self.size,
            "source_path": self.source_path,
        }


@dataclass(frozen=True, slots=True)
class LocalMediaRecoveryManifest:
    """Hash-bound plan for a retryable additive media restoration."""

    profile_dir: str
    collection_identity: CollectionMediaIdentity
    baseline: LocalMediaBaseline
    entries: tuple[LocalMediaRecoveryEntry, ...]
    manifest_sha256: str
    schema_version: int = MANIFEST_SCHEMA_VERSION

    @property
    def confirmation_token(self) -> str:
        return f"RESTORE-ANKI-MEDIA-{self.manifest_sha256}"

    def payload(self, *, include_digest: bool = True) -> dict[str, object]:
        payload: dict[str, object] = {
            "baseline": self.baseline.payload(),
            "collection_identity": self.collection_identity.payload(),
            "entries": [entry.payload() for entry in self.entries],
            "profile_dir": self.profile_dir,
            "schema_version": self.schema_version,
        }
        if include_digest:
            payload["manifest_sha256"] = self.manifest_sha256
        return payload


@dataclass(frozen=True, slots=True)
class LocalMediaRecoveryReceipt:
    """Content-free, hash-bound result for a restore or sync-state audit."""

    operation: str
    status: str
    manifest_sha256: str
    collection_identity_sha256: str
    files_sha256: str
    entry_count: int
    restored_count: int
    already_present_count: int
    predicted_additions: tuple[str, ...]
    observed_dirty_additions: tuple[str, ...]
    observed_dirty_deletions: tuple[str, ...]
    receipt_sha256: str
    schema_version: int = RECEIPT_SCHEMA_VERSION

    def payload(self, *, include_digest: bool = True) -> dict[str, object]:
        payload: dict[str, object] = {
            "already_present_count": self.already_present_count,
            "collection_identity_sha256": self.collection_identity_sha256,
            "entry_count": self.entry_count,
            "files_sha256": self.files_sha256,
            "manifest_sha256": self.manifest_sha256,
            "observed_dirty_additions": list(self.observed_dirty_additions),
            "observed_dirty_deletions": list(self.observed_dirty_deletions),
            "operation": self.operation,
            "predicted_additions": list(self.predicted_additions),
            "restored_count": self.restored_count,
            "schema_version": self.schema_version,
            "status": self.status,
        }
        if include_digest:
            payload["receipt_sha256"] = self.receipt_sha256
        return payload


class AnkiProcessProbe(Protocol):
    """Port that proves whether desktop Anki is currently running."""

    def is_running(self) -> bool: ...


class AnkiProfileAccessGuard(Protocol):
    """Port that excludes desktop Anki while staged files become live."""

    def hold(
        self,
        paths: LocalAnkiProfilePaths,
    ) -> AbstractContextManager[None]: ...


class AnkiProfileOperationLock(Protocol):
    """Port that serializes recovery and publication for one profile."""

    def hold(self, profile_dir: Path) -> AbstractContextManager[None]: ...


class LocalMediaRecoveryEvidence(Protocol):
    """Durable evidence boundary reserved before any profile mutation."""

    def reserve(self, manifest: LocalMediaRecoveryManifest) -> None: ...

    def finalize_success(self, receipt: LocalMediaRecoveryReceipt) -> None: ...

    def finalize_failure(
        self,
        manifest: LocalMediaRecoveryManifest,
        *,
        error_type: str,
    ) -> None: ...


class FilesystemLocalMediaRecoveryEvidence:
    """Hash-bound intent and receipt journal stored outside the Anki profile."""

    def __init__(self, path: Path, *, forbidden_root: Path) -> None:
        if not path.is_absolute():
            raise AdministrationValidationError("evidence path must be absolute")
        self._path = path.absolute()
        self._forbidden_root = forbidden_root.absolute()
        self._manifest_sha256: str | None = None
        self._manifest: LocalMediaRecoveryManifest | None = None

    def reserve(self, manifest: LocalMediaRecoveryManifest) -> None:
        self._validate_destination()
        payload = self._intent_payload(
            manifest,
            state="pending",
            error_type=None,
        )
        encoded = _canonical_json_line(payload)
        try:
            descriptor = os.open(
                self._path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
        except FileExistsError as exc:
            raise AdministrationConflictError(
                "evidence destination already exists; every recovery retry "
                "requires a new receipt path"
            ) from exc
        except OSError as exc:
            raise AdministrationValidationError(
                "evidence destination could not be reserved"
            ) from exc
        else:
            try:
                with os.fdopen(descriptor, "wb", closefd=True) as handle:
                    descriptor = -1
                    handle.write(encoded)
                    handle.flush()
                    os.fsync(handle.fileno())
                fsync_directory(self._path.parent)
            finally:
                if descriptor >= 0:
                    os.close(descriptor)
        self._manifest_sha256 = manifest.manifest_sha256
        self._manifest = manifest

    def finalize_success(self, receipt: LocalMediaRecoveryReceipt) -> None:
        self._require_reserved(receipt.manifest_sha256)
        assert self._manifest is not None
        if self._read_existing_intent(self._manifest)["state"] != "pending":
            raise AdministrationConflictError(
                "recovery evidence is not a pending intent"
            )
        _replace_durable(self._path, _canonical_json_line(receipt.payload()))

    def finalize_failure(
        self,
        manifest: LocalMediaRecoveryManifest,
        *,
        error_type: str,
    ) -> None:
        self._require_reserved(manifest.manifest_sha256)
        if self._read_existing_intent(manifest)["state"] != "pending":
            raise AdministrationConflictError(
                "recovery evidence is not a pending intent"
            )
        if not error_type or not error_type.isidentifier():
            error_type = "RecoveryFailure"
        payload = self._intent_payload(
            manifest,
            state="failed",
            error_type=error_type,
        )
        _replace_durable(self._path, _canonical_json_line(payload))

    def _validate_destination(self) -> None:
        parent = self._path.parent
        if not parent.is_dir() or parent.is_symlink():
            raise AdministrationValidationError(
                "evidence parent must be an existing non-symlink directory"
            )
        try:
            resolved_parent = parent.resolve(strict=True)
            resolved_forbidden_root = self._forbidden_root.resolve(strict=True)
        except OSError as exc:
            raise AdministrationValidationError(
                "evidence path identity could not be resolved"
            ) from exc
        resolved_path = resolved_parent / self._path.name
        try:
            resolved_path.relative_to(resolved_forbidden_root)
        except ValueError:
            pass
        else:
            raise AdministrationValidationError(
                "recovery evidence must be stored outside the Anki profile"
            )

    def _read_existing_intent(
        self,
        manifest: LocalMediaRecoveryManifest,
    ) -> Mapping[str, object]:
        try:
            if self._path.is_symlink() or not self._path.is_file():
                raise AdministrationConflictError(
                    "evidence destination already exists with an invalid type"
                )
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise AdministrationConflictError(
                "evidence destination already contains invalid data"
            ) from exc
        value = _exact_mapping(
            raw,
            {
                "entry_count",
                "error_type",
                "manifest_sha256",
                "operation",
                "schema_version",
                "state",
            },
            "recovery evidence intent",
        )
        state = value["state"]
        error_type = value["error_type"]
        if (
            state not in {"pending", "failed"}
            or (error_type is not None and not isinstance(error_type, str))
            or value
            != self._intent_payload(
                manifest,
                state=str(state),
                error_type=error_type,
            )
        ):
            raise AdministrationConflictError(
                "evidence destination belongs to a different recovery attempt"
            )
        return value

    def _require_reserved(self, manifest_sha256: str) -> None:
        if self._manifest_sha256 != manifest_sha256:
            raise AdministrationConflictError("recovery evidence was not reserved")

    @staticmethod
    def _intent_payload(
        manifest: LocalMediaRecoveryManifest,
        *,
        state: str,
        error_type: str | None,
    ) -> dict[str, object]:
        return {
            "entry_count": len(manifest.entries),
            "error_type": error_type,
            "manifest_sha256": manifest.manifest_sha256,
            "operation": "restore-local-anki-media",
            "schema_version": _EVIDENCE_SCHEMA_VERSION,
            "state": state,
        }


class SystemAnkiProcessProbe:
    """Conservative local process probe for native Windows or WSL operators."""

    def is_running(self) -> bool:
        for process_dir in Path("/proc").glob("[0-9]*"):
            try:
                command_line = (process_dir / "cmdline").read_bytes()
            except (FileNotFoundError, PermissionError, OSError):
                continue
            if _looks_like_anki_process(
                name=os.fsdecode(command_line.split(b"\0", 1)[0]),
                executable_path=None,
                command_line=os.fsdecode(command_line.replace(b"\0", b" ")),
            ):
                return True
        powershell = (
            Path("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
            if os.name != "nt"
            else Path(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe")
        )
        if not powershell.is_file():
            return False
        try:
            result = subprocess.run(
                [
                    os.fspath(powershell),
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "Get-CimInstance Win32_Process | "
                    "Select-Object ProcessId,Name,ExecutablePath,CommandLine | "
                    "ConvertTo-Json -Compress",
                ],
                check=False,
                capture_output=True,
                timeout=10.0,
            )
        except (OSError, subprocess.SubprocessError):
            raise AdministrationBusyError(
                "desktop Anki process state could not be verified"
            ) from None
        if result.returncode != 0:
            raise AdministrationBusyError(
                "desktop Anki process state could not be verified"
            )
        try:
            processes = _windows_processes_from_json(result.stdout)
        except (UnicodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            raise AdministrationBusyError(
                "desktop Anki process state could not be verified"
            ) from exc
        current_pid = os.getpid()
        return any(
            process_id != current_pid
            and _looks_like_anki_process(
                name=name,
                executable_path=executable_path,
                command_line=command_line,
            )
            for process_id, name, executable_path, command_line in processes
        )


class SystemAnkiProfileAccessGuard:
    """Hold the strongest supported database guard for immutable reads.

    Native Windows handles deny unshared write/delete access. POSIX ``flock``
    only coordinates participating tools and must not be represented as a
    mandatory exclusion from unrelated SQLite writers.
    """

    @contextmanager
    def hold(self, paths: LocalAnkiProfilePaths) -> Iterator[None]:
        databases = (
            _safe_regular_file(paths.collection_path, label="Anki collection"),
            _safe_regular_file(
                paths.media_database_path,
                label="Anki media database",
            ),
        )
        if os.name == "nt":
            with _hold_windows_database_exclusions(databases):
                yield
        else:
            if any(
                re.match(r"\A/mnt/[A-Za-z]/", database.as_posix())
                for database in databases
            ):
                raise AdministrationBusyError(
                    "Windows Anki profiles must be restored with the native "
                    "Windows Anki Python runtime"
                )
            with _hold_posix_database_exclusions(databases):
                yield


class FilesystemAnkiProfileOperationLock:
    """Canonical OS lock shared by restore and publish operations."""

    @contextmanager
    def hold(self, profile_dir: Path) -> Iterator[None]:
        profile = _safe_directory(profile_dir, label="Anki profile")
        lock_path = profile / _OPERATION_LOCK_FILENAME
        if os.path.lexists(lock_path) and lock_path.is_symlink():
            raise AdministrationConflictError(
                "Anki media operation lock path is a symlink"
            )
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        created = not os.path.lexists(lock_path)
        try:
            descriptor = os.open(lock_path, flags, 0o600)
        except OSError as exc:
            raise AdministrationBusyError(
                "Anki media operation lock could not be opened"
            ) from exc
        locked = False
        try:
            opened = os.fstat(descriptor)
            current = lock_path.stat(follow_symlinks=False)
            if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (
                current.st_dev,
                current.st_ino,
            ):
                raise AdministrationConflictError(
                    "Anki media operation lock identity is invalid"
                )
            if opened.st_size == 0:
                os.write(descriptor, b"\0")
                os.fsync(descriptor)
                if created:
                    fsync_directory(profile)
            elif opened.st_size != 1:
                raise AdministrationConflictError(
                    "Anki media operation lock contents are invalid"
                )
            os.lseek(descriptor, 0, os.SEEK_SET)
            try:
                if os.name == "nt":
                    _lock_windows_operation_descriptor(descriptor, unlock=False)
                else:
                    import fcntl

                    fcntl.lockf(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB, 1)
            except OSError as exc:
                raise AdministrationBusyError(
                    "another Anki media operation already holds this profile"
                ) from exc
            locked = True
            os.lseek(descriptor, 0, os.SEEK_SET)
            if os.read(descriptor, 1) != b"\0":
                raise AdministrationConflictError(
                    "Anki media operation lock contents are invalid"
                )
            os.lseek(descriptor, 0, os.SEEK_SET)
            yield
        finally:
            unlock_failed = False
            if locked:
                try:
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    if os.name == "nt":
                        _lock_windows_operation_descriptor(descriptor, unlock=True)
                    else:
                        import fcntl

                        fcntl.lockf(descriptor, fcntl.LOCK_UN, 1)
                except OSError:
                    unlock_failed = True
            try:
                os.close(descriptor)
            except OSError:
                unlock_failed = True
            if unlock_failed:
                raise AdministrationConflictError(
                    "Anki media operation lock could not be released"
                )


def _lock_windows_operation_descriptor(
    descriptor: int,
    *,
    unlock: bool,
) -> None:
    import msvcrt

    windows_msvcrt: Any = msvcrt
    mode = windows_msvcrt.LK_UNLCK if unlock else windows_msvcrt.LK_NBLCK
    windows_msvcrt.locking(descriptor, mode, 1)


@dataclass(frozen=True, slots=True)
class _DirectoryFile:
    filename: str
    size: int
    mtime_seconds: int
    path: Path


@dataclass(frozen=True, slots=True)
class _DirectoryInventory:
    filenames: tuple[str, ...]
    filenames_sha256: str
    directory_mtime_ms: int
    files: tuple[_DirectoryFile, ...]


@dataclass(frozen=True, slots=True)
class _MediaRow:
    filename: str
    checksum: str | None
    mtime: int
    dirty: int

    def payload(self) -> list[object]:
        return [self.filename, self.checksum, self.mtime, self.dirty]


@dataclass(frozen=True, slots=True)
class _MediaDatabaseInventory:
    dir_mod: int
    last_usn: int
    rows: tuple[_MediaRow, ...]
    rows_sha256: str

    @property
    def dirty_additions(self) -> tuple[str, ...]:
        return tuple(row.filename for row in self.rows if row.dirty and row.checksum)

    @property
    def dirty_deletions(self) -> tuple[str, ...]:
        return tuple(
            row.filename for row in self.rows if row.dirty and row.checksum is None
        )


@dataclass(frozen=True, slots=True)
class _ChangeTrackerPrediction:
    additions: tuple[str, ...]
    deletions: tuple[str, ...]
    scan_skipped: bool


@dataclass(frozen=True, slots=True)
class _ProfileInventory:
    collection_identity: CollectionMediaIdentity
    referenced_filenames: tuple[str, ...]
    live: _DirectoryInventory
    trash: _DirectoryInventory
    media_database: _MediaDatabaseInventory


@dataclass(frozen=True, slots=True)
class _CollectionTableInventory:
    count: int
    content_sha256: str
    rows: tuple[tuple[object, ...], ...]


class LocalAnkiMediaRecoveryService:
    """Plan, restore, and audit a bounded set of missing local media files."""

    def __init__(
        self,
        paths: LocalAnkiProfilePaths,
        *,
        process_probe: AnkiProcessProbe,
        profile_guard: AnkiProfileAccessGuard,
        operation_lock: AnkiProfileOperationLock,
    ) -> None:
        self._paths = paths
        self._process_probe = process_probe
        self._profile_guard = profile_guard
        self._operation_lock = operation_lock

    def plan(
        self,
        sources: Iterable[LocalMediaRecoverySource],
    ) -> LocalMediaRecoveryManifest:
        self._require_anki_closed()
        inventory = _read_profile_inventory(self._paths)
        _require_no_dirty_rows(inventory.media_database)
        missing = set(inventory.referenced_filenames) - set(inventory.live.filenames)
        normalized_sources = _validated_sources(sources)
        _require_no_casefold_collisions(
            (
                *inventory.referenced_filenames,
                *inventory.live.filenames,
                *(source.filename for source in normalized_sources),
            ),
            label="collection references, live media, and recovery sources",
        )
        supplied = {source.filename for source in normalized_sources}
        if supplied != missing:
            raise AdministrationConflictError(
                "recovery sources do not exactly match missing referenced media: "
                f"missing_sources={sorted(missing - supplied)!r}, "
                f"unexpected_sources={sorted(supplied - missing)!r}"
            )
        entries = tuple(_entry_from_source(source) for source in normalized_sources)
        manifest = LocalMediaRecoveryManifest(
            profile_dir=os.fspath(self._paths.profile_dir),
            collection_identity=inventory.collection_identity,
            baseline=_baseline(inventory),
            entries=entries,
            manifest_sha256="",
        )
        result = _with_manifest_digest(manifest)
        self._require_anki_closed()
        return result

    def restore(
        self,
        manifest: LocalMediaRecoveryManifest,
        *,
        apply: bool = False,
        confirmation: str = "",
        evidence: LocalMediaRecoveryEvidence | None = None,
    ) -> LocalMediaRecoveryReceipt:
        _validate_manifest(manifest)
        self._require_manifest_profile(manifest)
        self._require_anki_closed()
        inventory, already_present = self._validate_restore_state(manifest)
        if not apply:
            return _receipt(
                operation="restore",
                status="dry-run",
                manifest=manifest,
                restored_count=0,
                already_present_count=len(already_present),
                database=inventory.media_database,
            )
        if confirmation != manifest.confirmation_token:
            raise AdministrationValidationError(
                "apply requires the exact manifest-bound confirmation token"
            )
        if evidence is None:
            raise AdministrationValidationError(
                "apply requires durable recovery evidence"
            )
        with self._operation_lock.hold(self._paths.profile_dir):
            with self._profile_guard.hold(self._paths):
                self._require_anki_closed()
                self._validate_restore_state(manifest)
                evidence.reserve(manifest)
                try:
                    return self._restore_locked(
                        manifest,
                        evidence=evidence,
                    )
                except Exception as exc:
                    try:
                        evidence.finalize_failure(
                            manifest,
                            error_type=type(exc).__name__,
                        )
                    except Exception as evidence_exc:
                        raise AdministrationConflictError(
                            "recovery failed while durable evidence remained pending"
                        ) from evidence_exc
                    raise

    def _restore_locked(
        self,
        manifest: LocalMediaRecoveryManifest,
        *,
        evidence: LocalMediaRecoveryEvidence,
    ) -> LocalMediaRecoveryReceipt:
        """Apply one restore while the canonical profile operation lock is held."""

        staging_directory = _prepare_recovery_staging(
            self._paths,
            manifest_sha256=manifest.manifest_sha256,
        )
        pending_entries: list[LocalMediaRecoveryEntry] = []
        for entry in manifest.entries:
            if _stage_recovery_copy(
                source=Path(entry.source_path),
                destination=self._paths.media_dir / entry.filename,
                staging_directory=staging_directory,
                staging_name=_staging_name(entry.filename),
                expected_size=entry.size,
                expected_sha256=entry.sha256,
            ):
                pending_entries.append(entry)
        self._require_anki_closed()
        restored = 0
        self._require_anki_closed()
        for entry in pending_entries:
            published = _publish_staged_copy(
                destination=self._paths.media_dir / entry.filename,
                staging_directory=staging_directory,
                staging_name=_staging_name(entry.filename),
                expected_size=entry.size,
                expected_sha256=entry.sha256,
            )
            restored += int(published)
        for entry in manifest.entries:
            _repair_media_file_access(
                self._paths.media_dir / entry.filename,
            )
        _ensure_media_scan_signal(
            self._paths.media_dir,
            previous_dir_mod=manifest.baseline.media_dir_mod,
        )
        _cleanup_recovery_staging(self._paths, staging_directory)
        self._require_anki_closed()
        final_inventory = _read_profile_inventory(self._paths)
        self._require_anki_closed()
        self._require_exact_restored_state(manifest, final_inventory)
        receipt = _receipt(
            operation="restore",
            status="applied",
            manifest=manifest,
            restored_count=restored,
            already_present_count=len(manifest.entries) - restored,
            database=final_inventory.media_database,
        )
        evidence.finalize_success(receipt)
        return receipt

    def audit_sync_state(
        self,
        manifest: LocalMediaRecoveryManifest,
        *,
        stage: AuditStage,
    ) -> LocalMediaRecoveryReceipt:
        _validate_manifest(manifest)
        self._require_manifest_profile(manifest)
        if stage not in {"pre-sync", "post-sync"}:
            raise AdministrationValidationError("invalid recovery audit stage")
        self._require_anki_closed()
        inventory = _read_profile_inventory(self._paths)
        self._require_exact_restored_state(
            manifest,
            inventory,
            require_baseline_database=False,
        )
        database = inventory.media_database
        _require_no_dirty_rows(database)
        if not set(inventory.referenced_filenames).issubset(inventory.live.filenames):
            raise AdministrationConflictError(
                f"{stage} media inventory still contains missing references"
            )
        predicted_additions: tuple[str, ...] = ()
        if stage == "pre-sync":
            _require_baseline_media_database(manifest, database)
            prediction = _predict_change_tracker(inventory.live, database)
            if prediction.scan_skipped:
                raise AdministrationConflictError(
                    "Anki media scan would be skipped because directory mtime "
                    "matches media metadata"
                )
            predicted_additions = prediction.additions
            expected_additions = tuple(entry.filename for entry in manifest.entries)
            if predicted_additions != expected_additions:
                raise AdministrationConflictError(
                    "predicted Anki media additions do not exactly match the manifest"
                )
            if prediction.deletions:
                raise AdministrationConflictError(
                    "predicted Anki media deletions must be empty"
                )
        else:
            _require_post_sync_media_database(manifest, database)
        receipt = _receipt(
            operation=stage,
            status="verified",
            manifest=manifest,
            restored_count=0,
            already_present_count=len(manifest.entries),
            database=database,
            predicted_additions=predicted_additions,
        )
        self._require_anki_closed()
        return receipt

    def _validate_restore_state(
        self,
        manifest: LocalMediaRecoveryManifest,
    ) -> tuple[_ProfileInventory, frozenset[str]]:
        inventory = _read_profile_inventory(self._paths)
        if inventory.collection_identity != manifest.collection_identity:
            raise AdministrationConflictError(
                "Anki collection media-reference identity drifted from the manifest"
            )
        _require_no_dirty_rows(inventory.media_database)
        _require_no_casefold_collisions(
            (
                *inventory.referenced_filenames,
                *inventory.live.filenames,
                *(entry.filename for entry in manifest.entries),
            ),
            label="collection references, live media, and recovery sources",
        )
        baseline_live = set(_expected_baseline_live_names(manifest, inventory.live))
        current_live = set(inventory.live.filenames)
        authorized = {entry.filename for entry in manifest.entries}
        if not baseline_live.issubset(current_live) or not (
            current_live - baseline_live
        ).issubset(authorized):
            raise AdministrationConflictError(
                "live media inventory drifted outside the recovery manifest"
            )
        already_present: set[str] = set()
        for entry in manifest.entries:
            _validate_entry_source(entry)
            destination = self._paths.media_dir / entry.filename
            if destination.exists():
                _require_file_digest(
                    destination,
                    expected_size=entry.size,
                    expected_sha256=entry.sha256,
                    label="existing destination",
                )
                already_present.add(entry.filename)
        _require_directory_matches_baseline(
            inventory.trash,
            count=manifest.baseline.trash_file_count,
            digest=manifest.baseline.trash_filenames_sha256,
            label="media trash",
        )
        _require_baseline_media_database(manifest, inventory.media_database)
        return inventory, frozenset(already_present)

    def _require_exact_restored_state(
        self,
        manifest: LocalMediaRecoveryManifest,
        inventory: _ProfileInventory,
        *,
        require_baseline_database: bool = True,
    ) -> None:
        if inventory.collection_identity != manifest.collection_identity:
            raise AdministrationConflictError(
                "Anki collection media-reference identity changed during recovery"
            )
        expected_live_count = manifest.baseline.live_file_count + len(manifest.entries)
        expected_live_digest = _sha256_json(
            sorted(
                [
                    *_baseline_live_names_from_manifest(manifest, inventory.live),
                    *(entry.filename for entry in manifest.entries),
                ]
            )
        )
        _require_directory_matches_baseline(
            inventory.live,
            count=expected_live_count,
            digest=expected_live_digest,
            label="restored live media",
        )
        _require_directory_matches_baseline(
            inventory.trash,
            count=manifest.baseline.trash_file_count,
            digest=manifest.baseline.trash_filenames_sha256,
            label="media trash",
        )
        for entry in manifest.entries:
            destination = self._paths.media_dir / entry.filename
            _require_file_digest(
                destination,
                expected_size=entry.size,
                expected_sha256=entry.sha256,
                label="restored destination",
            )
            _require_media_file_access(destination)
        if require_baseline_database:
            _require_baseline_media_database(manifest, inventory.media_database)

    def _require_anki_closed(self) -> None:
        if self._process_probe.is_running():
            raise AdministrationBusyError(
                "desktop Anki must be fully closed before restoring media"
            )
        _require_no_database_sidecars(self._paths)

    def _require_manifest_profile(
        self,
        manifest: LocalMediaRecoveryManifest,
    ) -> None:
        if manifest.profile_dir != os.fspath(self._paths.profile_dir):
            raise AdministrationConflictError(
                "recovery manifest belongs to a different Anki profile path"
            )


def source_inventory_from_payload(
    payload: object,
) -> tuple[LocalMediaRecoverySource, ...]:
    """Parse the strict caller-authored source inventory JSON contract."""

    root = _exact_mapping(payload, {"entries", "schema_version"}, "source inventory")
    if root["schema_version"] != SOURCE_INVENTORY_SCHEMA_VERSION:
        raise AdministrationValidationError("unsupported source inventory schema")
    raw_entries = root["entries"]
    if not isinstance(raw_entries, list) or not raw_entries:
        raise AdministrationValidationError("source inventory entries must be nonempty")
    sources: list[LocalMediaRecoverySource] = []
    for raw_entry in raw_entries:
        entry = _exact_mapping(
            raw_entry,
            {"filename", "provenance", "sha256", "size", "source_path"},
            "source entry",
        )
        raw_provenance = entry["provenance"]
        if not isinstance(raw_provenance, list) or not raw_provenance:
            raise AdministrationValidationError(
                "source entry provenance must be nonempty"
            )
        provenance = tuple(_provenance_from_payload(value) for value in raw_provenance)
        source_path = Path(_required_text(entry["source_path"], "source path"))
        if not source_path.is_absolute():
            raise AdministrationValidationError("source paths must be absolute")
        sources.append(
            LocalMediaRecoverySource(
                filename=_safe_media_filename(entry["filename"]),
                source_path=source_path,
                size=_required_size(entry["size"]),
                sha256=_required_sha256(entry["sha256"], "source SHA-256"),
                provenance=provenance,
            )
        )
    return tuple(sources)


def manifest_from_payload(payload: object) -> LocalMediaRecoveryManifest:
    """Parse and authenticate a recovery manifest JSON payload."""

    root = _exact_mapping(
        payload,
        {
            "baseline",
            "collection_identity",
            "entries",
            "manifest_sha256",
            "profile_dir",
            "schema_version",
        },
        "recovery manifest",
    )
    if root["schema_version"] != MANIFEST_SCHEMA_VERSION:
        raise AdministrationValidationError("unsupported recovery manifest schema")
    identity_raw = _exact_mapping(
        root["collection_identity"],
        {
            "card_count",
            "card_state_sha256",
            "collection_created_at",
            "collection_metadata_sha256",
            "collection_schema_version",
            "note_count",
            "note_content_sha256",
            "note_ids_sha256",
            "profile_name",
            "reference_occurrences_sha256",
            "referenced_media_count",
            "referenced_media_sha256",
            "review_count",
            "review_history_sha256",
        },
        "collection identity",
    )
    baseline_raw = _exact_mapping(
        root["baseline"],
        {
            "live_file_count",
            "live_filenames_sha256",
            "media_dir_mod",
            "media_last_usn",
            "media_row_count",
            "media_rows_sha256",
            "trash_file_count",
            "trash_filenames_sha256",
        },
        "media baseline",
    )
    raw_entries = root["entries"]
    if not isinstance(raw_entries, list) or not raw_entries:
        raise AdministrationValidationError("manifest entries must be nonempty")
    entries: list[LocalMediaRecoveryEntry] = []
    for raw_entry in raw_entries:
        entry = _exact_mapping(
            raw_entry,
            {"filename", "provenance", "sha1", "sha256", "size", "source_path"},
            "manifest entry",
        )
        raw_provenance = entry["provenance"]
        if not isinstance(raw_provenance, list) or not raw_provenance:
            raise AdministrationValidationError("manifest provenance must be nonempty")
        entries.append(
            LocalMediaRecoveryEntry(
                filename=_safe_media_filename(entry["filename"]),
                source_path=_required_text(entry["source_path"], "source path"),
                size=_required_size(entry["size"]),
                sha1=_required_sha1(entry["sha1"], "source SHA-1"),
                sha256=_required_sha256(entry["sha256"], "source SHA-256"),
                provenance=tuple(
                    _provenance_from_payload(value) for value in raw_provenance
                ),
            )
        )
    profile_dir = Path(_required_text(root["profile_dir"], "profile path"))
    if not profile_dir.is_absolute():
        raise AdministrationValidationError("manifest profile path must be absolute")
    manifest = LocalMediaRecoveryManifest(
        profile_dir=os.fspath(profile_dir),
        collection_identity=CollectionMediaIdentity(
            profile_name=_required_text(identity_raw["profile_name"], "profile name"),
            collection_created_at=_required_nonnegative_int(
                identity_raw["collection_created_at"], "collection creation time"
            ),
            collection_schema_version=_required_positive_int(
                identity_raw["collection_schema_version"], "collection schema version"
            ),
            collection_metadata_sha256=_required_sha256(
                identity_raw["collection_metadata_sha256"],
                "collection metadata digest",
            ),
            note_count=_required_nonnegative_int(
                identity_raw["note_count"], "note count"
            ),
            note_ids_sha256=_required_sha256(
                identity_raw["note_ids_sha256"], "note identity digest"
            ),
            note_content_sha256=_required_sha256(
                identity_raw["note_content_sha256"], "note content digest"
            ),
            card_count=_required_nonnegative_int(
                identity_raw["card_count"], "card count"
            ),
            card_state_sha256=_required_sha256(
                identity_raw["card_state_sha256"], "card state digest"
            ),
            review_count=_required_nonnegative_int(
                identity_raw["review_count"], "review count"
            ),
            review_history_sha256=_required_sha256(
                identity_raw["review_history_sha256"], "review history digest"
            ),
            referenced_media_count=_required_nonnegative_int(
                identity_raw["referenced_media_count"], "referenced media count"
            ),
            referenced_media_sha256=_required_sha256(
                identity_raw["referenced_media_sha256"], "referenced media digest"
            ),
            reference_occurrences_sha256=_required_sha256(
                identity_raw["reference_occurrences_sha256"],
                "media occurrence digest",
            ),
        ),
        baseline=LocalMediaBaseline(
            live_file_count=_required_nonnegative_int(
                baseline_raw["live_file_count"], "live file count"
            ),
            live_filenames_sha256=_required_sha256(
                baseline_raw["live_filenames_sha256"], "live filename digest"
            ),
            trash_file_count=_required_nonnegative_int(
                baseline_raw["trash_file_count"], "trash file count"
            ),
            trash_filenames_sha256=_required_sha256(
                baseline_raw["trash_filenames_sha256"], "trash filename digest"
            ),
            media_row_count=_required_nonnegative_int(
                baseline_raw["media_row_count"], "media row count"
            ),
            media_rows_sha256=_required_sha256(
                baseline_raw["media_rows_sha256"], "media row digest"
            ),
            media_dir_mod=_required_nonnegative_int(
                baseline_raw["media_dir_mod"], "media directory modification time"
            ),
            media_last_usn=_required_signed_int(
                baseline_raw["media_last_usn"], "media last USN"
            ),
        ),
        entries=tuple(entries),
        manifest_sha256=_required_sha256(root["manifest_sha256"], "manifest SHA-256"),
    )
    _validate_manifest(manifest)
    return manifest


def _read_profile_inventory(paths: LocalAnkiProfilePaths) -> _ProfileInventory:
    _safe_directory(paths.profile_dir, label="Anki profile")
    _require_no_database_sidecars(paths)
    collection_identity, references = _read_collection_identity(
        paths.collection_path,
        profile_name=paths.profile_dir.name,
    )
    inventory = _ProfileInventory(
        collection_identity=collection_identity,
        referenced_filenames=references,
        live=_directory_inventory(paths.media_dir, label="live media"),
        trash=_directory_inventory(paths.trash_dir, label="media trash"),
        media_database=_read_media_database(paths.media_database_path),
    )
    _require_no_database_sidecars(paths)
    return inventory


@contextmanager
def _immutable_sqlite_cursor(uri: str) -> Iterator[sqlite3.Cursor]:
    """Yield one read-only cursor and release Windows handles deterministically."""

    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as connection:
        try:
            with closing(connection.cursor()) as cursor:
                cursor.execute("PRAGMA query_only = ON")
                cursor.execute("BEGIN")
                yield cursor
        finally:
            if connection.in_transaction:
                connection.rollback()


def _read_collection_identity(
    path: Path,
    *,
    profile_name: str,
) -> tuple[CollectionMediaIdentity, tuple[str, ...]]:
    collection = _safe_regular_file(path, label="Anki collection")
    uri = f"{collection.as_uri()}?mode=ro&immutable=1"
    try:
        with _immutable_sqlite_cursor(uri) as cursor:
            tables = {
                name: _read_collection_table(
                    cursor,
                    name,
                    retain_rows=name in {"col", "notes"},
                )
                for name in ("col", "notes", "cards", "revlog")
            }
            metadata = tables["col"].rows
            if (
                len(metadata) != 1
                or metadata[0][0] != 1
                or not isinstance(metadata[0][1], int)
                or metadata[0][1] < 0
                or not isinstance(metadata[0][4], int)
                or metadata[0][4] <= 0
            ):
                raise AdministrationConflictError("Anki collection metadata is invalid")
            rows = tables["notes"].rows
            for table in ("col", "notes", "cards", "revlog"):
                _require_collection_table_integrity(cursor, table)
    except sqlite3.Error as exc:
        raise AdministrationConflictError(
            "Anki collection is invalid or unreadable"
        ) from exc
    note_ids: list[int] = []
    occurrences: list[list[object]] = []
    referenced: set[str] = set()
    previous_id = 0
    for row in rows:
        raw_note_id = row[0]
        raw_fields = row[6]
        if (
            not isinstance(raw_note_id, int)
            or raw_note_id <= previous_id
            or not isinstance(raw_fields, str)
        ):
            raise AdministrationConflictError("Anki note inventory is invalid")
        note_ids.append(raw_note_id)
        field_values = raw_fields.split("\x1f")
        try:
            media = extract_local_media_references(
                {str(index): value for index, value in enumerate(field_values)}
            )
        except ValueError as exc:
            raise AdministrationConflictError(
                f"Anki note {raw_note_id} contains unsupported media syntax"
            ) from exc
        for reference in media:
            filename = _safe_media_filename(reference.filename)
            referenced.add(filename)
            occurrences.append(
                [raw_note_id, int(reference.field_name), reference.kind, filename]
            )
        previous_id = raw_note_id
    ordered = tuple(sorted(referenced))
    _require_no_casefold_collisions(ordered, label="referenced media")
    identity = CollectionMediaIdentity(
        profile_name=profile_name,
        collection_created_at=int(metadata[0][1]),
        collection_schema_version=int(metadata[0][4]),
        collection_metadata_sha256=tables["col"].content_sha256,
        note_count=len(note_ids),
        note_ids_sha256=_sha256_json(note_ids),
        note_content_sha256=tables["notes"].content_sha256,
        card_count=tables["cards"].count,
        card_state_sha256=tables["cards"].content_sha256,
        review_count=tables["revlog"].count,
        review_history_sha256=tables["revlog"].content_sha256,
        referenced_media_count=len(ordered),
        referenced_media_sha256=_sha256_json(list(ordered)),
        reference_occurrences_sha256=_sha256_json(sorted(occurrences)),
    )
    return identity, ordered


def read_collection_media_identity(
    path: Path,
    *,
    profile_name: str,
) -> CollectionMediaIdentity:
    """Read the stable media-reference identity of one closed collection."""

    identity, _referenced = _read_collection_identity(
        path,
        profile_name=profile_name,
    )
    return identity


def _require_collection_table_integrity(
    cursor: sqlite3.Cursor,
    table: Literal["col", "notes", "cards", "revlog"],
) -> None:
    """Check only collection projections that this recovery service consumes."""

    rows = cursor.execute(f"PRAGMA quick_check('{table}')").fetchall()
    if rows != [("ok",)]:
        raise AdministrationConflictError(
            f"Anki collection {table} table failed its integrity check"
        )


def _read_collection_table(
    cursor: sqlite3.Cursor,
    table: Literal["col", "notes", "cards", "revlog"],
    *,
    retain_rows: bool,
) -> _CollectionTableInventory:
    expected = _COLLECTION_SCHEMAS[table]
    observed = tuple(
        (
            str(row[1]),
            _sqlite_type_affinity(str(row[2])),
            int(row[3]),
            int(row[5]),
        )
        for row in cursor.execute(f"PRAGMA table_info('{table}')")
    )
    if observed != expected:
        raise AdministrationConflictError(f"Anki collection {table} schema is invalid")
    column_names = [column[0] for column in expected]
    projection = ", ".join(f'"{name}"' for name in column_names)
    digest = hashlib.sha256()
    digest.update(b'{"rows":[')
    retained: list[tuple[object, ...]] = []
    count = 0
    previous_id = 0
    for raw_row in cursor.execute(f'SELECT {projection} FROM "{table}" ORDER BY "id"'):
        row = tuple(raw_row)
        if len(row) != len(expected):
            raise AdministrationConflictError(f"Anki collection {table} row is invalid")
        for value, (name, declared_type, _not_null, _primary_key) in zip(
            row, expected, strict=True
        ):
            valid = _valid_collection_value(
                table=table,
                column=name,
                declared_type=declared_type,
                value=value,
            )
            if not valid:
                raise AdministrationConflictError(
                    f"Anki collection {table} row is invalid"
                )
        identifier = row[0]
        if not isinstance(identifier, int) or identifier <= previous_id:
            raise AdministrationConflictError(
                f"Anki collection {table} identifiers are invalid"
            )
        if count:
            digest.update(b",")
        digest.update(_canonical_json_bytes(list(row)))
        if retain_rows:
            retained.append(row)
        previous_id = identifier
        count += 1
    digest.update(b'],"schema":')
    digest.update(_canonical_json_bytes([list(column) for column in expected]))
    digest.update(b"}")
    return _CollectionTableInventory(
        count=count,
        content_sha256=digest.hexdigest(),
        rows=tuple(retained),
    )


def _valid_collection_value(
    *,
    table: str,
    column: str,
    declared_type: str,
    value: object,
) -> bool:
    # Anki intentionally stores the text sort field in notes.sfld despite the
    # historic INTEGER declaration retained in its schema.
    if table == "notes" and column == "sfld":
        return isinstance(value, (int, str)) and not isinstance(value, bool)
    if declared_type == "INTEGER":
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, str)


def _read_media_database(path: Path) -> _MediaDatabaseInventory:
    database = _safe_regular_file(path, label="Anki media database")
    uri = f"{database.as_uri()}?mode=ro&immutable=1"
    try:
        with _immutable_sqlite_cursor(uri) as cursor:
            tables = {
                str(row[0])
                for row in cursor.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if not {"media", "meta"}.issubset(tables):
                raise AdministrationConflictError(
                    "Anki media database schema is incomplete"
                )
            media_columns = tuple(
                (
                    str(row[1]),
                    _sqlite_type_affinity(str(row[2])),
                    int(row[3]),
                    int(row[5]),
                )
                for row in cursor.execute("PRAGMA table_info(media)")
            )
            meta_columns = tuple(
                (
                    str(row[1]),
                    _sqlite_type_affinity(str(row[2])),
                    int(row[3]),
                    int(row[5]),
                )
                for row in cursor.execute("PRAGMA table_info(meta)")
            )
            if media_columns != (
                ("fname", "TEXT", 1, 1),
                ("csum", "TEXT", 0, 0),
                ("mtime", "INTEGER", 1, 0),
                ("dirty", "INTEGER", 1, 0),
            ) or meta_columns != (
                ("dirMod", "INTEGER", 0, 0),
                ("lastUsn", "INTEGER", 0, 0),
            ):
                raise AdministrationConflictError(
                    "Anki media database schema is invalid"
                )
            media_sql = cursor.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='media'"
            ).fetchone()
            dirty_index = cursor.execute(
                "SELECT tbl_name, sql FROM sqlite_master "
                "WHERE type='index' AND name='idx_media_dirty'"
            ).fetchone()
            if (
                media_sql is None
                or not isinstance(media_sql[0], str)
                or "without rowid" not in media_sql[0].casefold()
                or dirty_index is None
                or dirty_index[0] != "media"
                or not isinstance(dirty_index[1], str)
                or "wheredirty=1" not in re.sub(r"\s+", "", dirty_index[1]).casefold()
            ):
                raise AdministrationConflictError(
                    "Anki media database indexes are invalid"
                )
            meta = cursor.execute(
                'SELECT "dirMod", "lastUsn" FROM meta LIMIT 2'
            ).fetchall()
            raw_rows = cursor.execute(
                "SELECT fname, csum, mtime, dirty FROM media ORDER BY fname"
            ).fetchall()
            for table in ("media", "meta"):
                integrity = cursor.execute(f"PRAGMA quick_check('{table}')").fetchall()
                if integrity != [("ok",)]:
                    raise AdministrationConflictError(
                        f"Anki media database {table} table failed its integrity check"
                    )
    except sqlite3.Error as exc:
        raise AdministrationConflictError(
            "Anki media database is invalid or unreadable"
        ) from exc
    if (
        len(meta) != 1
        or not isinstance(meta[0][0], int)
        or meta[0][0] < 0
        or not isinstance(meta[0][1], int)
        or meta[0][1] < 0
    ):
        raise AdministrationConflictError("Anki media metadata is invalid")
    rows: list[_MediaRow] = []
    previous_filename: str | None = None
    for raw_filename, raw_checksum, raw_mtime, raw_dirty in raw_rows:
        filename = _safe_media_filename(raw_filename)
        checksum = (
            None
            if raw_checksum is None
            else _required_sha1(raw_checksum, "media database checksum")
        )
        if (
            filename == previous_filename
            or not isinstance(raw_mtime, int)
            or raw_mtime < 0
            or raw_dirty not in {0, 1}
            or (checksum is None and raw_mtime != 0)
            or (checksum is not None and raw_mtime <= 0)
        ):
            raise AdministrationConflictError("Anki media row is invalid")
        rows.append(_MediaRow(filename, checksum, raw_mtime, int(raw_dirty)))
        previous_filename = filename
    _require_no_casefold_collisions(
        (row.filename for row in rows), label="media database"
    )
    normalized = tuple(rows)
    return _MediaDatabaseInventory(
        dir_mod=int(meta[0][0]),
        last_usn=int(meta[0][1]),
        rows=normalized,
        rows_sha256=_sha256_json([row.payload() for row in normalized]),
    )


def _directory_inventory(path: Path, *, label: str) -> _DirectoryInventory:
    directory = _safe_directory(path, label=label)
    before = directory.stat(follow_symlinks=False)
    files: list[_DirectoryFile] = []
    for child in directory.iterdir():
        metadata = child.stat(follow_symlinks=False)
        if not stat.S_ISREG(metadata.st_mode):
            raise AdministrationConflictError(
                f"{label} contains a non-regular entry: {child.name!r}"
            )
        filename = (
            child.name
            if child.name.casefold() in _IGNORED_MEDIA_FILENAMES
            else _safe_media_filename(child.name)
        )
        files.append(
            _DirectoryFile(
                filename=filename,
                size=metadata.st_size,
                mtime_seconds=metadata.st_mtime_ns // 1_000_000_000,
                path=child,
            )
        )
    after = directory.stat(follow_symlinks=False)
    if (
        before.st_dev,
        before.st_ino,
        before.st_mtime_ns,
    ) != (
        after.st_dev,
        after.st_ino,
        after.st_mtime_ns,
    ):
        raise AdministrationConflictError(f"{label} changed during inventory")
    files.sort(key=lambda value: value.filename)
    names = [value.filename for value in files]
    _require_no_casefold_collisions(names, label=label)
    normalized = tuple(names)
    return _DirectoryInventory(
        filenames=normalized,
        filenames_sha256=_sha256_json(list(normalized)),
        directory_mtime_ms=after.st_mtime_ns // 1_000_000,
        files=tuple(files),
    )


def _predict_change_tracker(
    live: _DirectoryInventory,
    database: _MediaDatabaseInventory,
) -> _ChangeTrackerPrediction:
    """Mirror Anki 25.09.2's filesystem-to-media-DB ChangeTracker projection."""

    if live.directory_mtime_ms == database.dir_mod:
        return _ChangeTrackerPrediction((), (), True)
    active = {row.filename: row for row in database.rows if row.checksum is not None}
    additions: list[str] = []
    for file in live.files:
        if file.filename.casefold() in _IGNORED_MEDIA_FILENAMES:
            continue
        if not 0 < file.size <= _MAX_SYNCABLE_MEDIA_FILE_BYTES:
            continue
        _safe_media_filename(file.filename)
        previous = active.pop(file.filename, None)
        if previous is not None and previous.mtime == file.mtime_seconds:
            continue
        sha1, _sha256, size = _file_digests(file.path)
        if size != file.size:
            raise AdministrationConflictError(
                "live media changed during ChangeTracker prediction"
            )
        if previous is None or previous.checksum != sha1:
            additions.append(file.filename)
    return _ChangeTrackerPrediction(
        additions=tuple(sorted(additions)),
        deletions=tuple(sorted(active)),
        scan_skipped=False,
    )


def _validated_sources(
    sources: Iterable[LocalMediaRecoverySource],
) -> tuple[LocalMediaRecoverySource, ...]:
    normalized = tuple(sorted(sources, key=lambda value: value.filename))
    if not normalized:
        raise AdministrationValidationError("recovery sources must be nonempty")
    names: list[str] = []
    for source in normalized:
        if source.filename != _safe_media_filename(source.filename):
            raise AdministrationValidationError("invalid source filename")
        if not source.source_path.is_absolute():
            raise AdministrationValidationError("source paths must be absolute")
        _required_size(source.size)
        _required_sha256(source.sha256, "source SHA-256")
        if not source.provenance:
            raise AdministrationValidationError("source provenance must be nonempty")
        for item in source.provenance:
            _validate_provenance(item)
        _require_file_digest(
            source.source_path,
            expected_size=source.size,
            expected_sha256=source.sha256,
            label="recovery source",
        )
        names.append(source.filename)
    if len(names) != len(set(names)):
        raise AdministrationValidationError("recovery source filenames are duplicated")
    _require_no_casefold_collisions(names, label="recovery sources")
    return normalized


def _entry_from_source(source: LocalMediaRecoverySource) -> LocalMediaRecoveryEntry:
    sha1, sha256, size = _file_digests(source.source_path)
    if size != source.size or sha256 != source.sha256:
        raise AdministrationConflictError(
            f"recovery source changed during planning: {source.filename!r}"
        )
    return LocalMediaRecoveryEntry(
        filename=source.filename,
        source_path=os.fspath(source.source_path),
        size=size,
        sha1=sha1,
        sha256=sha256,
        provenance=source.provenance,
    )


def _validate_entry_source(entry: LocalMediaRecoveryEntry) -> None:
    source = Path(entry.source_path)
    if not source.is_absolute():
        raise AdministrationValidationError("manifest source path must be absolute")
    for provenance in entry.provenance:
        _validate_provenance(provenance)
    _require_file_digest(
        source,
        expected_size=entry.size,
        expected_sha256=entry.sha256,
        label="manifest source",
    )


def _baseline(inventory: _ProfileInventory) -> LocalMediaBaseline:
    database = inventory.media_database
    return LocalMediaBaseline(
        live_file_count=len(inventory.live.filenames),
        live_filenames_sha256=inventory.live.filenames_sha256,
        trash_file_count=len(inventory.trash.filenames),
        trash_filenames_sha256=inventory.trash.filenames_sha256,
        media_row_count=len(database.rows),
        media_rows_sha256=database.rows_sha256,
        media_dir_mod=database.dir_mod,
        media_last_usn=database.last_usn,
    )


def _expected_baseline_live_names(
    manifest: LocalMediaRecoveryManifest,
    current: _DirectoryInventory,
) -> tuple[str, ...]:
    return _baseline_live_names_from_manifest(manifest, current)


def _baseline_live_names_from_manifest(
    manifest: LocalMediaRecoveryManifest,
    current: _DirectoryInventory,
) -> tuple[str, ...]:
    authorized = {entry.filename for entry in manifest.entries}
    candidate = tuple(name for name in current.filenames if name not in authorized)
    if (
        len(candidate) != manifest.baseline.live_file_count
        or _sha256_json(list(candidate)) != manifest.baseline.live_filenames_sha256
    ):
        raise AdministrationConflictError(
            "baseline live media inventory cannot be reconstructed from the manifest"
        )
    return candidate


def _require_no_dirty_rows(database: _MediaDatabaseInventory) -> None:
    if database.dirty_additions or database.dirty_deletions:
        raise AdministrationConflictError(
            "Anki media database must contain zero dirty rows before planning or restore"
        )


def _require_baseline_media_database(
    manifest: LocalMediaRecoveryManifest,
    database: _MediaDatabaseInventory,
) -> None:
    if (
        database.rows_sha256 != manifest.baseline.media_rows_sha256
        or len(database.rows) != manifest.baseline.media_row_count
        or database.dir_mod != manifest.baseline.media_dir_mod
        or database.last_usn != manifest.baseline.media_last_usn
    ):
        raise AdministrationConflictError(
            "Anki media database drifted from the clean manifest baseline"
        )


def _require_post_sync_media_database(
    manifest: LocalMediaRecoveryManifest,
    database: _MediaDatabaseInventory,
) -> None:
    rows = {row.filename: row for row in database.rows}
    authorized = {entry.filename for entry in manifest.entries}
    for entry in manifest.entries:
        row = rows.get(entry.filename)
        if row is None or row.checksum != entry.sha1 or row.dirty != 0:
            raise AdministrationConflictError(
                "media database does not contain the expected post-sync "
                f"clean row for {entry.filename!r}"
            )
    baseline_rows = tuple(
        row for row in database.rows if row.filename not in authorized
    )
    if (
        len(baseline_rows) != manifest.baseline.media_row_count
        or _sha256_json([row.payload() for row in baseline_rows])
        != manifest.baseline.media_rows_sha256
    ):
        raise AdministrationConflictError(
            "post-sync media database contains non-manifest row drift"
        )


def _require_directory_matches_baseline(
    inventory: _DirectoryInventory,
    *,
    count: int,
    digest: str,
    label: str,
) -> None:
    if len(inventory.filenames) != count or inventory.filenames_sha256 != digest:
        raise AdministrationConflictError(f"{label} inventory drifted")


def _stage_recovery_copy(
    *,
    source: Path,
    destination: Path,
    staging_directory: Path,
    staging_name: str,
    expected_size: int,
    expected_sha256: str,
) -> bool:
    staged = staging_directory / staging_name
    if destination.exists():
        _require_file_digest(
            destination,
            expected_size=expected_size,
            expected_sha256=expected_sha256,
            label="existing destination",
        )
        return False
    if staged.exists():
        _require_file_digest(
            staged,
            expected_size=expected_size,
            expected_sha256=expected_sha256,
            label="staged recovery file",
        )
    else:
        _copy_to_staging(
            source=source,
            staged=staged,
            expected_size=expected_size,
            expected_sha256=expected_sha256,
        )
    return True


def _publish_staged_copy(
    *,
    destination: Path,
    staging_directory: Path,
    staging_name: str,
    expected_size: int,
    expected_sha256: str,
) -> bool:
    staged = staging_directory / staging_name
    _require_file_digest(
        staged,
        expected_size=expected_size,
        expected_sha256=expected_sha256,
        label="staged recovery file",
    )
    try:
        os.link(staged, destination)
    except FileExistsError:
        _require_file_digest(
            destination,
            expected_size=expected_size,
            expected_sha256=expected_sha256,
            label="concurrent destination",
        )
        published = False
    except OSError as exc:
        raise AdministrationConflictError(
            "staged recovery file could not be published create-only"
        ) from exc
    else:
        published = True
        fsync_directory(destination.parent)
    _require_file_digest(
        destination,
        expected_size=expected_size,
        expected_sha256=expected_sha256,
        label="published destination",
    )
    return published


def _repair_media_file_access(path: Path) -> None:
    """Make a recovered Windows hard link inherit its live-media ACL.

    Recovery stages files below a private directory and then publishes them
    with a hard link.  On Windows the hard link retains the staged file's
    protected security descriptor instead of inheriting from
    ``collection.media``.  Enabling DACL inheritance through the live path
    preserves create-only publication while making the file usable by the
    normal, non-elevated Anki process.
    """

    _safe_regular_file(path, label="published destination")
    if os.name != "nt":
        return
    if not _windows_parent_acl_inheritance_enabled(path):
        _enable_windows_parent_acl_inheritance(path)
    _require_media_file_access(path)


def _require_media_file_access(path: Path) -> None:
    _safe_regular_file(path, label="restored destination")
    if os.name == "nt" and not _windows_parent_acl_inheritance_enabled(path):
        raise AdministrationConflictError(
            "restored destination does not inherit access from collection.media"
        )


def _windows_parent_acl_inheritance_enabled(path: Path) -> bool:
    import ctypes
    from ctypes import wintypes

    security_descriptor = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    advapi32 = ctypes.WinDLL(  # type: ignore[attr-defined]
        "advapi32",
        use_last_error=True,
    )
    kernel32 = ctypes.WinDLL(  # type: ignore[attr-defined]
        "kernel32",
        use_last_error=True,
    )
    get_named_security_info = advapi32.GetNamedSecurityInfoW
    get_named_security_info.argtypes = (
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    )
    get_named_security_info.restype = wintypes.DWORD
    get_security_descriptor_control = advapi32.GetSecurityDescriptorControl
    get_security_descriptor_control.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.WORD),
        ctypes.POINTER(wintypes.DWORD),
    )
    get_security_descriptor_control.restype = wintypes.BOOL
    local_free = kernel32.LocalFree
    local_free.argtypes = (ctypes.c_void_p,)
    local_free.restype = ctypes.c_void_p

    result = get_named_security_info(
        os.fspath(path),
        1,  # SE_FILE_OBJECT
        0x00000004,  # DACL_SECURITY_INFORMATION
        None,
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(security_descriptor),
    )
    if result:
        raise AdministrationConflictError(
            "restored destination access descriptor could not be read"
        ) from ctypes.WinError(result)  # type: ignore[attr-defined]
    try:
        control = wintypes.WORD()
        revision = wintypes.DWORD()
        if not get_security_descriptor_control(
            security_descriptor,
            ctypes.byref(control),
            ctypes.byref(revision),
        ):
            raise AdministrationConflictError(
                "restored destination access descriptor was invalid"
            ) from ctypes.WinError(  # type: ignore[attr-defined]
                ctypes.get_last_error()  # type: ignore[attr-defined]
            )
        return not bool(control.value & 0x1000)  # SE_DACL_PROTECTED
    finally:
        local_free(security_descriptor)


def _enable_windows_parent_acl_inheritance(path: Path) -> None:
    import ctypes
    from ctypes import wintypes

    security_descriptor = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    advapi32 = ctypes.WinDLL(  # type: ignore[attr-defined]
        "advapi32",
        use_last_error=True,
    )
    kernel32 = ctypes.WinDLL(  # type: ignore[attr-defined]
        "kernel32",
        use_last_error=True,
    )
    get_named_security_info = advapi32.GetNamedSecurityInfoW
    get_named_security_info.argtypes = (
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    )
    get_named_security_info.restype = wintypes.DWORD
    set_named_security_info = advapi32.SetNamedSecurityInfoW
    set_named_security_info.argtypes = (
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    )
    set_named_security_info.restype = wintypes.DWORD
    local_free = kernel32.LocalFree
    local_free.argtypes = (ctypes.c_void_p,)
    local_free.restype = ctypes.c_void_p

    result = get_named_security_info(
        os.fspath(path),
        1,  # SE_FILE_OBJECT
        0x00000004,  # DACL_SECURITY_INFORMATION
        None,
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(security_descriptor),
    )
    if result:
        raise AdministrationConflictError(
            "restored destination access descriptor could not be read"
        ) from ctypes.WinError(result)  # type: ignore[attr-defined]
    try:
        result = set_named_security_info(
            os.fspath(path),
            1,  # SE_FILE_OBJECT
            0x00000004 | 0x20000000,
            # DACL_SECURITY_INFORMATION | UNPROTECTED_DACL_SECURITY_INFORMATION
            None,
            None,
            dacl,
            None,
        )
        if result:
            raise AdministrationConflictError(
                "restored destination could not inherit collection.media access"
            ) from ctypes.WinError(result)  # type: ignore[attr-defined]
    finally:
        local_free(security_descriptor)


def _copy_to_staging(
    *,
    source: Path,
    staged: Path,
    expected_size: int,
    expected_sha256: str,
) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        dir=staged.parent,
        prefix=".part-",
    )
    temporary = Path(temporary_name)
    try:
        digest = hashlib.sha256()
        copied = 0
        with (
            _safe_open_read(source) as source_handle,
            os.fdopen(descriptor, "wb", closefd=True) as target_handle,
        ):
            descriptor = -1
            while True:
                chunk = source_handle.read(1024 * 1024)
                if not chunk:
                    break
                target_handle.write(chunk)
                digest.update(chunk)
                copied += len(chunk)
                if copied > expected_size:
                    raise AdministrationConflictError(
                        "recovery source exceeded its expected size while copying"
                    )
            target_handle.flush()
            os.fsync(target_handle.fileno())
        if copied != expected_size or digest.hexdigest() != expected_sha256:
            raise AdministrationConflictError("recovery source changed while copying")
        try:
            os.link(temporary, staged)
        except FileExistsError:
            _require_file_digest(
                staged,
                expected_size=expected_size,
                expected_sha256=expected_sha256,
                label="concurrent staged recovery file",
            )
        fsync_directory(staged.parent)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _prepare_recovery_staging(
    paths: LocalAnkiProfilePaths,
    *,
    manifest_sha256: str,
) -> Path:
    root = paths.profile_dir / _RECOVERY_STAGING_DIRECTORY_NAME
    _create_or_require_private_directory(root, parent=paths.profile_dir)
    if (
        root.stat(follow_symlinks=False).st_dev
        != paths.media_dir.stat(follow_symlinks=False).st_dev
    ):
        raise AdministrationConflictError(
            "recovery staging and live media must share a filesystem"
        )
    staging = root / manifest_sha256
    _create_or_require_private_directory(staging, parent=root)
    for child in staging.iterdir():
        metadata = child.stat(follow_symlinks=False)
        if not stat.S_ISREG(metadata.st_mode):
            raise AdministrationConflictError(
                "recovery staging contains an unexpected non-regular entry"
            )
        if child.name.startswith(".part-"):
            child.unlink()
            continue
        if _SHA256_RE.fullmatch(child.name) is None:
            raise AdministrationConflictError(
                "recovery staging contains an unexpected entry"
            )
    fsync_directory(staging)
    return staging


def _create_or_require_private_directory(path: Path, *, parent: Path) -> None:
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    candidate = _safe_directory(path, label="recovery staging")
    if candidate.parent != parent:
        raise AdministrationConflictError("recovery staging path is invalid")


def _cleanup_recovery_staging(
    paths: LocalAnkiProfilePaths,
    staging: Path,
) -> None:
    for child in staging.iterdir():
        metadata = child.stat(follow_symlinks=False)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or _SHA256_RE.fullmatch(child.name) is None
        ):
            raise AdministrationConflictError(
                "recovery staging contains an unexpected entry during cleanup"
            )
        child.unlink()
    fsync_directory(staging)
    try:
        staging.rmdir()
    except OSError:
        return
    root = paths.profile_dir / _RECOVERY_STAGING_DIRECTORY_NAME
    fsync_directory(root)
    try:
        root.rmdir()
    except OSError:
        pass
    else:
        fsync_directory(paths.profile_dir)


def _staging_name(filename: str) -> str:
    return hashlib.sha256(filename.encode("utf-8")).hexdigest()


def _ensure_media_scan_signal(media_dir: Path, *, previous_dir_mod: int) -> None:
    metadata = media_dir.stat(follow_symlinks=False)
    if metadata.st_mtime_ns // 1_000_000 != previous_dir_mod:
        return
    desired_ns = (previous_dir_mod + 1) * 1_000_000
    timestamps = (metadata.st_atime_ns, desired_ns)
    if os.name == "nt":
        # Windows Python does not expose follow_symlinks=False for utime. The
        # directory was already resolved and rejected if it was a reparse point.
        os.utime(media_dir, ns=timestamps)
    else:
        os.utime(media_dir, ns=timestamps, follow_symlinks=False)
    fsync_directory(media_dir)
    updated = media_dir.stat(follow_symlinks=False)
    if updated.st_mtime_ns // 1_000_000 == previous_dir_mod:
        raise AdministrationConflictError(
            "live media directory mtime could not signal Anki's media scanner"
        )


def _safe_open_read(path: Path) -> BinaryIO:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    return os.fdopen(descriptor, "rb", closefd=True)


def _require_file_digest(
    path: Path,
    *,
    expected_size: int,
    expected_sha256: str,
    label: str,
) -> None:
    _safe_regular_file(path, label=label)
    _, actual_sha256, actual_size = _file_digests(path)
    if actual_size != expected_size or actual_sha256 != expected_sha256:
        raise AdministrationConflictError(
            f"{label} does not match its expected size and SHA-256: {path.name!r}"
        )


def _file_digests(path: Path) -> tuple[str, str, int]:
    before = path.stat(follow_symlinks=False)
    sha1 = hashlib.sha1(usedforsecurity=False)
    sha256 = hashlib.sha256()
    size = 0
    with _safe_open_read(path) as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > _MAX_SYNCABLE_MEDIA_FILE_BYTES:
                raise AdministrationValidationError(
                    f"media file exceeds the recovery size limit: {path.name!r}"
                )
            sha1.update(chunk)
            sha256.update(chunk)
    after = path.stat(follow_symlinks=False)
    if (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    ) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        raise AdministrationConflictError(
            f"media file changed while hashing: {path.name!r}"
        )
    return sha1.hexdigest(), sha256.hexdigest(), size


def _with_manifest_digest(
    manifest: LocalMediaRecoveryManifest,
) -> LocalMediaRecoveryManifest:
    return LocalMediaRecoveryManifest(
        profile_dir=manifest.profile_dir,
        collection_identity=manifest.collection_identity,
        baseline=manifest.baseline,
        entries=manifest.entries,
        manifest_sha256=_sha256_json(manifest.payload(include_digest=False)),
    )


def _validate_manifest(manifest: LocalMediaRecoveryManifest) -> None:
    if manifest.schema_version != MANIFEST_SCHEMA_VERSION:
        raise AdministrationValidationError("unsupported recovery manifest schema")
    expected = _sha256_json(manifest.payload(include_digest=False))
    if manifest.manifest_sha256 != expected:
        raise AdministrationValidationError("recovery manifest digest is invalid")
    if not manifest.entries:
        raise AdministrationValidationError("recovery manifest must not be empty")
    names = [entry.filename for entry in manifest.entries]
    if names != sorted(names) or len(names) != len(set(names)):
        raise AdministrationValidationError(
            "recovery manifest entries must be uniquely sorted"
        )
    _require_no_casefold_collisions(names, label="recovery manifest")
    for entry in manifest.entries:
        _safe_media_filename(entry.filename)
        _required_size(entry.size)
        _required_sha1(entry.sha1, "manifest SHA-1")
        _required_sha256(entry.sha256, "manifest SHA-256")
        if not entry.provenance:
            raise AdministrationValidationError("manifest provenance must be nonempty")


def _receipt(
    *,
    operation: str,
    status: str,
    manifest: LocalMediaRecoveryManifest,
    restored_count: int,
    already_present_count: int,
    database: _MediaDatabaseInventory,
    predicted_additions: tuple[str, ...] = (),
) -> LocalMediaRecoveryReceipt:
    identity_digest = _sha256_json(manifest.collection_identity.payload())
    files_digest = _sha256_json(
        [[entry.filename, entry.size, entry.sha256] for entry in manifest.entries]
    )
    value = LocalMediaRecoveryReceipt(
        operation=operation,
        status=status,
        manifest_sha256=manifest.manifest_sha256,
        collection_identity_sha256=identity_digest,
        files_sha256=files_digest,
        entry_count=len(manifest.entries),
        restored_count=restored_count,
        already_present_count=already_present_count,
        predicted_additions=predicted_additions,
        observed_dirty_additions=database.dirty_additions,
        observed_dirty_deletions=database.dirty_deletions,
        receipt_sha256="",
    )
    return LocalMediaRecoveryReceipt(
        operation=value.operation,
        status=value.status,
        manifest_sha256=value.manifest_sha256,
        collection_identity_sha256=value.collection_identity_sha256,
        files_sha256=value.files_sha256,
        entry_count=value.entry_count,
        restored_count=value.restored_count,
        already_present_count=value.already_present_count,
        predicted_additions=value.predicted_additions,
        observed_dirty_additions=value.observed_dirty_additions,
        observed_dirty_deletions=value.observed_dirty_deletions,
        receipt_sha256=_sha256_json(value.payload(include_digest=False)),
    )


def _provenance_from_payload(payload: object) -> MediaSourceProvenance:
    raw = _exact_mapping(
        payload,
        {"container_sha256", "kind", "label"},
        "source provenance",
    )
    container = raw["container_sha256"]
    value = MediaSourceProvenance(
        kind=_required_text(raw["kind"], "provenance kind"),
        label=_required_text(raw["label"], "provenance label"),
        container_sha256=(
            None
            if container is None
            else _required_sha256(container, "provenance container SHA-256")
        ),
    )
    _validate_provenance(value)
    return value


def _validate_provenance(value: MediaSourceProvenance) -> None:
    if _PROVENANCE_KIND_RE.fullmatch(value.kind) is None:
        raise AdministrationValidationError("invalid provenance kind")
    if (
        not value.label
        or value.label != value.label.strip()
        or len(value.label) > 512
        or any(ord(character) < 32 for character in value.label)
    ):
        raise AdministrationValidationError("invalid provenance label")
    if value.container_sha256 is not None:
        _required_sha256(value.container_sha256, "provenance container SHA-256")


def _safe_media_filename(value: object) -> str:
    try:
        return require_normalized_media_filename(value)
    except ValueError as exc:
        raise AdministrationValidationError(str(exc)) from exc


def _require_no_casefold_collisions(values: Iterable[str], *, label: str) -> None:
    unique = tuple(dict.fromkeys(values))
    seen: dict[str, str] = {}
    for value in unique:
        previous = seen.setdefault(value.casefold(), value)
        if previous != value:
            raise AdministrationConflictError(
                f"{label} contains a case-insensitive filename collision"
            )
    try:
        require_no_casefold_media_collisions(
            value
            for value in unique
            if value.casefold() not in _IGNORED_MEDIA_FILENAMES
        )
    except ValueError as exc:
        raise AdministrationConflictError(
            f"{label} contains a case-insensitive filename collision"
        ) from exc


def _safe_directory(path: Path, *, label: str) -> Path:
    if not path.is_absolute():
        raise AdministrationValidationError(f"{label} path must be absolute")
    candidate = path.absolute()
    try:
        metadata = candidate.stat(follow_symlinks=False)
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise AdministrationValidationError(f"{label} does not exist") from exc
    if resolved != candidate or not stat.S_ISDIR(metadata.st_mode):
        raise AdministrationValidationError(
            f"{label} must be a regular non-symlink directory"
        )
    return candidate


def _safe_regular_file(path: Path, *, label: str) -> Path:
    if not path.is_absolute():
        raise AdministrationValidationError(f"{label} path must be absolute")
    candidate = path.absolute()
    try:
        metadata = candidate.stat(follow_symlinks=False)
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise AdministrationValidationError(f"{label} does not exist") from exc
    if (
        resolved != candidate
        or not stat.S_ISREG(metadata.st_mode)
        or not 0 < metadata.st_size <= _MAX_SQLITE_FILE_BYTES
    ):
        raise AdministrationValidationError(
            f"{label} must be a bounded regular non-symlink file"
        )
    return candidate


def _exact_mapping(
    value: object,
    keys: set[str],
    label: str,
) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or set(value) != keys:
        raise AdministrationValidationError(f"{label} fields are invalid")
    if not all(isinstance(key, str) for key in value):
        raise AdministrationValidationError(f"{label} fields are invalid")
    return value


def _sqlite_type_affinity(declared_type: str) -> str:
    normalized = declared_type.upper()
    if "INT" in normalized:
        return "INTEGER"
    if any(token in normalized for token in ("CHAR", "CLOB", "TEXT")):
        return "TEXT"
    return normalized


def _required_text(value: object, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or any(ord(character) < 32 for character in value)
    ):
        raise AdministrationValidationError(f"{label} must be nonempty text")
    return value


def _required_size(value: object) -> int:
    try:
        return require_syncable_media_size(value)
    except ValueError as exc:
        raise AdministrationValidationError(str(exc)) from exc


def _required_positive_int(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise AdministrationValidationError(f"{label} must be positive")
    return value


def _required_nonnegative_int(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise AdministrationValidationError(f"{label} must be nonnegative")
    return value


def _required_signed_int(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise AdministrationValidationError(f"{label} must be an integer")
    return value


def _required_sha256(value: object, label: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise AdministrationValidationError(f"{label} is invalid")
    return value


def _required_sha1(value: object, label: str) -> str:
    if not isinstance(value, str) or _SHA1_RE.fullmatch(value) is None:
        raise AdministrationValidationError(f"{label} is invalid")
    return value


def _sha256_json(value: object) -> str:
    return hashlib.sha256(_canonical_json_bytes(value)).hexdigest()


def _canonical_json_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _canonical_json_line(value: object) -> bytes:
    return _canonical_json_bytes(value) + b"\n"


def _replace_durable(path: Path, encoded: bytes) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=".anki-media-recovery-evidence-",
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb", closefd=True) as handle:
            descriptor = -1
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        fsync_directory(path.parent)
    except OSError as exc:
        raise AdministrationConflictError(
            "recovery evidence could not be finalized durably"
        ) from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def fsync_directory(path: Path) -> None:
    """Flush one recovery directory after a durable filesystem mutation."""

    if os.name == "nt":
        _flush_windows_directory(path)
        return
    flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise AdministrationConflictError(
            "recovery evidence directory could not be opened durably"
        ) from exc
    try:
        os.fsync(descriptor)
    except OSError as exc:
        raise AdministrationConflictError(
            "recovery evidence directory could not be synchronized durably"
        ) from exc
    finally:
        os.close(descriptor)


@contextmanager
def _hold_windows_database_exclusions(
    databases: tuple[Path, ...],
) -> Iterator[None]:
    """Permit reads while denying other Windows handles write/delete access."""

    import ctypes
    from ctypes import wintypes

    try:
        kernel32 = ctypes.WinDLL(  # type: ignore[attr-defined]
            "kernel32",
            use_last_error=True,
        )
    except (AttributeError, OSError) as exc:
        raise AdministrationBusyError(
            "Windows profile exclusion is unavailable"
        ) from exc
    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    generic_read = 0x80000000
    file_share_read = 0x00000001
    open_existing = 3
    file_attribute_normal = 0x00000080
    open_reparse_point = 0x00200000
    invalid_handle = ctypes.c_void_p(-1).value
    handles: list[object] = []
    try:
        for database in databases:
            handle = kernel32.CreateFileW(
                os.fspath(database),
                generic_read,
                file_share_read,
                None,
                open_existing,
                file_attribute_normal | open_reparse_point,
                None,
            )
            if handle == invalid_handle:
                raise AdministrationBusyError(
                    "Anki profile databases could not be exclusively held"
                )
            handles.append(handle)
        yield
    finally:
        close_failed = False
        for handle in reversed(handles):
            if not bool(kernel32.CloseHandle(handle)):
                close_failed = True
        if close_failed:
            raise AdministrationConflictError(
                "Anki profile database exclusion could not be released"
            )


@contextmanager
def _hold_posix_database_exclusions(
    databases: tuple[Path, ...],
) -> Iterator[None]:
    """Hold whole-file locks not released by our additional read descriptors."""

    import fcntl

    descriptors: list[int] = []
    try:
        for database in databases:
            flags = os.O_RDONLY
            if hasattr(os, "O_CLOEXEC"):
                flags |= os.O_CLOEXEC
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            descriptor = os.open(database, flags)
            descriptors.append(descriptor)
            before = database.stat(follow_symlinks=False)
            opened = os.fstat(descriptor)
            if (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
                raise AdministrationBusyError(
                    "Anki profile database changed while exclusion was acquired"
                )
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    except (OSError, BlockingIOError) as exc:
        raise AdministrationBusyError(
            "Anki profile databases could not be exclusively held"
        ) from exc
    finally:
        close_failed = False
        for descriptor in reversed(descriptors):
            try:
                os.close(descriptor)
            except OSError:
                close_failed = True
        if close_failed:
            raise AdministrationConflictError(
                "Anki profile database exclusion could not be released"
            )


def _flush_windows_directory(path: Path) -> None:
    """Flush NTFS directory metadata using a backup-semantics handle."""

    import ctypes
    from ctypes import wintypes

    try:
        kernel32 = ctypes.WinDLL(  # type: ignore[attr-defined]
            "kernel32",
            use_last_error=True,
        )
    except (AttributeError, OSError) as exc:
        raise AdministrationConflictError(
            "Windows directory synchronization is unavailable"
        ) from exc
    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.FlushFileBuffers.argtypes = (wintypes.HANDLE,)
    kernel32.FlushFileBuffers.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL

    generic_write = 0x40000000
    share_read_write_delete = 0x00000001 | 0x00000002 | 0x00000004
    open_existing = 3
    backup_semantics = 0x02000000
    invalid_handle = ctypes.c_void_p(-1).value
    handle = kernel32.CreateFileW(
        os.fspath(path),
        generic_write,
        share_read_write_delete,
        None,
        open_existing,
        backup_semantics,
        None,
    )
    if handle == invalid_handle:
        raise AdministrationConflictError(
            "recovery evidence directory could not be opened durably on Windows"
        )
    flushed = bool(kernel32.FlushFileBuffers(handle))
    closed = bool(kernel32.CloseHandle(handle))
    if not flushed:
        raise AdministrationConflictError(
            "recovery evidence directory could not be synchronized durably on Windows"
        )
    if not closed:
        raise AdministrationConflictError(
            "recovery evidence directory handle could not be closed on Windows"
        )


def _require_no_database_sidecars(paths: LocalAnkiProfilePaths) -> None:
    existing = [
        path.name for path in _database_sidecars(paths) if os.path.lexists(path)
    ]
    if existing:
        raise AdministrationBusyError(
            "Anki database sidecars remain; close Anki cleanly before recovery: "
            f"{existing!r}"
        )


def _database_sidecars(paths: LocalAnkiProfilePaths) -> tuple[Path, ...]:
    return (
        Path(f"{paths.collection_path}-wal"),
        Path(f"{paths.collection_path}-shm"),
        Path(f"{paths.collection_path}-journal"),
        Path(f"{paths.media_database_path}-wal"),
        Path(f"{paths.media_database_path}-shm"),
        Path(f"{paths.media_database_path}-journal"),
    )


def _windows_processes_from_json(
    raw: bytes,
) -> tuple[tuple[int, str, str | None, str | None], ...]:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        text = raw.decode("utf-8-sig")
    decoded = json.loads(text)
    values = (
        [] if decoded is None else decoded if isinstance(decoded, list) else [decoded]
    )
    result: list[tuple[int, str, str | None, str | None]] = []
    for value in values:
        if not isinstance(value, Mapping):
            raise ValueError("invalid Windows process record")
        process_id = value.get("ProcessId")
        name = value.get("Name")
        executable_path = value.get("ExecutablePath")
        command_line = value.get("CommandLine")
        if (
            not isinstance(process_id, int)
            or isinstance(process_id, bool)
            or not isinstance(name, str)
            or (executable_path is not None and not isinstance(executable_path, str))
            or (command_line is not None and not isinstance(command_line, str))
        ):
            raise ValueError("invalid Windows process record")
        result.append((process_id, name, executable_path, command_line))
    return tuple(result)


def _looks_like_anki_process(
    *,
    name: str,
    executable_path: str | None,
    command_line: str | None,
) -> bool:
    normalized_name = name.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    if normalized_name in {"anki", "anki.exe", "anki-console.exe"}:
        return True
    if normalized_name not in {
        "python",
        "python.exe",
        "pythonw",
        "pythonw.exe",
    }:
        return False
    executable = (executable_path or "").replace("\\", "/").casefold()
    command = (command_line or "").replace("\\", "/").casefold()
    installed_anki_python = (
        "ankiprogramfiles" in executable or "/program files/anki/" in executable
    )
    return (
        "from aqt" in command
        or "import aqt" in command
        or "aqt.run" in command
        or (
            installed_anki_python
            and ("/scripts/anki.exe" in command or "/scripts/ankiw.exe" in command)
        )
    )
