"""Clear only authorized staging canary Auto-Split proposal caches."""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from pathlib import Path

from anki_builder_app.configuration.runtime import AppConfig, load_app_config
from anki_builder_app.persistence.json_cache import write_json_atomic


CACHE_FILENAME = "sense_auto_split_cache.json"


def clear_authorized_canary_caches(
    config: AppConfig,
    *,
    expected_user_ids: frozenset[int],
) -> tuple[Path, ...]:
    """Atomically empty proposal caches owned by the exact canary users."""

    if config.environment.name != "staging":
        raise RuntimeError("Auto-Split proposal cache clearing is staging-only")
    if not config.sense_auto_split.enabled:
        raise RuntimeError("the staging Auto-Split canary is not enabled")
    if not expected_user_ids or (
        expected_user_ids != config.sense_auto_split.allowed_user_ids
    ):
        raise RuntimeError("the confirmed user ids do not match the active canary")

    profiles_root = config.paths.runtime_root / "profiles"
    cleared: list[Path] = []
    for path in sorted(profiles_root.glob(f"*/*/*/cache/{CACHE_FILENAME}")):
        profile_id = path.relative_to(profiles_root).parts[0]
        if not _belongs_to_allowed_discord_user(profile_id, expected_user_ids):
            continue
        write_json_atomic(path, {})
        cleared.append(path)
    return tuple(cleared)


def _belongs_to_allowed_discord_user(
    profile_id: str,
    allowed_user_ids: Iterable[int],
) -> bool:
    return any(
        profile_id.startswith(f"discord-{user_id}-")
        for user_id in allowed_user_ids
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--expected-user-id",
        action="append",
        required=True,
        type=int,
        help="Expected authorized canary user id; repeat for the exact active set.",
    )
    parser.add_argument(
        "--confirm-staging-cache-clear",
        action="store_true",
        help="Required acknowledgement that proposal caches will be emptied.",
    )
    args = parser.parse_args()
    if not args.confirm_staging_cache_clear:
        parser.error("--confirm-staging-cache-clear is required")
    cleared = clear_authorized_canary_caches(
        load_app_config(),
        expected_user_ids=frozenset(args.expected_user_id),
    )
    print(f"Cleared {len(cleared)} staging Auto-Split proposal cache(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
