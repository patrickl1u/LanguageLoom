"""Tests for actor-scoped Anki runtime profile command helpers."""

from __future__ import annotations

import unittest
from contextlib import contextmanager
from unittest.mock import Mock

from anki_builder_app.anki_runtime import AnkiProfileLoadMode
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.discord.commands.anki_profile import (
    _anki_profile_choices,
    _list_anki_profiles,
    _load_anki_profile,
)
from anki_builder_app.interfaces.discord.workflows.anki_profiles import (
    AnkiRuntimeProfileWorkflow,
)
from anki_builder_app.libs.anki_connect.fake_client import FakeAnkiConnectClient
from anki_builder_app.users import AnkiAccount, AppUser
from anki_builder_app.users.ports import AnkiAccountRepository, UserIdentityRepository


class AnkiProfileCommandTests(unittest.TestCase):
    """Verify command helpers preserve actor-owned profile boundaries."""

    def test_list_anki_profiles_formats_only_the_owned_profile(self) -> None:
        client = FakeAnkiConnectClient(
            current_profile="Another User",
            profiles=("Another User", "Owned Profile"),
        )

        message = _list_anki_profiles(_container(client), _context())

        self.assertIn("Your assigned Anki runtime profile:", message)
        self.assertIn("Profile: `Owned Profile`", message)
        self.assertNotIn("Another User", message)
        self.assertEqual(client.calls, [])

    def test_load_anki_profile_loads_only_the_owned_profile(self) -> None:
        client = FakeAnkiConnectClient(profiles=("Another User", "Owned Profile"))
        container = _container(client)

        message = _load_anki_profile(
            container,
            "Owned Profile",
            _context(),
        )

        self.assertIn("Verified your assigned Anki runtime profile:", message)
        self.assertIn("Profile: `Owned Profile`", message)
        self.assertEqual(client.calls, [])
        self.assertEqual(len(container.gateway.contexts), 1)
        operation = container.gateway.contexts[0]
        self.assertEqual(operation.profile_name, "Owned Profile")
        self.assertIs(operation.profile_load_mode, AnkiProfileLoadMode.EXISTING_ONLY)

    def test_load_anki_profile_rejects_another_profile(self) -> None:
        client = FakeAnkiConnectClient(profiles=("Another User", "Owned Profile"))

        with self.assertRaisesRegex(PermissionError, "only verify your assigned"):
            _load_anki_profile(
                _container(client),
                "Another User",
                _context(),
            )

        self.assertEqual(client.calls, [])

    def test_profile_name_choices_use_only_the_owned_assignment(self) -> None:
        client = FakeAnkiConnectClient(
            profiles=("Another User", "Owned Profile"),
        )

        choices = _anki_profile_choices(
            _container(client),
            "owned",
            _context(),
        )

        self.assertEqual(
            [(choice.name, choice.value) for choice in choices],
            [("Owned Profile", "Owned Profile")],
        )
        self.assertEqual(client.calls, [])


class _Container:
    def __init__(
        self,
        client: FakeAnkiConnectClient,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
    ) -> None:
        self.gateway = _Gateway(client)
        self.identities = identities
        self.accounts = accounts
        self.context: DiscordRequestContext | None = None

    def __call__(self, dependencies: dict[type, object]) -> "_Container":
        context = dependencies.get(DiscordRequestContext)
        if not isinstance(context, DiscordRequestContext):
            raise AssertionError("DiscordRequestContext is required")
        self.context = context
        return self

    def __enter__(self) -> "_Container":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        del exc_type, exc, tb

    def get(self, dependency_type: type):
        if dependency_type is AnkiRuntimeProfileWorkflow and self.context is not None:
            return AnkiRuntimeProfileWorkflow(
                gateway=self.gateway,
                identities=self.identities,
                accounts=self.accounts,
                context=self.context,
            )
        raise LookupError(dependency_type)


def _container(client: FakeAnkiConnectClient) -> _Container:
    identities = Mock(spec=UserIdentityRepository)
    identities.user_for_identity.return_value = AppUser(
        id=7,
        display_name="Actor",
        status="active",
        created_at="",
        updated_at="",
    )
    accounts = Mock(spec=AnkiAccountRepository)
    accounts.account_for_user.return_value = AnkiAccount(
        account_id="account-7",
        app_user_id=7,
        display_label="Actor's Anki",
        anki_runtime_id="runtime-a",
        anki_profile_name="Owned Profile",
        registration_status="registered",
        sync_status="succeeded",
        last_sync_at="",
        last_sync_error="",
        registration_payload_json="{}",
        created_at="",
        updated_at="",
    )
    return _Container(client, identities, accounts)


def _context() -> DiscordRequestContext:
    return DiscordRequestContext(user_id=123)


class _Gateway:
    def __init__(self, client: FakeAnkiConnectClient) -> None:
        self.client = client
        self.contexts = []

    @contextmanager
    def open_session(self, context):
        self.contexts.append(context)
        yield self.client


if __name__ == "__main__":
    unittest.main()
