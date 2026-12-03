"""Row conversion and validation shared by canonical SQLite adapters."""

from __future__ import annotations

import sqlite3

from .models import AnkiAccount, AnkiRuntime, AppUser, ExternalIdentity


def required_text(value: str, label: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{label} is required")
    return cleaned


def user_status(value: str) -> str:
    cleaned = value.strip().casefold()
    if cleaned not in {"active", "disabled"}:
        raise ValueError("user status must be active or disabled")
    return cleaned


def user_from_row(row: sqlite3.Row) -> AppUser:
    return AppUser(
        id=int(row["id"]),
        display_name=str(row["display_name"]),
        status=str(row["status"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def identity_from_row(row: sqlite3.Row) -> ExternalIdentity:
    return ExternalIdentity(
        app_user_id=int(row["app_user_id"]),
        provider=str(row["provider"]),
        provider_subject=str(row["provider_subject"]),
        created_at=str(row["created_at"]),
    )


def account_from_row(row: sqlite3.Row) -> AnkiAccount:
    return AnkiAccount(
        account_id=str(row["account_id"]),
        app_user_id=optional_int(row["app_user_id"]),
        display_label=str(row["display_label"]),
        anki_runtime_id=str(row["anki_runtime_id"]),
        anki_profile_name=str(row["anki_profile_name"]),
        registration_status=str(row["registration_status"]),
        sync_status=str(row["sync_status"]),
        last_sync_at=str(row["last_sync_at"]),
        last_successful_sync_at=str(row["last_successful_sync_at"]),
        last_sync_error=str(row["last_sync_error"]),
        registration_payload_json=str(row["registration_payload_json"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def runtime_from_row(row: sqlite3.Row) -> AnkiRuntime:
    return AnkiRuntime(
        runtime_id=str(row["runtime_id"]),
        display_name=str(row["display_name"]),
        anki_connect_url=str(row["anki_connect_url"]),
        enabled=bool(row["enabled"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def optional_int(value: object) -> int | None:
    text = str(value or "").strip()
    return int(text) if text else None
