"""Migration of legacy profile and web-target rows into canonical user tables."""

from __future__ import annotations

import hashlib
import sqlite3

from anki_builder_app.persistence.sqlite import (
    sqlite_table_columns,
    sqlite_table_exists,
)

from .identities import DISCORD_IDENTITY_PROVIDER

LEGACY_LANGUAGE_DECK_DEFAULTS = {
    "chinese": ("Chinese::Discord Additions", "Chinese"),
    "japanese": ("Japanese::Discord Additions", "Japanese"),
}


def normalized_legacy_decks(
    language_pack_id: str,
    deck_name: str,
    lookup_deck_name: str,
) -> tuple[str, str]:
    """Return current defaults when stored values use retired deck defaults."""

    legacy_and_current = LEGACY_LANGUAGE_DECK_DEFAULTS.get(language_pack_id)
    if legacy_and_current is None:
        return deck_name, lookup_deck_name
    legacy, current = legacy_and_current
    normalized_deck = current if deck_name == legacy else deck_name
    normalized_lookup = current if lookup_deck_name == legacy else lookup_deck_name
    return normalized_deck, normalized_lookup


def migrate_legacy_profiles(connection: sqlite3.Connection) -> None:
    """Backfill canonical users, accounts, targets, and selections."""

    connection.row_factory = sqlite3.Row
    subjects = _legacy_subjects(connection)
    app_user_ids = {
        subject: _ensure_app_user(connection, subject, _legacy_user_details(connection, subject))
        for subject in sorted(subjects, key=int)
    }

    preferred_defaults: dict[tuple[int, str], tuple[int, str]] = {}
    for profile in _legacy_profiles(connection):
        subject = _optional_subject(profile["owner_user_id"])
        app_user_id = app_user_ids.get(subject) if subject is not None else None
        account_id = _ensure_account(
            connection,
            app_user_id=app_user_id,
            anki_connect_url=str(profile["anki_connect_url"] or ""),
        )
        target_id = str(profile["profile_id"])
        language_pack_id = str(profile["language_pack_id"])
        deck_name, lookup_deck_name = normalized_legacy_decks(
            language_pack_id,
            str(profile["deck_name"]),
            str(profile["lookup_deck_name"] or ""),
        )
        _insert_target(
            connection,
            target_id=target_id,
            app_user_id=app_user_id,
            account_id=account_id,
            display_name=str(profile["display_name"]),
            source_language=str(profile["source_language"]),
            target_language=str(profile["target_language"]),
            language_pack_id=language_pack_id,
            card_template_id=str(profile["card_template_id"]),
            deck_name=deck_name,
            lookup_deck_name=lookup_deck_name,
            model_name=str(profile["model_name"]),
            guild_id=_optional_id_text(profile["guild_id"]),
            channel_id=_optional_id_text(profile["channel_id"]),
            created_at=str(profile["created_at"] or ""),
            updated_at=str(profile["updated_at"] or ""),
        )
        if app_user_id is None:
            if bool(profile["is_default"]):
                preferred_defaults[(-1, language_pack_id)] = (1, target_id)
        else:
            rank = 1 if bool(profile["is_default"]) else 0
            _prefer_default(preferred_defaults, (app_user_id, language_pack_id), rank, target_id)

    for target in _legacy_web_targets(connection):
        target_id = str(target["profile_id"] or target["target_id"])
        if _target_exists(connection, target_id):
            continue
        subject = _optional_subject(target["owner_user_id"])
        app_user_id = app_user_ids.get(subject) if subject is not None else None
        endpoint_url = _legacy_endpoint_url(connection, str(target["endpoint_id"]))
        account_id = _ensure_account(
            connection,
            app_user_id=app_user_id,
            anki_connect_url=endpoint_url,
        )
        language_pack_id = str(target["language_pack_id"])
        _insert_target(
            connection,
            target_id=target_id,
            app_user_id=app_user_id,
            account_id=account_id,
            display_name=str(target["display_name"]),
            source_language=str(target["source_language"]),
            target_language=str(target["target_language"]),
            language_pack_id=language_pack_id,
            card_template_id=str(target["card_template_id"]),
            deck_name=str(target["deck_name"]),
            lookup_deck_name=str(target["lookup_deck_name"] or ""),
            model_name=str(target["model_name"]),
            guild_id=None,
            channel_id=None,
            created_at=str(target["created_at"] or ""),
            updated_at=str(target["updated_at"] or ""),
            enabled=bool(target["enabled"]),
        )
        if bool(target["default_for_language"]):
            owner_key = app_user_id if app_user_id is not None else -1
            _prefer_default(preferred_defaults, (owner_key, language_pack_id), 2, target_id)

    selected_by_user = _migrate_selections(connection, app_user_ids)
    for app_user_id, target_id in selected_by_user.items():
        row = connection.execute(
            "SELECT language_pack_id FROM study_targets WHERE target_id = ?",
            (target_id,),
        ).fetchone()
        if row is not None:
            _prefer_default(
                preferred_defaults,
                (app_user_id, str(row["language_pack_id"])),
                3,
                target_id,
            )

    _assign_defaults(connection, preferred_defaults)


def _legacy_subjects(connection: sqlite3.Connection) -> set[str]:
    subjects: set[str] = set()
    for table, column in (
        ("study_profiles", "owner_user_id"),
        ("study_profile_selections", "user_id"),
        ("web_app_users", "user_id"),
        ("web_anki_endpoints", "owner_user_id"),
        ("web_study_targets", "owner_user_id"),
    ):
        if not _column_exists(connection, table, column):
            continue
        for row in connection.execute(f"SELECT DISTINCT {column} FROM {table}"):
            subject = _optional_subject(row[0])
            if subject is not None:
                subjects.add(subject)
    return subjects


def _legacy_user_details(connection: sqlite3.Connection, subject: str) -> tuple[str, str, str, str]:
    if sqlite_table_exists(connection, "web_app_users"):
        columns = sqlite_table_columns(connection, "web_app_users")
        row = connection.execute(
            "SELECT * FROM web_app_users WHERE user_id = ? LIMIT 1",
            (subject,),
        ).fetchone()
        if row is not None:
            status = "disabled" if str(row["status"] or "").casefold() == "disabled" else "active"
            return (
                str(row["display_name"] or f"Discord User {subject}"),
                status,
                str(row["created_at"] or "") if "created_at" in columns else "",
                str(row["updated_at"] or "") if "updated_at" in columns else "",
            )
    if sqlite_table_exists(connection, "study_profiles"):
        row = connection.execute(
            """
            SELECT display_name, created_at, updated_at
            FROM study_profiles
            WHERE owner_user_id = ?
            ORDER BY updated_at DESC, profile_id
            LIMIT 1
            """,
            (subject,),
        ).fetchone()
        if row is not None:
            return str(row[0] or f"Discord User {subject}"), "active", str(row[1] or ""), str(row[2] or "")
    return f"Discord User {subject}", "active", "", ""


def _ensure_app_user(
    connection: sqlite3.Connection,
    subject: str,
    details: tuple[str, str, str, str],
) -> int:
    existing = connection.execute(
        """
        SELECT app_user_id FROM external_identities
        WHERE provider = ? AND provider_subject = ?
        """,
        (DISCORD_IDENTITY_PROVIDER, subject),
    ).fetchone()
    if existing is not None:
        return int(existing[0])
    display_name, status, created_at, updated_at = details
    cursor = connection.execute(
        """
        INSERT INTO app_users (display_name, status, created_at, updated_at)
        VALUES (?, ?, COALESCE(NULLIF(?, ''), CURRENT_TIMESTAMP), COALESCE(NULLIF(?, ''), CURRENT_TIMESTAMP))
        """,
        (display_name, status, created_at, updated_at),
    )
    app_user_id = cursor.lastrowid
    if app_user_id is None:
        raise RuntimeError("SQLite did not return a migrated app user id")
    connection.execute(
        """
        INSERT INTO external_identities (app_user_id, provider, provider_subject)
        VALUES (?, ?, ?)
        """,
        (int(app_user_id), DISCORD_IDENTITY_PROVIDER, subject),
    )
    return int(app_user_id)


def _legacy_profiles(connection: sqlite3.Connection) -> tuple[sqlite3.Row, ...]:
    if not sqlite_table_exists(connection, "study_profiles"):
        return ()
    lookup_expression = "lookup_deck_name" if _column_exists(
        connection, "study_profiles", "lookup_deck_name"
    ) else "'' AS lookup_deck_name"
    rows = connection.execute(
        f"""
        SELECT profile_id, display_name, anki_connect_url, deck_name, model_name,
               {lookup_expression}, source_language, target_language,
               language_pack_id, card_template_id, owner_user_id, guild_id,
               channel_id, is_default, created_at, updated_at
        FROM study_profiles
        ORDER BY updated_at, profile_id
        """
    ).fetchall()
    return tuple(rows)


def _legacy_web_targets(connection: sqlite3.Connection) -> tuple[sqlite3.Row, ...]:
    if not sqlite_table_exists(connection, "web_study_targets"):
        return ()
    return tuple(
        connection.execute(
            """
            SELECT target_id, profile_id, owner_user_id, endpoint_id,
                   display_name, source_language, target_language,
                   language_pack_id, card_template_id, deck_name,
                   lookup_deck_name, model_name, default_for_language,
                   enabled, created_at, updated_at
            FROM web_study_targets
            ORDER BY updated_at, target_id
            """
        ).fetchall()
    )


def _ensure_account(
    connection: sqlite3.Connection,
    *,
    app_user_id: int | None,
    anki_connect_url: str,
) -> str:
    account_id = (
        f"user-{app_user_id}"
        if app_user_id is not None
        else f"system-{hashlib.sha256(anki_connect_url.encode('utf-8')).hexdigest()[:16]}"
    )
    connection.execute(
        """
        INSERT INTO anki_accounts (
            account_id, app_user_id, anki_connect_url,
            registration_status, sync_status
        ) VALUES (?, ?, ?, 'unregistered', 'idle')
        ON CONFLICT(account_id) DO UPDATE SET
            anki_connect_url = CASE
                WHEN excluded.anki_connect_url <> '' THEN excluded.anki_connect_url
                ELSE anki_accounts.anki_connect_url
            END,
            updated_at = CURRENT_TIMESTAMP
        """,
        (account_id, app_user_id, anki_connect_url.strip()),
    )
    return account_id


def _insert_target(
    connection: sqlite3.Connection,
    *,
    target_id: str,
    app_user_id: int | None,
    account_id: str,
    display_name: str,
    source_language: str,
    target_language: str,
    language_pack_id: str,
    card_template_id: str,
    deck_name: str,
    lookup_deck_name: str,
    model_name: str,
    guild_id: str | None,
    channel_id: str | None,
    created_at: str,
    updated_at: str,
    enabled: bool = True,
) -> None:
    connection.execute(
        """
        INSERT INTO study_targets (
            target_id, app_user_id, anki_account_id, display_name,
            source_language, target_language, language_pack_id,
            card_template_id, deck_name, lookup_deck_name, model_name,
            enabled, default_for_language, guild_id, channel_id,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?,
                  COALESCE(NULLIF(?, ''), CURRENT_TIMESTAMP),
                  COALESCE(NULLIF(?, ''), CURRENT_TIMESTAMP))
        """,
        (
            target_id,
            app_user_id,
            account_id,
            display_name,
            source_language,
            target_language,
            language_pack_id,
            card_template_id,
            deck_name,
            lookup_deck_name,
            model_name,
            int(enabled),
            guild_id,
            channel_id,
            created_at,
            updated_at,
        ),
    )


def _migrate_selections(
    connection: sqlite3.Connection,
    app_user_ids: dict[str, int],
) -> dict[int, str]:
    selected: dict[int, str] = {}
    if not sqlite_table_exists(connection, "study_profile_selections"):
        return selected
    for row in connection.execute(
        "SELECT user_id, profile_id, created_at, updated_at FROM study_profile_selections"
    ):
        subject = _optional_subject(row["user_id"])
        if subject is None or subject not in app_user_ids:
            continue
        app_user_id = app_user_ids[subject]
        target_id = str(row["profile_id"])
        if not _target_exists(connection, target_id):
            continue
        connection.execute(
            """
            INSERT INTO study_target_selections (
                app_user_id, target_id, created_at, updated_at
            ) VALUES (?, ?, COALESCE(NULLIF(?, ''), CURRENT_TIMESTAMP),
                      COALESCE(NULLIF(?, ''), CURRENT_TIMESTAMP))
            ON CONFLICT(app_user_id) DO UPDATE SET
                target_id = excluded.target_id,
                updated_at = excluded.updated_at
            """,
            (app_user_id, target_id, str(row["created_at"] or ""), str(row["updated_at"] or "")),
        )
        selected[app_user_id] = target_id
    return selected


def _assign_defaults(
    connection: sqlite3.Connection,
    preferred: dict[tuple[int, str], tuple[int, str]],
) -> None:
    owned_groups = connection.execute(
        """
        SELECT app_user_id, language_pack_id
        FROM study_targets
        WHERE app_user_id IS NOT NULL AND enabled = 1
        GROUP BY app_user_id, language_pack_id
        """
    ).fetchall()
    for row in owned_groups:
        key = (int(row["app_user_id"]), str(row["language_pack_id"]))
        target_id = preferred.get(key, (-1, ""))[1]
        if not target_id:
            candidate = connection.execute(
                """
                SELECT target_id FROM study_targets
                WHERE app_user_id = ? AND language_pack_id = ? AND enabled = 1
                ORDER BY target_id LIMIT 1
                """,
                key,
            ).fetchone()
            target_id = str(candidate[0])
        connection.execute(
            "UPDATE study_targets SET default_for_language = (target_id = ?) WHERE app_user_id = ? AND language_pack_id = ?",
            (target_id, *key),
        )
    for (owner_key, language_pack_id), (_rank, target_id) in preferred.items():
        if owner_key != -1:
            continue
        connection.execute(
            """
            UPDATE study_targets
            SET default_for_language = (target_id = ?)
            WHERE app_user_id IS NULL AND language_pack_id = ?
            """,
            (target_id, language_pack_id),
        )


def _prefer_default(
    preferred: dict[tuple[int, str], tuple[int, str]],
    key: tuple[int, str],
    rank: int,
    target_id: str,
) -> None:
    current = preferred.get(key)
    candidate = (rank, target_id)
    if current is None or candidate > current:
        preferred[key] = candidate


def _legacy_endpoint_url(connection: sqlite3.Connection, endpoint_id: str) -> str:
    if not sqlite_table_exists(connection, "web_anki_endpoints"):
        return ""
    row = connection.execute(
        "SELECT anki_connect_url FROM web_anki_endpoints WHERE endpoint_id = ? LIMIT 1",
        (endpoint_id,),
    ).fetchone()
    return str(row[0] or "") if row is not None else ""


def _target_exists(connection: sqlite3.Connection, target_id: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM study_targets WHERE target_id = ? LIMIT 1",
        (target_id,),
    ).fetchone() is not None


def _optional_subject(value: object) -> str | None:
    text = str(value or "").strip()
    return str(int(text)) if text else None


def _optional_id_text(value: object) -> str | None:
    text = str(value or "").strip()
    return str(int(text)) if text else None


def _column_exists(connection: sqlite3.Connection, table: str, column: str) -> bool:
    return sqlite_table_exists(connection, table) and column in sqlite_table_columns(connection, table)
