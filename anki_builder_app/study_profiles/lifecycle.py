"""Shared account lifecycle policy for profile metadata writes."""

from anki_builder_app.users.ports import AnkiAccountRepository


def require_profile_metadata_write_ready(
    accounts: AnkiAccountRepository,
    app_user_id: int,
) -> None:
    """Do not change target routing under an owned account lifecycle fence."""

    account = accounts.account_for_user(app_user_id)
    if account is not None and account.registration_status in {
        "maintenance",
        "syncing",
    }:
        raise PermissionError(
            "study profile routing cannot change during an account lifecycle operation"
        )
