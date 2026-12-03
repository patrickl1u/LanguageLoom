"""Operator CLI for an isolated, resumable study-target clone."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from typing import Sequence

from anki_builder_app.administration.study_target_clone import (
    StudyTargetCloneRequest,
    StudyTargetCloneService,
)
from anki_builder_app.composition import create_app_container
from anki_builder_app.configuration.runtime import load_app_config


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    request = StudyTargetCloneRequest(
        source_discord_user_id=args.source_discord_user_id,
        destination_discord_user_id=args.destination_discord_user_id,
        expected_source_profile_name=args.expected_source_profile_name,
        expected_source_target_id=args.expected_source_target_id,
        expected_source_deck_name=args.expected_source_deck_name,
        expected_source_model_name=args.expected_source_model_name,
        expected_source_note_count=args.expected_source_note_count,
        expected_source_card_count=args.expected_source_card_count,
        expected_destination_profile_name=args.expected_destination_profile_name,
        expected_destination_current_target_id=(
            args.expected_destination_current_target_id
        ),
        destination_target_id=args.destination_target_id,
        destination_display_name=args.destination_display_name,
        destination_deck_name=args.destination_deck_name,
        expected_destination_model_name=args.expected_destination_model_name,
        expected_source_media_count=args.expected_source_media_count,
        expected_content_fingerprint=args.expected_content_fingerprint,
        expected_clone_note_count=args.expected_clone_note_count,
        expected_clone_card_count=args.expected_clone_card_count,
        confirmation=args.confirmation,
    )
    container = create_app_container(load_app_config())
    try:
        service = container.get(StudyTargetCloneService)
        result = getattr(service, args.operation)(request)
        print(json.dumps(asdict(result), sort_keys=True))
    finally:
        container.close()
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Preflight, apply, inspect, or clean up one isolated study-target clone"
        ),
    )
    parser.add_argument(
        "operation",
        choices=("preflight", "apply", "status", "cleanup"),
    )
    parser.add_argument("--source-discord-user-id", type=int, required=True)
    parser.add_argument("--destination-discord-user-id", type=int, required=True)
    parser.add_argument("--expected-source-profile-name", required=True)
    parser.add_argument("--expected-source-target-id", required=True)
    parser.add_argument("--expected-source-deck-name", required=True)
    parser.add_argument("--expected-source-model-name", required=True)
    parser.add_argument("--expected-source-note-count", type=int, required=True)
    parser.add_argument("--expected-source-card-count", type=int, required=True)
    parser.add_argument("--expected-destination-profile-name", required=True)
    parser.add_argument("--expected-destination-current-target-id", required=True)
    parser.add_argument("--destination-target-id", required=True)
    parser.add_argument("--destination-display-name", required=True)
    parser.add_argument("--destination-deck-name", required=True)
    parser.add_argument("--expected-destination-model-name", required=True)
    parser.add_argument("--expected-source-media-count", type=int)
    parser.add_argument("--expected-content-fingerprint", default="")
    parser.add_argument("--expected-clone-note-count", type=int)
    parser.add_argument("--expected-clone-card-count", type=int)
    parser.add_argument("--confirmation", default="")
    return parser


if __name__ == "__main__":
    raise SystemExit(main())
