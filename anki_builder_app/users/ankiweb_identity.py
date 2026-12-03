"""Account identity independent of refreshable AnkiWeb authentication keys."""

from __future__ import annotations

from collections.abc import Mapping

ACCOUNT_BINDING_VERSION_KEY = "ankiBuilderAccountBindingVersion"


def registration_sync_state(state: object) -> dict:
    """Opt explicit registrations into identity-checked credential loading.

    Existing runtime accounts are deliberately not migrated to this contract.
    """

    validate_registration_state(state)
    assert isinstance(state, Mapping)
    return {**state, ACCOUNT_BINDING_VERSION_KEY: 1}


def same_ankiweb_account(left: object, right: object) -> bool:
    """Reuse a collection only when both states identify the same account.

    ``hostNum`` and ``currentSyncUrl`` are routing hints, not account identity.
    Legacy state without a username can only prove identity with the exact
    same nonempty key and configured server.
    """

    if not isinstance(left, Mapping) or not isinstance(right, Mapping):
        return False
    if _server(left) != _server(right):
        return False
    left_user = _text(left.get("syncUser")).casefold()
    right_user = _text(right.get("syncUser")).casefold()
    if left_user and right_user:
        return left_user == right_user
    left_key = _text(left.get("syncKey"))
    return bool(left_key) and left_key == _text(right.get("syncKey"))


def validate_registration_state(state: object) -> None:
    """Reject invalid registration state without including credentials."""

    if not isinstance(state, Mapping) or not _text(state.get("syncKey")):
        raise ValueError("AnkiWeb registration is missing its authenticated login")


def _server(state: Mapping) -> str:
    return _text(state.get("customSyncUrl")).rstrip("/")


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""
