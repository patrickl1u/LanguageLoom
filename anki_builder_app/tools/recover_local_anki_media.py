"""Dry-run-first operator CLI for manifest-bound local Anki media recovery."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path
from typing import Sequence

from anki_builder_app.administration.errors import AdministrationError
from anki_builder_app.administration.local_media_recovery import (
    FilesystemAnkiProfileOperationLock,
    FilesystemLocalMediaRecoveryEvidence,
    LocalAnkiMediaRecoveryService,
    LocalAnkiProfilePaths,
    SystemAnkiProcessProbe,
    SystemAnkiProfileAccessGuard,
    fsync_directory,
    manifest_from_payload,
    source_inventory_from_payload,
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        profile_dir = _absolute_path(args.profile_dir, "--profile-dir")
        paths = LocalAnkiProfilePaths.from_profile_dir(profile_dir)
        service = LocalAnkiMediaRecoveryService(
            paths,
            process_probe=SystemAnkiProcessProbe(),
            profile_guard=SystemAnkiProfileAccessGuard(),
            operation_lock=FilesystemAnkiProfileOperationLock(),
        )
        if args.operation == "plan":
            sources = source_inventory_from_payload(
                _read_json(_absolute_path(args.sources, "--sources"))
            )
            manifest = service.plan(sources)
            manifest_out = _absolute_path(args.manifest_out, "--manifest-out")
            _write_new_json(
                manifest_out,
                manifest.payload(),
                forbidden_root=profile_dir,
            )
            output: dict[str, object] = {
                "confirmation_token": manifest.confirmation_token,
                "entry_count": len(manifest.entries),
                "manifest_path": os.fspath(manifest_out),
                "manifest_sha256": manifest.manifest_sha256,
                "status": "planned",
            }
        else:
            manifest = manifest_from_payload(
                _read_json(_absolute_path(args.manifest, "--manifest"))
            )
            if args.operation == "restore":
                if args.apply and args.receipt_out is None:
                    raise AdministrationError(
                        "--apply requires an absolute --receipt-out"
                    )
                receipt_out = (
                    None
                    if args.receipt_out is None
                    else _absolute_path(args.receipt_out, "--receipt-out")
                )
                receipt = service.restore(
                    manifest,
                    apply=args.apply,
                    confirmation=args.confirmation,
                    evidence=(
                        FilesystemLocalMediaRecoveryEvidence(
                            receipt_out,
                            forbidden_root=profile_dir,
                        )
                        if args.apply and receipt_out is not None
                        else None
                    ),
                )
                output = receipt.payload()
                if not args.apply:
                    output["confirmation_token"] = manifest.confirmation_token
            else:
                receipt = service.audit_sync_state(
                    manifest,
                    stage=(
                        "pre-sync"
                        if args.operation == "pre-sync-audit"
                        else "post-sync"
                    ),
                )
                output = receipt.payload()
            if args.receipt_out is not None and not (
                args.operation == "restore" and args.apply
            ):
                _write_new_json(
                    _absolute_path(args.receipt_out, "--receipt-out"),
                    receipt.payload(),
                    forbidden_root=profile_dir,
                )
    except (AdministrationError, FileNotFoundError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
    print(json.dumps(output, ensure_ascii=False, sort_keys=True))
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Plan, restore, or audit exact missing Anki media files",
    )
    commands = parser.add_subparsers(dest="operation", required=True)

    plan = commands.add_parser("plan", help="build a read-only recovery manifest")
    _add_profile_argument(plan)
    plan.add_argument("--sources", type=Path, required=True)
    plan.add_argument("--manifest-out", type=Path, required=True)

    restore = commands.add_parser(
        "restore",
        help="validate a manifest; --apply performs additive filesystem copies",
    )
    _add_manifest_arguments(restore)
    restore.add_argument("--apply", action="store_true")
    restore.add_argument("--confirmation", default="")

    for operation in ("pre-sync-audit", "post-sync-audit"):
        audit = commands.add_parser(operation)
        _add_manifest_arguments(audit)
    return parser


def _add_profile_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--profile-dir", type=Path, required=True)


def _add_manifest_arguments(parser: argparse.ArgumentParser) -> None:
    _add_profile_argument(parser)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--receipt-out", type=Path)


def _absolute_path(path: Path, label: str) -> Path:
    if not path.is_absolute():
        raise AdministrationError(f"{label} must be an absolute path")
    return path.absolute()


def _read_json(path: Path) -> object:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(
            handle,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )


def _unique_object(items: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in items:
        if key in result:
            raise json.JSONDecodeError("duplicate object key", key, 0)
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise json.JSONDecodeError("non-finite JSON value", value, 0)


def _write_new_json(
    path: Path,
    payload: dict[str, object],
    *,
    forbidden_root: Path,
) -> None:
    parent = path.parent
    if not parent.is_dir() or parent.is_symlink():
        raise AdministrationError("output parent must be an existing non-symlink directory")
    try:
        resolved_path = parent.resolve(strict=True) / path.name
        resolved_forbidden_root = forbidden_root.resolve(strict=True)
    except OSError as exc:
        raise AdministrationError("output path identity could not be resolved") from exc
    try:
        resolved_path.relative_to(resolved_forbidden_root)
    except ValueError:
        pass
    else:
        raise AdministrationError("recovery evidence must be stored outside the Anki profile")
    encoded = (
        json.dumps(
            payload,
            allow_nan=False,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")
    if path.exists():
        if path.is_file() and not path.is_symlink() and path.read_bytes() == encoded:
            return
        raise AdministrationError("output already exists with different content")
    descriptor, temporary_name = tempfile.mkstemp(
        dir=parent,
        prefix=".anki-media-recovery-evidence-",
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb", closefd=True) as handle:
            descriptor = -1
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, path)
            fsync_directory(parent)
        except FileExistsError:
            if path.is_symlink() or not path.is_file() or path.read_bytes() != encoded:
                raise AdministrationError(
                    "output was concurrently created with different content"
                ) from None
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
