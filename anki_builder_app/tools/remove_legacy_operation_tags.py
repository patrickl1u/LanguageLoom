"""Operator CLI for inspecting and removing obsolete Anki operation tags."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from typing import Sequence

from anki_builder_app.administration.legacy_tags import (
    LegacyTagCleanupApplyDisabledError,
    LegacyTagCleanupRequest,
    LegacyTagCleanupService,
)
from anki_builder_app.composition import create_app_container
from anki_builder_app.configuration.runtime import load_app_config


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    request = LegacyTagCleanupRequest(
        discord_user_id=args.discord_user_id,
        expected_profile_name=args.expected_profile_name,
        expected_target_id=args.expected_target_id,
        expected_deck_name=args.expected_deck_name,
        expected_notes_changed=args.expected_notes_changed,
        expected_tags_removed=args.expected_tags_removed,
        confirmation=args.confirmation,
    )
    container = create_app_container(load_app_config())
    try:
        service = container.get(LegacyTagCleanupService)
        try:
            result = (
                service.inspect(request)
                if args.operation == "preflight"
                else service.remove(request)
            )
        except LegacyTagCleanupApplyDisabledError as exc:
            print(
                json.dumps(
                    {"error": str(exc), "operation": args.operation},
                    sort_keys=True,
                ),
                file=sys.stderr,
            )
            return 2
        print(json.dumps(asdict(result), sort_keys=True))
    finally:
        container.close()
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Inspect obsolete operation-id tags. Removal is fail-closed until it "
            "has a durable mutation-recovery contract."
        ),
    )
    parser.add_argument("operation", choices=("preflight", "remove"))
    parser.add_argument("--discord-user-id", type=int, required=True)
    parser.add_argument("--expected-profile-name", required=True)
    parser.add_argument("--expected-target-id", required=True)
    parser.add_argument("--expected-deck-name", required=True)
    parser.add_argument("--expected-notes-changed", type=int)
    parser.add_argument("--expected-tags-removed", type=int)
    parser.add_argument("--confirmation", default="")
    return parser


if __name__ == "__main__":
    raise SystemExit(main())
