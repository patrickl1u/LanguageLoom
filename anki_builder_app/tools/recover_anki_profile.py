"""Operator CLI for guarded recovery of one Anki profile."""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Sequence

from anki_builder_app.administration.profile_recovery import (
    ProfileRecoveryRequest,
    ProfileRecoveryService,
    ProfileRecoverySourceInventory,
)
from anki_builder_app.composition import create_app_container
from anki_builder_app.configuration.runtime import load_app_config


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    expected_local_note_count = _expected_local_note_count(
        args.expected_local_note_count,
        operation=args.operation,
    )
    snapshot_operations = {
        "discover",
        "revalidate-source-inventory",
        "revalidate-source-snapshot",
    }
    if (
        args.operation in snapshot_operations
        and args.source_collection_snapshot is None
    ):
        raise SystemExit(f"{args.operation} requires --source-collection-snapshot")
    if (
        args.operation not in snapshot_operations
        and args.source_collection_snapshot is not None
    ):
        raise SystemExit(
            "--source-collection-snapshot is only valid for discover or "
            "source revalidation"
        )
    recovery_job_id = args.recovery_job_id.strip()
    if recovery_job_id != args.recovery_job_id:
        raise SystemExit("--recovery-job-id must not contain surrounding whitespace")
    if (
        args.operation
        in {
            "recover",
            "revalidate-source-snapshot",
            "classify-source-revalidation",
        }
        and not recovery_job_id
    ):
        raise SystemExit(f"{args.operation} requires --recovery-job-id")
    if args.operation == "recover" and not args.recovery_receipt_marker.strip():
        raise SystemExit("recover requires --recovery-receipt-marker")
    if (
        args.operation
        not in {
            "authorize",
            "recover",
            "revalidate-source-snapshot",
            "classify-source-revalidation",
        }
        and recovery_job_id
    ):
        raise SystemExit(
            "--recovery-job-id is only valid for authorize, recover, or "
            "revalidate-source-snapshot"
        )
    source_identity_supplied = bool(
        args.expected_source_app_user_id
        or args.expected_source_account_id
        or args.expected_source_runtime_id
        or args.expected_source_model_name
    )
    source_identity_operations = {
        "authorize-source-inventory",
        "revalidate-source-inventory",
    }
    if args.operation not in source_identity_operations and source_identity_supplied:
        raise SystemExit(
            "source inventory identity arguments are only valid for "
            "source-inventory authorization or revalidation"
        )
    if args.operation in source_identity_operations:
        if args.authorization_sha256:
            raise SystemExit(f"{args.operation} computes --authorization-sha256")
        if args.expected_source_app_user_id <= 0:
            raise SystemExit(
                f"{args.operation} requires a positive --expected-source-app-user-id"
            )
        for value, label in (
            (args.expected_source_account_id, "--expected-source-account-id"),
            (args.expected_source_runtime_id, "--expected-source-runtime-id"),
            (args.expected_source_model_name, "--expected-source-model-name"),
        ):
            if not value.strip() or value != value.strip():
                raise SystemExit(f"{args.operation} requires {label}")
    request = ProfileRecoveryRequest(
        discord_user_id=args.discord_user_id,
        expected_profile_name=args.expected_profile_name,
        expected_target_id=args.expected_target_id,
        expected_deck_name=args.expected_deck_name,
        expected_local_note_count=expected_local_note_count,
        minimum_authoritative_card_count=args.minimum_authoritative_card_count,
        destination_pvc_name=args.destination_pvc_name,
        destination_runtime_id=args.destination_runtime_id,
        source_inventory_sha256=args.source_inventory_sha256,
        authorization_sha256=args.authorization_sha256,
        confirmation=args.confirmation,
    )
    container = create_app_container(load_app_config())
    try:
        service = container.get(ProfileRecoveryService)
        if args.operation == "discover":
            result = service.inspect(
                request,
                snapshot_path=args.source_collection_snapshot,
            )
        elif args.operation == "revalidate-source-snapshot":
            result = service.revalidate_source_snapshot(
                request,
                snapshot_path=args.source_collection_snapshot,
                recovery_job_id=recovery_job_id,
            )
        elif args.operation == "revalidate-source-inventory":
            revalidation = service.revalidate_source_inventory(
                request,
                source=_source_inventory(args, request),
                snapshot_path=args.source_collection_snapshot,
            )
            print(
                json.dumps(
                    {
                        "inspection": asdict(revalidation.inspection),
                        "recovery_job_id": revalidation.recovery_job_id,
                        "recovery_phase": revalidation.recovery_phase,
                    },
                    sort_keys=True,
                )
            )
            return 0
        elif args.operation == "classify-source-revalidation":
            recovery = service.classify_source_snapshot_revalidation(
                request,
                recovery_job_id=recovery_job_id,
            )
            print(
                json.dumps(
                    {
                        "phase": recovery.phase.value,
                        "recovery_job_id": recovery.sync_job_id,
                    },
                    sort_keys=True,
                )
            )
            return 0
        elif args.operation == "authorize":
            recovery = (
                service.authorize(
                    request,
                    expected_recovery_job_id=recovery_job_id,
                )
                if recovery_job_id
                else service.authorize(request)
            )
            print(
                json.dumps(
                    {
                        "phase": recovery.phase.value,
                        "recovery_job_id": recovery.sync_job_id,
                    },
                    sort_keys=True,
                )
            )
            return 0
        elif args.operation == "authorize-source-inventory":
            recovery = service.authorize_source_inventory(
                request,
                source=_source_inventory(args, request),
            )
            print(
                json.dumps(
                    {
                        "authorization_sha256": recovery.authorization_sha256,
                        "phase": recovery.phase.value,
                        "recovery_job_id": recovery.sync_job_id,
                        "source_inventory_sha256": (recovery.source_inventory_sha256),
                    },
                    sort_keys=True,
                )
            )
            return 0
        elif args.operation == "recover":
            result = service.recover(
                request,
                recovery_job_id=recovery_job_id,
            )
            _write_recovery_marker(
                Path(args.recovery_receipt_marker),
                result.marker_payload(),
            )
        else:
            raise AssertionError("unhandled profile recovery operation")
        print(json.dumps(asdict(result), sort_keys=True))
    finally:
        container.close()
    return 0


def _source_inventory(
    args: argparse.Namespace,
    request: ProfileRecoveryRequest,
) -> ProfileRecoverySourceInventory:
    return ProfileRecoverySourceInventory(
        discord_user_id=request.discord_user_id,
        app_user_id=args.expected_source_app_user_id,
        account_id=args.expected_source_account_id,
        runtime_id=args.expected_source_runtime_id,
        profile_name=request.expected_profile_name,
        target_id=request.expected_target_id,
        deck_name=request.expected_deck_name,
        model_name=args.expected_source_model_name,
        local_note_count=request.expected_local_note_count,
        inventory_sha256=request.source_inventory_sha256,
    )


def _expected_local_note_count(value: str, *, operation: str) -> int:
    if value == "" and operation == "discover":
        return -1
    if re.fullmatch(r"(?:0|[1-9][0-9]*)", value) is None or int(value) > 2_147_483_647:
        raise SystemExit(
            "--expected-local-note-count must be exact for recovery and may only "
            "be empty for discover"
        )
    return int(value)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect or recover one canonical Anki profile",
    )
    parser.add_argument(
        "operation",
        choices=(
            "discover",
            "revalidate-source-inventory",
            "revalidate-source-snapshot",
            "classify-source-revalidation",
            "authorize",
            "authorize-source-inventory",
            "recover",
        ),
    )
    parser.add_argument("--discord-user-id", type=int, required=True)
    parser.add_argument("--expected-profile-name", required=True)
    parser.add_argument("--expected-target-id", required=True)
    parser.add_argument("--expected-deck-name", required=True)
    parser.add_argument("--expected-local-note-count", required=True)
    parser.add_argument(
        "--minimum-authoritative-card-count",
        type=int,
        required=True,
    )
    parser.add_argument("--destination-runtime-id", required=True)
    parser.add_argument("--destination-pvc-name", required=True)
    parser.add_argument("--source-inventory-sha256", default="")
    parser.add_argument("--authorization-sha256", default="")
    parser.add_argument("--expected-source-app-user-id", type=int, default=0)
    parser.add_argument("--expected-source-account-id", default="")
    parser.add_argument("--expected-source-runtime-id", default="")
    parser.add_argument("--expected-source-model-name", default="")
    parser.add_argument("--confirmation", default="")
    parser.add_argument("--recovery-job-id", default="")
    parser.add_argument("--recovery-receipt-marker", default="")
    parser.add_argument("--source-collection-snapshot", type=Path)
    return parser


def _write_recovery_marker(path: Path, payload: dict[str, object]) -> None:
    """Atomically publish only the bounded, content-free completed receipt."""

    if not path.is_absolute() or path.name != ".anki-builder-recovery-receipt":
        raise SystemExit(
            "--recovery-receipt-marker must be an absolute recovery marker path"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n"
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=".recovery-receipt-",
        text=True,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
    finally:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
