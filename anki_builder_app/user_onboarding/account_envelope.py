"""Fail-closed account binding used by the onboarding workflow."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.users import AnkiAccount
from anki_builder_app.users.profile_names import (
    anki_profile_name_for_discord_user,
)


@dataclass(frozen=True, slots=True)
class OnboardingAccountEnvelope:
    """Exact mutable fields of the unregistered account onboarding owns."""

    account_id: str
    app_user_id: int
    display_label: str
    anki_runtime_id: str
    anki_profile_name: str

    def matches(self, account: AnkiAccount | None) -> bool:
        """Return whether the account is still untouched onboarding state."""

        return bool(
            account is not None
            and account.account_id == self.account_id
            and account.app_user_id == self.app_user_id
            and account.display_label == self.display_label
            and account.anki_runtime_id == self.anki_runtime_id
            and account.anki_profile_name == self.anki_profile_name
            and account.registration_status == "unregistered"
            and account.sync_status == "idle"
            and account.last_sync_at == ""
            and account.last_sync_error == ""
            and account.registration_payload_json == "{}"
            and account.created_at == account.updated_at
        )


def onboarding_account_envelope(
    *,
    app_user_id: int,
    discord_user_id: int,
    display_label: str,
    anki_runtime_id: str,
) -> OnboardingAccountEnvelope:
    """Build the one account envelope this onboarding request may publish."""

    return OnboardingAccountEnvelope(
        account_id=f"user-{int(app_user_id)}",
        app_user_id=int(app_user_id),
        display_label=display_label,
        anki_runtime_id=anki_runtime_id,
        anki_profile_name=anki_profile_name_for_discord_user(discord_user_id),
    )
