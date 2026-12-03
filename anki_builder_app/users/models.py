"""Canonical multi-user persistence models."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AppUser:
    """One internal application user."""

    id: int
    display_name: str
    status: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class ExternalIdentity:
    """A provider subject associated with an application user."""

    app_user_id: int
    provider: str
    provider_subject: str
    created_at: str


@dataclass(frozen=True)
class AnkiRuntime:
    """One independently serialized headless Anki runtime."""

    runtime_id: str
    display_name: str
    anki_connect_url: str
    enabled: bool
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class AnkiAccount:
    """One user's registered or system Anki account."""

    account_id: str
    app_user_id: int | None
    display_label: str
    anki_runtime_id: str
    anki_profile_name: str
    registration_status: str
    sync_status: str
    last_sync_at: str
    last_sync_error: str
    registration_payload_json: str
    created_at: str
    updated_at: str
    last_successful_sync_at: str = ""

    @property
    def registration_payload(self) -> object:
        """Return the stored opaque registration payload as JSON data when possible."""

        try:
            return json.loads(self.registration_payload_json)
        except json.JSONDecodeError:
            return self.registration_payload_json

    def required_sync_state(self) -> dict[str, Any]:
        """Return validated AnkiWeb state for a profile-bound operation."""

        payload = self.registration_payload
        if not isinstance(payload, dict):
            raise ValueError("stored Anki sync state must be a JSON object")
        sync_key = payload.get("syncKey")
        if not isinstance(sync_key, str) or not sync_key.strip():
            raise ValueError("stored Anki sync state is missing syncKey")
        return dict(payload)
