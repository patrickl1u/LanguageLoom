"""Reset one Discord user's app-owned setup state without touching AnkiWeb."""

from __future__ import annotations

import argparse
import json
from contextlib import closing
from pathlib import Path

from anki_builder_app.administration.actor import AdministrationActor
from anki_builder_app.administration.users import UserAdministrationService
from anki_builder_app.composition import create_app_container
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.ports import UserIdentityRepository


def reset_discord_user_profile(
    *, runtime_root: Path, discord_user_id: int, confirm_id: int | None = None
) -> dict[str, object]:
    """Preview or delete exactly one identity through the guarded admin service."""

    if discord_user_id <= 0:
        raise ValueError("Discord user ID must be positive")
    root = runtime_root.resolve(strict=True)
    database_path = root / "profiles.sqlite3"
    if not database_path.is_file() or database_path.is_symlink():
        raise FileNotFoundError(f"regular runtime database not found: {database_path}")
    RuntimeDatabase.open(database_path)
    config = load_app_config(values={"ANKI_BUILDER_RUNTIME_DIR": str(root)})
    container = create_app_container(config)
    try:
        identities = container.get(UserIdentityRepository)
        user = identities.user_for_identity(
            DISCORD_IDENTITY_PROVIDER, str(discord_user_id)
        )
        if user is None:
            raise ValueError(f"Discord user {discord_user_id} has no app profile")

        with closing(container.get(RuntimeDatabase).connect()) as connection:
            target_count = connection.execute(
                "SELECT COUNT(*) FROM study_targets WHERE app_user_id = ?", (user.id,)
            ).fetchone()[0]
        preview: dict[str, object] = {
            "discord_user_id": discord_user_id,
            "app_user_id": user.id,
            "study_target_count": int(target_count),
            "action": "preview" if confirm_id is None else "reset",
            "ankiweb_untouched": True,
        }
        if confirm_id is None:
            return preview
        if confirm_id != discord_user_id:
            raise ValueError("confirmation ID does not match the Discord user ID")

        container.get(UserAdministrationService).delete_user(
            actor=AdministrationActor(),
            subject_discord_user_id=discord_user_id,
        )
        if identities.user_for_identity(DISCORD_IDENTITY_PROVIDER, str(discord_user_id)):
            raise RuntimeError("reset did not remove the Discord identity")
        return preview
    finally:
        container.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("discord_user_id", type=int)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument(
        "--confirm-id", type=int, help="exact Discord user ID; omit for dry run"
    )
    args = parser.parse_args()
    result = reset_discord_user_profile(
        runtime_root=args.runtime_root,
        discord_user_id=args.discord_user_id,
        confirm_id=args.confirm_id,
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
