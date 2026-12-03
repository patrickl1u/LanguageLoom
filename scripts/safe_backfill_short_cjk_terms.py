"""Safely add the short CJK lookup table to a corpus SQLite index.

The build happens against a staging copy so the bot can continue reading the
current target database until a validated replacement is atomically installed.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from anki_builder_app.content.corpora.index import (
    SCHEMA_VERSION,
    SHORT_CJK_TERMS_METADATA_KEY,
    ChineseOnlyIndexedCorpusSearcher,
    CorpusSearchSettings,
    ShortCjkTermIndexProgress,
    metadata_value,
    rebuild_short_cjk_terms_index,
    short_cjk_terms_available,
    short_cjk_terms_storage_is_compact,
)

DEFAULT_CHECK_TERM = "\u7a7a\u8179"
DEFAULT_BACKUP_PAGES = 16_384
DEFAULT_BATCH_SIZE = 10_000
DEFAULT_PROGRESS_SECONDS = 30.0


@dataclass(frozen=True)
class SafeBackfillConfig:
    target: Path
    source: Path
    source_immutable: bool
    staging_dir: Path
    backup_dir: Path
    install: bool
    force: bool
    keep_backup: bool
    batch_size: int
    backup_pages: int
    check_terms: tuple[str, ...]
    progress_seconds: float
    install_retries: int
    install_retry_seconds: float
    search_settings: CorpusSearchSettings


@dataclass(frozen=True)
class SafeBackfillResult:
    staging_path: Path
    installed_path: Path | None
    backup_path: Path | None
    examples_seen: int
    term_rows_inserted: int


@dataclass
class BackfillProgressReporter:
    """Print periodic progress and a rolling ETA for committed batches."""

    interval_seconds: float
    _last_elapsed_seconds: float | None = None
    _last_examples_seen: int = 0

    def __call__(self, progress: ShortCjkTermIndexProgress) -> None:
        is_initial = progress.examples_seen == 0
        is_complete = progress.examples_seen >= progress.total_examples
        if (
            not is_initial
            and not is_complete
            and self._last_elapsed_seconds is not None
            and progress.elapsed_seconds - self._last_elapsed_seconds < self.interval_seconds
        ):
            return

        rate = self._rate(progress)
        remaining_examples = max(0, progress.total_examples - progress.examples_seen)
        if remaining_examples == 0:
            eta = format_duration(0)
        else:
            eta = "calculating" if rate <= 0 else format_duration(remaining_examples / rate)
        percent = (
            100.0
            if progress.total_examples == 0
            else progress.examples_seen / progress.total_examples * 100.0
        )
        print(
            "backfill_progress "
            f"examples={progress.examples_seen}/{progress.total_examples} "
            f"percent={percent:.2f} "
            f"short_cjk_terms={progress.term_rows_inserted} "
            f"elapsed={format_duration(progress.elapsed_seconds)} "
            f"rate={rate:.1f}_examples_per_second "
            f"eta={eta}",
            flush=True,
        )
        self._last_elapsed_seconds = progress.elapsed_seconds
        self._last_examples_seen = progress.examples_seen

    def _rate(self, progress: ShortCjkTermIndexProgress) -> float:
        if self._last_elapsed_seconds is None:
            elapsed_seconds = progress.elapsed_seconds
            examples_seen = progress.examples_seen
        else:
            elapsed_seconds = progress.elapsed_seconds - self._last_elapsed_seconds
            examples_seen = progress.examples_seen - self._last_examples_seen
        if elapsed_seconds <= 0:
            return 0.0
        return max(0, examples_seen) / elapsed_seconds


def format_duration(seconds: float) -> str:
    """Format a non-negative duration without wrapping after 24 hours."""

    total_seconds = max(0, round(seconds))
    hours, remainder = divmod(total_seconds, 3_600)
    minutes, remaining_seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{remaining_seconds:02d}"


def main() -> int:
    """Command-line entry point."""

    config = parse_args()
    result = run(config)
    print(
        f"staged={result.staging_path} "
        f"examples={result.examples_seen} "
        f"short_cjk_terms={result.term_rows_inserted}"
    )
    if result.installed_path is not None:
        print(f"installed={result.installed_path}")
    if result.backup_path is not None:
        print(f"previous_target={result.backup_path}")
    return 0


def parse_args() -> SafeBackfillConfig:
    """Return parsed command-line configuration."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", help="Live corpus SQLite path to replace after validation.")
    parser.add_argument(
        "--source",
        help="Clean source SQLite path. Defaults to TARGET for an offline/restored target.",
    )
    parser.add_argument(
        "--source-immutable",
        action="store_true",
        help=(
            "Open SOURCE with SQLite immutable=1. Use only for recovery from a "
            "database whose main file is readable but normal SQLite opens fail."
        ),
    )
    parser.add_argument(
        "--staging-dir",
        help="Directory for the shadow build. Defaults to TARGET's directory.",
    )
    parser.add_argument(
        "--backup-dir",
        help="Directory for the previous live file after install. Defaults to TARGET's directory.",
    )
    parser.add_argument(
        "--install",
        action="store_true",
        help="Atomically replace TARGET after the staged copy validates.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Allow install over a target with SQLite sidecar files.",
    )
    parser.add_argument(
        "--discard-previous-target",
        action="store_true",
        help="Remove the previous target after install instead of keeping a renamed backup.",
    )
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--backup-pages", type=int, default=DEFAULT_BACKUP_PAGES)
    parser.add_argument(
        "--check-term",
        action="append",
        default=[],
        help="Term that must be found in the staged index. Defaults to 空腹.",
    )
    parser.add_argument(
        "--skip-term-check",
        action="store_true",
        help="Validate schema only; do not require a term hit.",
    )
    parser.add_argument(
        "--progress-seconds",
        type=float,
        default=DEFAULT_PROGRESS_SECONDS,
        help="Print committed backfill progress at this interval; 0 prints every batch.",
    )
    parser.add_argument("--install-retries", type=int, default=12)
    parser.add_argument("--install-retry-seconds", type=float, default=5.0)
    args = parser.parse_args()

    target = Path(args.target)
    source = Path(args.source) if args.source else target
    staging_dir = Path(args.staging_dir) if args.staging_dir else target.parent
    backup_dir = Path(args.backup_dir) if args.backup_dir else target.parent
    check_terms = () if args.skip_term_check else tuple(args.check_term or [DEFAULT_CHECK_TERM])
    return SafeBackfillConfig(
        target=target,
        source=source,
        source_immutable=bool(args.source_immutable),
        staging_dir=staging_dir,
        backup_dir=backup_dir,
        install=bool(args.install),
        force=bool(args.force),
        keep_backup=not bool(args.discard_previous_target),
        batch_size=max(1, int(args.batch_size)),
        backup_pages=max(1, int(args.backup_pages)),
        check_terms=check_terms,
        progress_seconds=max(0.0, float(args.progress_seconds)),
        install_retries=max(1, int(args.install_retries)),
        install_retry_seconds=max(0.1, float(args.install_retry_seconds)),
        search_settings=CorpusSearchSettings(
            candidate_limit=100_000,
            query_timeout_seconds=0.0,
            parallelism=1,
            debug=False,
        ),
    )


def run(config: SafeBackfillConfig) -> SafeBackfillResult:
    """Build, validate, and optionally install a short-CJK upgraded index."""

    validate_source(config.source, immutable=config.source_immutable)
    if config.install:
        ensure_target_installable(config.target, force=config.force)
    config.staging_dir.mkdir(parents=True, exist_ok=True)
    config.backup_dir.mkdir(parents=True, exist_ok=True)
    staging_path = staging_path_for(config.target, config.staging_dir)
    if staging_path.exists():
        raise FileExistsError(f"staging path already exists: {staging_path}")

    print(f"snapshot source={config.source} staging={staging_path}", flush=True)
    snapshot_database(config.source, staging_path, pages=config.backup_pages, immutable=config.source_immutable)

    print(f"backfill staging={staging_path}", flush=True)
    stats = rebuild_short_cjk_terms_index(
        staging_path,
        batch_size=config.batch_size,
        progress_callback=BackfillProgressReporter(config.progress_seconds),
    )
    print(f"compact staging={staging_path}", flush=True)
    compact_database(staging_path)
    checkpoint_database(staging_path)
    validate_upgraded_index(
        staging_path,
        check_terms=config.check_terms,
        search_settings=config.search_settings,
    )

    installed_path: Path | None = None
    backup_path: Path | None = None
    if config.install:
        backup_path = install_staged_index(
            staging_path,
            config.target,
            backup_dir=config.backup_dir,
            keep_backup=config.keep_backup,
            force=config.force,
            retries=config.install_retries,
            retry_seconds=config.install_retry_seconds,
        )
        installed_path = config.target

    return SafeBackfillResult(
        staging_path=staging_path,
        installed_path=installed_path,
        backup_path=backup_path,
        examples_seen=stats.examples_seen,
        term_rows_inserted=stats.term_rows_inserted,
    )


def validate_source(path: Path, *, immutable: bool = False) -> None:
    """Fail fast when the source is not a readable corpus index."""

    if not path.exists():
        raise FileNotFoundError(path)
    connection = connect_read_only(path, immutable=immutable)
    try:
        has_examples = connection.execute(
            """
            SELECT 1
            FROM sqlite_master
            WHERE type = 'table' AND name = 'examples'
            """
        ).fetchone()
        if has_examples is None:
            raise ValueError(f"{path} is missing the examples table")
        metadata_value(connection, "fts_trigram")
    finally:
        connection.close()


def snapshot_database(source: Path, destination: Path, *, pages: int, immutable: bool = False) -> None:
    """Copy a consistent SQLite snapshot without mutating the source DB."""

    source_connection = connect_read_only(source, immutable=immutable)
    destination_connection = sqlite3.connect(destination)
    try:
        source_connection.backup(destination_connection, pages=pages, sleep=0.05)
        destination_connection.commit()
    finally:
        destination_connection.close()
        source_connection.close()


def validate_upgraded_index(
    path: Path,
    *,
    check_terms: tuple[str, ...],
    search_settings: CorpusSearchSettings,
) -> None:
    """Ensure the staged DB is complete before it can be installed."""

    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    try:
        schema_version = metadata_value(connection, "schema_version")
        short_metadata = metadata_value(connection, SHORT_CJK_TERMS_METADATA_KEY)
        if schema_version != str(SCHEMA_VERSION):
            raise ValueError(f"{path} has schema_version={schema_version}, expected {SCHEMA_VERSION}")
        if short_metadata != "1":
            raise ValueError(f"{path} has {SHORT_CJK_TERMS_METADATA_KEY}={short_metadata}, expected 1")
        if not short_cjk_terms_available(connection):
            raise ValueError(f"{path} is missing a usable short_cjk_terms table")
        if not short_cjk_terms_storage_is_compact(connection):
            raise ValueError(f"{path} short_cjk_terms table is not using the compact keyed layout")
        legacy_short_index = connection.execute(
            """
            SELECT 1
            FROM sqlite_master
            WHERE type = 'index' AND name = 'idx_short_cjk_terms_term'
            """
        ).fetchone()
        if legacy_short_index is not None:
            raise ValueError(f"{path} still has legacy idx_short_cjk_terms_term")
    finally:
        connection.close()

    searcher = ChineseOnlyIndexedCorpusSearcher(path, search_settings)
    for term in check_terms:
        if not searcher.search(term, limit=1):
            raise ValueError(f"{path} did not return a validation hit for {term!r}")


def checkpoint_database(path: Path) -> None:
    """Move any WAL content into the main DB before installing the file."""

    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.commit()
    finally:
        connection.close()


def compact_database(path: Path) -> None:
    """Reclaim free pages in a staged database after rebuilding large tables."""

    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.execute("VACUUM")
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        connection.close()


def install_staged_index(
    staging_path: Path,
    target: Path,
    *,
    backup_dir: Path,
    keep_backup: bool,
    force: bool,
    retries: int,
    retry_seconds: float,
) -> Path | None:
    """Atomically install the staged DB, retaining the previous target by default."""

    sidecars = existing_sidecars(target)
    if sidecars and not force:
        details = ", ".join(str(path) for path in sidecars)
        raise RuntimeError(
            "target has SQLite sidecar files; restart the bot with "
            "CORPUS_SEARCH_IMMUTABLE_INDEXES=1 or pause it for the swap, "
            f"then retry. Sidecars: {details}"
        )

    backup_path = backup_path_for(target, backup_dir)
    for attempt in range(1, retries + 1):
        try:
            if keep_backup and target.exists():
                os.replace(target, backup_path)
                move_sidecars(target, backup_path)
            elif target.exists():
                target.unlink()
                remove_sidecars(target)
            os.replace(staging_path, target)
            remove_sidecars(staging_path)
            return backup_path if keep_backup else None
        except OSError:
            if attempt >= retries:
                raise
            time.sleep(retry_seconds)
    return backup_path if keep_backup else None


def ensure_target_installable(target: Path, *, force: bool) -> None:
    """Fail before expensive work when target sidecars make install unsafe."""

    sidecars = existing_sidecars(target)
    if sidecars and not force:
        details = ", ".join(str(path) for path in sidecars)
        raise RuntimeError(
            "target has SQLite sidecar files; restart the bot with "
            "CORPUS_SEARCH_IMMUTABLE_INDEXES=1 or pause it for the swap, "
            f"then retry. Sidecars: {details}"
        )


def connect_read_only(path: Path, *, immutable: bool = False) -> sqlite3.Connection:
    """Open a SQLite database in read-only mode."""

    immutable_arg = "&immutable=1" if immutable else ""
    uri = f"file:{quote(str(path.resolve()))}?mode=ro{immutable_arg}"
    connection = sqlite3.connect(uri, uri=True, timeout=30.0)
    connection.row_factory = sqlite3.Row
    return connection


def staging_path_for(target: Path, staging_dir: Path) -> Path:
    """Return a unique staging path on the target filesystem."""

    stamp = timestamp_suffix()
    return staging_dir / f".{target.name}.short-cjk-{stamp}.staging"


def backup_path_for(target: Path, backup_dir: Path) -> Path:
    """Return a unique backup path for the pre-install target file."""

    stamp = timestamp_suffix()
    return backup_dir / f"{target.name}.pre-short-cjk-{stamp}.bak"


def timestamp_suffix() -> str:
    """Return a process-specific timestamp for generated paths."""

    return f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"


def existing_sidecars(path: Path) -> list[Path]:
    """Return SQLite sidecar files currently present next to a DB path."""

    return [sidecar for sidecar in sidecar_paths(path) if sidecar.exists()]


def remove_sidecars(path: Path) -> None:
    """Remove sidecars for a DB path when present."""

    for sidecar in existing_sidecars(path):
        sidecar.unlink()


def move_sidecars(source: Path, destination: Path) -> None:
    """Rename sidecars alongside a renamed main DB file."""

    for source_sidecar, destination_sidecar in zip(sidecar_paths(source), sidecar_paths(destination), strict=True):
        if source_sidecar.exists():
            os.replace(source_sidecar, destination_sidecar)


def sidecar_paths(path: Path) -> tuple[Path, Path, Path]:
    """Return common SQLite sidecar paths for a DB path."""

    return (
        Path(f"{path}-wal"),
        Path(f"{path}-shm"),
        Path(f"{path}-journal"),
    )


if __name__ == "__main__":
    raise SystemExit(main())
