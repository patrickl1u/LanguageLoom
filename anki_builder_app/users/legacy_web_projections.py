"""Validation and retirement of migrated web projection tables."""

from __future__ import annotations

import sqlite3

from anki_builder_app.persistence.sqlite import sqlite_table_exists

from .identities import DISCORD_IDENTITY_PROVIDER


def retire_legacy_web_projections(connection: sqlite3.Connection) -> None:
    """Drop legacy web projections only after canonical migration is verified."""

    connection.row_factory = sqlite3.Row
    missing_users = _missing_user_subjects(connection)
    missing_targets = _missing_target_ids(connection)
    if missing_users or missing_targets:
        details: list[str] = []
        if missing_users:
            details.append(f"users={missing_users}")
        if missing_targets:
            details.append(f"targets={missing_targets}")
        raise RuntimeError(
            "cannot retire legacy web projections before canonical migration is complete: "
            + ", ".join(details)
        )
    for table in ("web_study_targets", "web_anki_endpoints", "web_app_users"):
        if sqlite_table_exists(connection, table):
            connection.execute(f"DROP TABLE {table}")


def _missing_user_subjects(connection: sqlite3.Connection) -> list[str]:
    if not sqlite_table_exists(connection, "web_app_users"):
        return []
    missing: list[str] = []
    for row in connection.execute("SELECT user_id FROM web_app_users ORDER BY user_id"):
        subject = _normalized_subject(row["user_id"])
        if subject is None:
            continue
        identity = connection.execute(
            """
            SELECT 1 FROM external_identities
            WHERE provider = ? AND provider_subject = ?
            LIMIT 1
            """,
            (DISCORD_IDENTITY_PROVIDER, subject),
        ).fetchone()
        if identity is None:
            missing.append(subject)
    return missing


def _missing_target_ids(connection: sqlite3.Connection) -> list[str]:
    if not sqlite_table_exists(connection, "web_study_targets"):
        return []
    missing: list[str] = []
    for row in connection.execute(
        "SELECT target_id, profile_id FROM web_study_targets ORDER BY target_id"
    ):
        target_id = str(row["profile_id"] or row["target_id"])
        canonical = connection.execute(
            "SELECT 1 FROM study_targets WHERE target_id = ? LIMIT 1",
            (target_id,),
        ).fetchone()
        if canonical is None:
            missing.append(target_id)
    return missing


def _normalized_subject(value: object) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return str(int(text))
    except ValueError:
        return None
