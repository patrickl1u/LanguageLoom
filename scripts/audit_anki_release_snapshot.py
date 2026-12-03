#!/usr/bin/env python3
"""Audit an immutable Anki collection copy for offline release readiness."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from anki_builder_app.administration.profile_recovery_snapshot import (
    SqliteProfileReleaseSnapshotAuditor,
)


def audit_anki_release_snapshot(
    *,
    collection: Path,
    target_deck: str,
    target_model: str,
    note_key_field: str = "NoteKey",
    expected_collection_sha256: str = "",
    expected_note_count: int | None = None,
    expected_card_count: int | None = None,
    minimum_target_card_count: int | None = None,
) -> dict[str, object]:
    """Return content-free deck and card-state evidence from a copied collection."""

    expected_sha256 = expected_collection_sha256.strip().lower()
    if expected_sha256 and (
        len(expected_sha256) != 64
        or any(character not in "0123456789abcdef" for character in expected_sha256)
    ):
        raise ValueError("expected collection SHA-256 must be 64 hex digits")
    for value, label in (
        (expected_note_count, "expected note count"),
        (expected_card_count, "expected card count"),
        (minimum_target_card_count, "minimum target card count"),
    ):
        if value is not None and value < 0:
            raise ValueError(f"{label} must be nonnegative")
    payload = SqliteProfileReleaseSnapshotAuditor().audit(
        collection,
        target_deck_name=target_deck,
        target_model_name=target_model,
        note_key_field=note_key_field,
    ).payload()
    collection_payload = payload["collection"]
    if not isinstance(collection_payload, dict):
        raise RuntimeError("release snapshot collection evidence is invalid")
    assertions = (
        (
            bool(expected_sha256),
            collection_payload.get("sha256"),
            expected_sha256,
            "collection SHA-256",
        ),
        (
            expected_note_count is not None,
            collection_payload.get("note_count"),
            expected_note_count,
            "note count",
        ),
        (
            expected_card_count is not None,
            collection_payload.get("card_count"),
            expected_card_count,
            "card count",
        ),
    )
    for enabled, observed, expected, label in assertions:
        if enabled and observed != expected:
            raise RuntimeError(
                f"release snapshot {label} does not match its operator assertion"
            )
    if (
        minimum_target_card_count is not None
        and collection_payload.get("target_card_count", -1)
        < minimum_target_card_count
    ):
        raise RuntimeError(
            "release snapshot target card count is below its operator floor"
        )
    return payload


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Audit a stable copied collection without opening Anki, syncing, or "
            "printing card fields"
        )
    )
    parser.add_argument("--collection", type=Path, required=True)
    parser.add_argument("--target-deck", required=True)
    parser.add_argument("--target-model", required=True)
    parser.add_argument("--note-key-field", default="NoteKey")
    parser.add_argument("--expect-collection-sha256", default="")
    parser.add_argument("--expect-note-count", type=_nonnegative_int)
    parser.add_argument("--expect-card-count", type=_nonnegative_int)
    parser.add_argument("--minimum-target-card-count", type=_nonnegative_int)
    args = parser.parse_args(argv)
    try:
        payload = audit_anki_release_snapshot(
            collection=args.collection,
            target_deck=args.target_deck,
            target_model=args.target_model,
            note_key_field=args.note_key_field,
            expected_collection_sha256=args.expect_collection_sha256,
            expected_note_count=args.expect_note_count,
            expected_card_count=args.expect_card_count,
            minimum_target_card_count=args.minimum_target_card_count,
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(payload, ensure_ascii=True, sort_keys=True))
    return 0 if payload["release_ready"] is True else 2


def _nonnegative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("value must be nonnegative")
    return parsed


if __name__ == "__main__":
    raise SystemExit(main())
