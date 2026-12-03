"""Create, verify, and atomically install the active corpus release."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import threading
import time
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence, TypeGuard

from anki_builder_app.content.corpora.release_contract import (
    ACTIVE_CORPUS_FILES,
    MANIFEST_FILENAME,
    MANIFEST_FORMAT_VERSION,
)


ProgressSink = Callable[[str], None]
_DEFAULT_HEARTBEAT_SECONDS = 30.0


@dataclass(frozen=True)
class CorpusFileInspection:
    """Verified metadata for one immutable corpus file."""

    name: str
    bytes: int
    sha256: str
    required_schema: dict[str, list[str]]
    identity: tuple[int, int, int]


@dataclass(frozen=True)
class CorpusManifestEntry:
    """Validated source identity for one required corpus file."""

    name: str
    bytes: int
    sha256: str
    required_schema: dict[str, list[str]]


class ProgressReporter:
    """Emit bounded progress while long SQLite and checksum phases run."""

    def __init__(
        self,
        sink: ProgressSink | None,
        *,
        heartbeat_seconds: float = _DEFAULT_HEARTBEAT_SECONDS,
    ) -> None:
        if heartbeat_seconds <= 0:
            raise ValueError("heartbeat_seconds must be positive")
        self._sink = sink
        self._heartbeat_seconds = heartbeat_seconds

    def emit(self, message: str) -> None:
        if self._sink is not None:
            self._sink(f"[corpus-release] {message}")

    @contextmanager
    def phase(self, label: str) -> Iterator[None]:
        """Report phase start, heartbeats, and completion or failure."""

        started_at = time.monotonic()
        self.emit(f"{label}: started")
        stop = threading.Event()

        def heartbeat() -> None:
            while not stop.wait(self._heartbeat_seconds):
                elapsed = int(time.monotonic() - started_at)
                self.emit(f"{label}: still running ({elapsed}s elapsed)")

        worker: threading.Thread | None = None
        if self._sink is not None:
            worker = threading.Thread(target=heartbeat, daemon=True)
            worker.start()
        succeeded = False
        try:
            yield
            succeeded = True
        finally:
            stop.set()
            if worker is not None:
                worker.join()
            elapsed = int(time.monotonic() - started_at)
            state = "completed" if succeeded else "failed"
            self.emit(f"{label}: {state} ({elapsed}s elapsed)")


def create_manifest(
    source_dir: Path,
    output_path: Path,
    *,
    progress: ProgressSink | None = None,
) -> dict[str, Any]:
    """Validate and hash the six active corpus databases."""

    source = source_dir.resolve()
    output = output_path.resolve()
    reporter = ProgressReporter(progress)
    if not source.is_dir():
        raise FileNotFoundError(f"corpus source directory not found: {source}")
    if output.exists():
        raise FileExistsError(f"refusing to overwrite corpus manifest: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)

    active_files = sorted(ACTIVE_CORPUS_FILES.items())
    files = []
    for index, (name, required_schema) in enumerate(active_files, start=1):
        files.append(
            _validate_source_corpus_file(
                source / name,
                name,
                required_schema,
                reporter=reporter,
                position=index,
                total=len(active_files),
            )
        )
    _verify_inspections_stable(source, files)
    document = {
        "format_version": MANIFEST_FORMAT_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "total_bytes": sum(item.bytes for item in files),
        "files": [
            {
                "name": item.name,
                "bytes": item.bytes,
                "sha256": item.sha256,
                "required_schema": item.required_schema,
            }
            for item in files
        ],
    }
    temporary = output.with_name(f".{output.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(document, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, output)
        reporter.emit(f"manifest written atomically: {output}")
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return document


def verify_release(
    directory: Path,
    manifest_path: Path,
    *,
    progress: ProgressSink | None = None,
) -> dict[str, Any]:
    """Verify transfer identity against a source-validated immutable manifest."""

    release_dir = directory.resolve()
    manifest = manifest_path.resolve()
    reporter = ProgressReporter(progress)
    if not release_dir.is_dir():
        raise FileNotFoundError(f"corpus release directory not found: {release_dir}")
    if not manifest.is_file():
        raise FileNotFoundError(f"corpus manifest not found: {manifest}")
    document = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError("corpus manifest must be a JSON object")
    if document.get("format_version") != MANIFEST_FORMAT_VERSION:
        raise ValueError("corpus manifest version is unsupported")
    entries = document.get("files")
    if not isinstance(entries, list):
        raise ValueError("corpus manifest files must be a list")
    manifest_entries = _validated_manifest_entries(entries)
    expected_total_bytes = sum(entry.bytes for entry in manifest_entries)
    if document.get("total_bytes") != expected_total_bytes:
        raise ValueError("corpus release total size does not match manifest")
    inspected = []
    for index, entry in enumerate(manifest_entries, start=1):
        item = _verify_transferred_corpus_file(
            release_dir / entry.name,
            entry.name,
            expected_bytes=entry.bytes,
            expected_sha256=entry.sha256,
            manifest_schema=entry.required_schema,
            reporter=reporter,
            position=index,
            total=len(manifest_entries),
        )
        inspected.append(item)
    _verify_inspections_stable(release_dir, inspected)
    total_bytes = sum(item.bytes for item in inspected)
    reporter.emit(
        "release identity verified against source validation: "
        f"{len(inspected)} files, {total_bytes} bytes"
    )
    return document


def install_initial_release(
    incoming_dir: Path,
    current_dir: Path,
    *,
    manifest_name: str = MANIFEST_FILENAME,
    progress: ProgressSink | None = None,
) -> dict[str, Any]:
    """Verify and atomically publish the first corpus release on one filesystem."""

    incoming = incoming_dir.resolve()
    current = current_dir.resolve()
    if (
        not manifest_name
        or Path(manifest_name).name != manifest_name
        or manifest_name in {".", ".."}
    ):
        raise ValueError("corpus manifest name must be one filename")
    if incoming == current:
        raise ValueError("incoming and current corpus directories must be distinct")
    if incoming.parent != current.parent:
        raise ValueError("incoming and current corpus directories must be siblings")
    if current.exists():
        raise FileExistsError(
            f"refusing to replace an installed corpus release: {current}"
        )
    reporter = ProgressReporter(progress)
    document = verify_release(
        incoming,
        incoming / manifest_name,
        progress=progress,
    )
    reporter.emit(f"publishing verified release: {incoming} -> {current}")
    os.replace(incoming, current)
    reporter.emit(f"release published atomically: {current}")
    return document


def inspect_release_storage(root: Path) -> dict[str, Any]:
    """Return non-sensitive file inventory for transfer diagnostics."""

    storage_root = root.resolve()
    if not storage_root.is_dir():
        raise FileNotFoundError(f"corpus storage root not found: {storage_root}")
    directories: dict[str, dict[str, Any]] = {}
    for directory_name in ("incoming", "current"):
        directory = storage_root / directory_name
        if not directory.exists():
            directories[directory_name] = {"exists": False, "files": []}
            continue
        if not directory.is_dir():
            raise NotADirectoryError(
                f"corpus release path is not a directory: {directory}"
            )
        files = []
        for path in sorted(directory.iterdir(), key=lambda item: item.name):
            if path.is_file():
                files.append({"name": path.name, "bytes": path.stat().st_size})
        directories[directory_name] = {"exists": True, "files": files}
    return {"root": str(storage_root), "directories": directories}


def _validated_manifest_entries(entries: list[Any]) -> tuple[CorpusManifestEntry, ...]:
    names = [entry.get("name") for entry in entries if isinstance(entry, dict)]
    if names != sorted(ACTIVE_CORPUS_FILES):
        raise ValueError("corpus manifest does not contain the exact active file set")
    validated = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("corpus manifest file entry must be an object")
        name = str(entry["name"])
        expected_bytes = entry.get("bytes")
        if (
            not isinstance(expected_bytes, int)
            or isinstance(expected_bytes, bool)
            or expected_bytes < 0
        ):
            raise ValueError(f"corpus manifest file size is invalid: {name}")
        expected_sha256 = entry.get("sha256")
        if not _is_sha256(expected_sha256):
            raise ValueError(f"corpus manifest file checksum is invalid: {name}")
        validated.append(
            CorpusManifestEntry(
                name=name,
                bytes=expected_bytes,
                sha256=expected_sha256,
                required_schema=_validated_manifest_schema(entry, name),
            )
        )
    return tuple(validated)


def _is_sha256(value: object) -> TypeGuard[str]:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _validated_manifest_schema(
    entry: dict[str, Any],
    name: str,
) -> dict[str, list[str]]:
    raw_schema = entry.get("required_schema")
    required_schema = ACTIVE_CORPUS_FILES[name]
    if not isinstance(raw_schema, dict) or set(raw_schema) != set(required_schema):
        raise ValueError(f"corpus file schema does not match manifest: {name}")
    schema: dict[str, list[str]] = {}
    for table, required_columns in required_schema.items():
        raw_columns = raw_schema.get(table)
        if not isinstance(raw_columns, list) or any(
            not isinstance(column, str) for column in raw_columns
        ):
            raise ValueError(f"corpus file schema does not match manifest: {name}")
        missing = [column for column in required_columns if column not in raw_columns]
        if missing:
            raise ValueError(f"corpus file schema does not match manifest: {name}")
        schema[table] = list(raw_columns)
    return schema


def _verify_transferred_corpus_file(
    path: Path,
    name: str,
    *,
    expected_bytes: int,
    expected_sha256: str,
    manifest_schema: dict[str, list[str]],
    reporter: ProgressReporter,
    position: int,
    total: int,
) -> CorpusFileInspection:
    if not path.is_file():
        raise FileNotFoundError(f"active corpus file not found: {path}")
    initial_stat = path.stat()
    if initial_stat.st_size != expected_bytes:
        raise ValueError(f"corpus file size does not match manifest: {name}")
    label = f"file {position}/{total} {name}"
    with reporter.phase(f"{label} SHA-256 transfer identity"):
        checksum = _sha256(path)
    final_stat = path.stat()
    _raise_if_file_changed(initial_stat, final_stat, name)
    if checksum != expected_sha256:
        raise ValueError(f"corpus file checksum does not match manifest: {name}")
    return CorpusFileInspection(
        name=name,
        bytes=final_stat.st_size,
        sha256=checksum,
        required_schema=manifest_schema,
        identity=_stat_identity(final_stat),
    )


def _validate_source_corpus_file(
    path: Path,
    name: str,
    required_schema: dict[str, tuple[str, ...]],
    *,
    reporter: ProgressReporter,
    position: int,
    total: int,
) -> CorpusFileInspection:
    if not path.is_file():
        raise FileNotFoundError(f"active corpus file not found: {path}")
    initial_stat = path.stat()
    label = f"file {position}/{total} {name}"
    with reporter.phase(f"{label} SQLite quick_check and schema"):
        with closing(_connect_immutable(path)) as connection:
            result = [str(row[0]) for row in connection.execute("PRAGMA quick_check")]
            if result != ["ok"]:
                detail = "; ".join(result[:5]) or "no result"
                raise RuntimeError(
                    f"corpus SQLite quick check failed for {name}: {detail}"
                )
            actual_schema: dict[str, list[str]] = {}
            for table, required_columns in required_schema.items():
                columns = [
                    str(row[1])
                    for row in connection.execute(f'PRAGMA table_info("{table}")')
                ]
                missing = [
                    column for column in required_columns if column not in columns
                ]
                if missing:
                    raise RuntimeError(
                        f"corpus file {name} is missing required columns in {table}: "
                        + ", ".join(missing)
                    )
                actual_schema[table] = columns
    with reporter.phase(f"{label} SHA-256"):
        checksum = _sha256(path)
    final_stat = path.stat()
    _raise_if_file_changed(initial_stat, final_stat, name)
    return CorpusFileInspection(
        name=name,
        bytes=final_stat.st_size,
        sha256=checksum,
        required_schema=actual_schema,
        identity=_stat_identity(final_stat),
    )


def _verify_inspections_stable(
    directory: Path,
    inspections: Sequence[CorpusFileInspection],
) -> None:
    for inspection in inspections:
        path = directory / inspection.name
        if not path.is_file():
            raise RuntimeError(
                f"corpus file changed after inspection: {inspection.name}"
            )
        if _stat_identity(path.stat()) != inspection.identity:
            raise RuntimeError(
                f"corpus file changed after inspection: {inspection.name}"
            )


def _stat_identity(stat: os.stat_result) -> tuple[int, int, int]:
    return stat.st_size, stat.st_mtime_ns, stat.st_ino


def _raise_if_file_changed(
    initial_stat: os.stat_result,
    final_stat: os.stat_result,
    name: str,
) -> None:
    if _stat_identity(initial_stat) != _stat_identity(final_stat):
        raise RuntimeError(f"corpus file changed during inspection: {name}")


def _connect_immutable(path: Path) -> sqlite3.Connection:
    uri = f"{path.resolve().as_uri()}?mode=ro&immutable=1"
    return sqlite3.connect(uri, uri=True, timeout=30.0)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file_obj:
        for chunk in iter(lambda: file_obj.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    manifest = subparsers.add_parser("manifest", help="Create a release manifest.")
    manifest.add_argument("--source-dir", type=Path, required=True)
    manifest.add_argument("--output", type=Path, required=True)

    verify = subparsers.add_parser("verify", help="Verify a release manifest.")
    verify.add_argument("--directory", type=Path, required=True)
    verify.add_argument("--manifest", type=Path, required=True)

    install = subparsers.add_parser(
        "install-initial",
        help="Atomically install a verified first release.",
    )
    install.add_argument("--incoming-dir", type=Path, required=True)
    install.add_argument("--current-dir", type=Path, required=True)
    install.add_argument("--manifest-name", default=MANIFEST_FILENAME)

    inventory = subparsers.add_parser(
        "inventory",
        help="Show incoming and current release filenames and sizes.",
    )
    inventory.add_argument("--root", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one corpus release operation."""

    args = _parser().parse_args(argv)

    def progress(message: str) -> None:
        print(message, file=sys.stderr, flush=True)

    if args.command == "manifest":
        document = create_manifest(
            args.source_dir,
            args.output,
            progress=progress,
        )
    elif args.command == "verify":
        document = verify_release(
            args.directory,
            args.manifest,
            progress=progress,
        )
    elif args.command == "install-initial":
        document = install_initial_release(
            args.incoming_dir,
            args.current_dir,
            manifest_name=args.manifest_name,
            progress=progress,
        )
    else:
        print(
            json.dumps(inspect_release_storage(args.root), sort_keys=True),
            flush=True,
        )
        return 0
    print(
        json.dumps(
            {
                "format_version": document["format_version"],
                "total_bytes": document["total_bytes"],
                "files": [entry["name"] for entry in document["files"]],
            },
            ensure_ascii=True,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
