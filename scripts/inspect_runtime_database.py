#!/usr/bin/env python3
"""Print a bounded, read-only view of one runtime database identity."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any


TARGET_DETAIL_LIMIT = 100
AUTO_SPLIT_RECOVERY_DETAIL_LIMIT = 20


def inspect_runtime_database(
    *,
    runtime_root: Path,
    discord_user_id: int,
    observer: str,
) -> dict[str, Any]:
    """Return non-secret database and onboarding state for one Discord user."""

    cleaned_observer = observer.strip()
    if not cleaned_observer:
        raise ValueError("observer is required")
    if discord_user_id <= 0:
        raise ValueError("Discord user id must be positive")

    database_path = runtime_root / "profiles.sqlite3"
    stat = database_path.stat()
    with sqlite3.connect(
        f"file:{database_path}?mode=ro",
        uri=True,
    ) as connection:
        connection.row_factory = sqlite3.Row
        identity = connection.execute(
            """
            SELECT u.id AS app_user_id, u.display_name
            FROM external_identities AS i
            JOIN app_users AS u ON u.id = i.app_user_id
            WHERE i.provider = 'discord'
              AND i.provider_subject = ?
            LIMIT 1
            """,
            (str(discord_user_id),),
        ).fetchone()
        app_user_id = int(identity["app_user_id"]) if identity else None
        onboarding = (
            connection.execute(
                """
                SELECT status, selected_language_pack_id, target_id, updated_at
                FROM user_onboarding_requests
                WHERE app_user_id = ?
                """,
                (app_user_id,),
            ).fetchone()
            if app_user_id is not None
            else None
        )
        account = (
            connection.execute(
                """
                SELECT account_id, anki_runtime_id, anki_profile_name,
                       registration_status, sync_status
                FROM anki_accounts
                WHERE app_user_id = ?
                """,
                (app_user_id,),
            ).fetchone()
            if app_user_id is not None
            else None
        )
        target_count = (
            int(
                connection.execute(
                    "SELECT COUNT(*) FROM study_targets WHERE app_user_id = ?",
                    (app_user_id,),
                ).fetchone()[0]
            )
            if app_user_id is not None
            else 0
        )
        targets = (
            connection.execute(
                """
                SELECT t.target_id, t.anki_account_id, a.anki_runtime_id,
                       t.deck_name, t.model_name, t.language_pack_id,
                       t.default_for_language, t.enabled
                FROM study_targets AS t
                JOIN anki_accounts AS a
                  ON a.account_id = t.anki_account_id
                WHERE t.app_user_id = ?
                ORDER BY t.target_id
                LIMIT ?
                """,
                (app_user_id, TARGET_DETAIL_LIMIT),
            ).fetchall()
            if app_user_id is not None
            else []
        )
        selected_target = (
            connection.execute(
                """
                SELECT target_id
                FROM study_target_selections
                WHERE app_user_id = ?
                """,
                (app_user_id,),
            ).fetchone()
            if app_user_id is not None
            else None
        )
        auto_split_table_exists = (
            connection.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type = 'table' AND name = 'auto_split_family_mutations'
                """
            ).fetchone()
            is not None
        )
        auto_split_recovery_count = (
            int(
                connection.execute(
                    """
                    SELECT COUNT(*) FROM auto_split_family_mutations
                    WHERE app_user_id = ? AND phase <> 'committed'
                    """,
                    (app_user_id,),
                ).fetchone()[0]
            )
            if app_user_id is not None and auto_split_table_exists
            else 0
        )
        auto_split_recovery_rows = (
            connection.execute(
                """
                SELECT operation_id, profile_id, entrypoint, phase, error_code,
                       created_at, updated_at
                FROM auto_split_family_mutations
                WHERE app_user_id = ? AND phase <> 'committed'
                ORDER BY created_at, operation_id
                LIMIT ?
                """,
                (app_user_id, AUTO_SPLIT_RECOVERY_DETAIL_LIMIT),
            ).fetchall()
            if app_user_id is not None and auto_split_table_exists
            else []
        )
        request_count = int(
            connection.execute(
                "SELECT COUNT(*) FROM user_onboarding_requests"
            ).fetchone()[0]
        )
        migration_versions = [
            int(row[0])
            for row in connection.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            )
        ]

    return {
        "observer": cleaned_observer,
        "runtime_root": str(runtime_root),
        "database_path": str(database_path),
        "database": {
            "device": stat.st_dev,
            "inode": stat.st_ino,
            "size": stat.st_size,
            "modified_ns": stat.st_mtime_ns,
        },
        "migration_versions": migration_versions,
        "onboarding_request_count": request_count,
        "discord_user_id": discord_user_id,
        "identity": dict(identity) if identity is not None else None,
        "onboarding": dict(onboarding) if onboarding is not None else None,
        "account": dict(account) if account is not None else None,
        "target_count": target_count,
        "targets": [dict(target) for target in targets],
        "selected_target_id": (
            str(selected_target["target_id"])
            if selected_target is not None
            else None
        ),
        "auto_split_recovery_count": auto_split_recovery_count,
        "auto_split_recovery": [
            {
                **dict(row),
                "operation_tag": (
                    "sense_split_operation::"
                    + hashlib.sha256(
                        str(row["operation_id"]).encode("utf-8")
                    ).hexdigest()
                ),
            }
            for row in auto_split_recovery_rows
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("discord_user_id", type=int)
    parser.add_argument("observer")
    parser.add_argument(
        "--runtime-root",
        type=Path,
        default=Path(
            os.environ.get(
                "ANKI_BUILDER_RUNTIME_DIR",
                "/var/lib/anki-builder",
            )
        ),
    )
    args = parser.parse_args()
    result = inspect_runtime_database(
        runtime_root=args.runtime_root,
        discord_user_id=args.discord_user_id,
        observer=args.observer,
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
