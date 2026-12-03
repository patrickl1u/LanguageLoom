"""Create a bounded, WAL-consistent copy of one runtime SQLite database."""

from __future__ import annotations

import argparse
import os
import sqlite3
import stat
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Sequence


BACKUP_PAGE_BATCH = 1_024
BACKUP_SLEEP_SECONDS = 0.05
BACKUP_TIMEOUT_SECONDS = 120.0
MAX_SOURCE_BYTES = 2 * 1024 * 1024 * 1024
ANKI_COLLECTION_FILENAME = "collection.anki2"
ANKI_INTEGRITY_TABLES = ("col", "notes", "cards")
SQLITE_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def copy_runtime_sqlite(
    source_path: Path,
    destination_path: Path,
    *,
    timeout_seconds: float = BACKUP_TIMEOUT_SECONDS,
    immutable_source: bool = False,
    anki_collection: bool = False,
    destination_mode: int = 0o600,
) -> None:
    """Atomically create a consistent destination without altering source."""

    if not 0.0 < timeout_seconds <= BACKUP_TIMEOUT_SECONDS:
        raise ValueError("runtime SQLite backup timeout is invalid")
    if type(immutable_source) is not bool:
        raise ValueError("runtime SQLite immutable-source flag is invalid")
    if type(anki_collection) is not bool:
        raise ValueError("runtime SQLite Anki-collection flag is invalid")
    if type(destination_mode) is not int or destination_mode not in {0o600, 0o640}:
        raise ValueError("runtime SQLite destination mode is invalid")
    source = _safe_existing_file(source_path, label="source")
    destination = _safe_new_destination(destination_path)
    if source == destination:
        raise ValueError("runtime SQLite source and destination must differ")
    source_stat = source.stat(follow_symlinks=False)
    if not 0 < source_stat.st_size <= MAX_SOURCE_BYTES:
        raise ValueError("runtime SQLite source size is invalid")
    if immutable_source:
        _require_no_sqlite_sidecars(source)

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    started = time.monotonic()

    def require_within_deadline(
        _status: int,
        _remaining: int,
        _total: int,
    ) -> None:
        if time.monotonic() - started > timeout_seconds:
            raise TimeoutError("runtime SQLite backup exceeded its deadline")

    try:
        immutable_argument = "&immutable=1" if immutable_source else ""
        source_uri = f"{source.as_uri()}?mode=ro{immutable_argument}"
        with (
            closing(
                sqlite3.connect(
                    source_uri,
                    uri=True,
                    timeout=min(timeout_seconds, 30.0),
                )
            ) as source_connection,
            closing(
                sqlite3.connect(
                    temporary,
                    timeout=min(timeout_seconds, 30.0),
                )
            ) as destination_connection,
        ):
            source_connection.execute("PRAGMA query_only = ON")
            source_connection.backup(
                destination_connection,
                pages=BACKUP_PAGE_BATCH,
                progress=require_within_deadline,
                sleep=BACKUP_SLEEP_SECONDS,
            )
            destination_connection.commit()
            _require_destination_integrity(
                destination_connection,
                anki_collection=anki_collection,
            )
        current_stat = source.stat(follow_symlinks=False)
        if (
            current_stat.st_dev,
            current_stat.st_ino,
            current_stat.st_size,
            current_stat.st_mtime_ns,
        ) != (
            source_stat.st_dev,
            source_stat.st_ino,
            source_stat.st_size,
            source_stat.st_mtime_ns,
        ):
            raise RuntimeError("runtime SQLite source changed identity during backup")
        if immutable_source:
            _require_no_sqlite_sidecars(source)
        temporary.chmod(destination_mode)
        os.link(temporary, destination)
    except sqlite3.Error as error:
        raise RuntimeError(
            "unable to create a consistent runtime SQLite backup"
        ) from error
    finally:
        temporary.unlink(missing_ok=True)


def copy_anki_profile_collection(
    source_root: Path,
    expected_profile_name: str,
    destination_path: Path,
    *,
    timeout_seconds: float = BACKUP_TIMEOUT_SECONDS,
    immutable_source: bool = False,
    group_readable_destination: bool = False,
) -> None:
    """Copy one exact profile collection below a trusted read-only root.

    ``immutable_source`` is only safe when the profile has no possible writer.
    ``group_readable_destination`` exposes only the isolated copy to a same-pod
    reader that already holds the copier's group as a supplemental group.
    """

    if type(group_readable_destination) is not bool:
        raise ValueError("Anki snapshot group-readable flag is invalid")
    root = _safe_existing_directory(source_root, label="source root")
    profile_name = _safe_profile_name(expected_profile_name)
    profile = _safe_existing_directory(root / profile_name, label="profile")
    if profile.parent != root:
        raise ValueError("Anki profile path escaped the source root")
    copy_runtime_sqlite(
        profile / ANKI_COLLECTION_FILENAME,
        destination_path,
        timeout_seconds=timeout_seconds,
        immutable_source=immutable_source,
        anki_collection=True,
        destination_mode=0o640 if group_readable_destination else 0o600,
    )


def _require_no_sqlite_sidecars(source: Path) -> None:
    for suffix in SQLITE_SIDECAR_SUFFIXES:
        sidecar = source.with_name(source.name + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            raise ValueError(
                "immutable runtime SQLite source has a journal or WAL sidecar"
            )


def _require_destination_integrity(
    connection: sqlite3.Connection,
    *,
    anki_collection: bool,
) -> None:
    if not anki_collection:
        integrity = connection.execute("PRAGMA quick_check").fetchall()
        if integrity != [("ok",)]:
            raise RuntimeError("runtime SQLite backup failed integrity check")
        return

    connection.create_collation("unicase", _reject_anki_unicase_use)
    tables = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    scoped_tables = tuple(
        table for table in ANKI_INTEGRITY_TABLES if table in tables
    )
    if not scoped_tables:
        integrity = connection.execute("PRAGMA quick_check").fetchall()
        if integrity != [("ok",)]:
            raise RuntimeError("Anki SQLite backup failed integrity check")
        return
    for table in scoped_tables:
        integrity = connection.execute(f"PRAGMA quick_check('{table}')").fetchall()
        if integrity != [("ok",)]:
            raise RuntimeError(f"Anki SQLite backup {table} integrity check failed")


def _reject_anki_unicase_use(_left: str, _right: str) -> int:
    raise RuntimeError("standalone snapshot copier cannot compare Anki unicase text")


def _safe_existing_file(path: Path, *, label: str) -> Path:
    candidate = path.absolute()
    try:
        resolved = candidate.resolve(strict=True)
        metadata = candidate.stat(follow_symlinks=False)
    except FileNotFoundError as error:
        raise FileNotFoundError(
            f"runtime SQLite {label} file does not exist"
        ) from error
    if resolved != candidate or not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"runtime SQLite {label} must be a regular non-symlink file")
    return candidate


def _safe_new_destination(path: Path) -> Path:
    candidate = path.absolute()
    parent = candidate.parent
    try:
        resolved_parent = parent.resolve(strict=True)
    except FileNotFoundError as error:
        raise FileNotFoundError(
            "runtime SQLite destination directory does not exist"
        ) from error
    if resolved_parent != parent or not parent.is_dir():
        raise ValueError("runtime SQLite destination directory is unsafe")
    if candidate.exists() or candidate.is_symlink():
        raise FileExistsError("refusing to overwrite runtime SQLite destination")
    return candidate


def _safe_existing_directory(path: Path, *, label: str) -> Path:
    if not path.is_absolute():
        raise ValueError(f"runtime SQLite {label} must be absolute")
    candidate = path.absolute()
    try:
        resolved = candidate.resolve(strict=True)
        metadata = candidate.stat(follow_symlinks=False)
    except FileNotFoundError as error:
        raise FileNotFoundError(
            f"runtime SQLite {label} directory does not exist"
        ) from error
    if resolved != candidate or not stat.S_ISDIR(metadata.st_mode):
        raise ValueError(f"runtime SQLite {label} must be a non-symlink directory")
    return candidate


def _safe_profile_name(value: str) -> str:
    cleaned = value.strip()
    if (
        not cleaned
        or cleaned != value
        or cleaned in {".", ".."}
        or "/" in cleaned
        or "\\" in cleaned
        or "\x00" in cleaned
        or len(cleaned.encode("utf-8")) > 255
        or Path(cleaned).name != cleaned
    ):
        raise ValueError("Anki profile name is unsafe")
    return cleaned


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--source", type=Path)
    source.add_argument("--source-root", type=Path)
    parser.add_argument("--expected-profile-name", default="")
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--immutable-source", action="store_true")
    parser.add_argument("--group-readable-destination", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Create the requested database copy."""

    args = _parser().parse_args(argv)
    if args.source_root is not None:
        if not args.expected_profile_name:
            raise SystemExit("--source-root requires --expected-profile-name")
        copy_anki_profile_collection(
            args.source_root,
            args.expected_profile_name,
            args.destination,
            immutable_source=args.immutable_source,
            group_readable_destination=args.group_readable_destination,
        )
    else:
        if args.expected_profile_name:
            raise SystemExit("--expected-profile-name is only valid with --source-root")
        if args.immutable_source:
            raise SystemExit("--immutable-source is only valid with --source-root")
        if args.group_readable_destination:
            raise SystemExit(
                "--group-readable-destination is only valid with --source-root"
            )
        copy_runtime_sqlite(args.source, args.destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
