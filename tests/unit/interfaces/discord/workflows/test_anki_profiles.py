"""Tests for actor-scoped runtime Anki profile debug workflow."""

from __future__ import annotations

import unittest
from collections.abc import Mapping
from contextlib import contextmanager
from typing import Any
from unittest.mock import Mock

from anki_builder_app.anki_runtime import AnkiProfileLoadMode
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.discord.workflows.anki_profiles import (
    AnkiRuntimeProfileWorkflow,
)
from anki_builder_app.users import AnkiAccount, AppUser
from anki_builder_app.users.ports import AnkiAccountRepository, UserIdentityRepository


class AnkiRuntimeProfileWorkflowTests(unittest.TestCase):
    """Verify debug access never escapes the actor's canonical assignment."""

    def test_list_profiles_verifies_only_the_owned_profile(self) -> None:
        client = RecordingClient({})
        workflow, gateway = _workflow(client)

        status = workflow.list_profiles()

        self.assertEqual(status.runtime_id, "runtime-a")
        self.assertEqual(status.profile_name, "Owned Profile")
        self.assertTrue(status.present)
        self.assertEqual(client.calls, [])
        operation = gateway.contexts[0]
        self.assertEqual(operation.runtime_id, "runtime-a")
        self.assertEqual(operation.profile_name, "Owned Profile")
        self.assertEqual(operation.account_id, "account-7")
        self.assertEqual(operation.app_user_id, 7)
        self.assertEqual(operation.actor_user_id, 123)
        self.assertIs(operation.profile_load_mode, AnkiProfileLoadMode.EXISTING_ONLY)

    def test_profile_list_message_never_contains_runtime_inventory(self) -> None:
        workflow, _gateway = _workflow(RecordingClient({}))

        message = workflow.format_profile_list()

        self.assertIn("Your assigned Anki runtime profile:", message)
        self.assertIn("Profile: `Owned Profile`", message)
        self.assertIn("Runtime: `runtime-a`", message)
        self.assertNotIn("Another User", message)

    def test_load_profile_opens_only_the_owned_profile(self) -> None:
        client = RecordingClient({})
        workflow, _gateway = _workflow(client)

        result = workflow.load_profile(" Owned Profile ")

        self.assertEqual(result, "Owned Profile")
        self.assertEqual(client.calls, [])

    def test_load_profile_rejects_another_name_before_opening_runtime(self) -> None:
        workflow, gateway = _workflow(RecordingClient({}))

        with self.assertRaisesRegex(PermissionError, "only verify your assigned"):
            workflow.load_profile("Another User")

        self.assertEqual(gateway.contexts, [])

    def test_load_profile_rejects_blank_name(self) -> None:
        workflow, gateway = _workflow(RecordingClient({}))

        with self.assertRaisesRegex(ValueError, "profile_name is required"):
            workflow.load_profile("  ")

        self.assertEqual(gateway.contexts, [])

    def test_autocomplete_returns_only_the_owned_profile_without_runtime_access(self) -> None:
        workflow, gateway = _workflow(RecordingClient({}))

        matching = workflow.autocomplete_profiles("owned")
        missing = workflow.autocomplete_profiles("another")

        self.assertEqual(
            [(suggestion.label, suggestion.profile_name) for suggestion in matching],
            [("Owned Profile", "Owned Profile")],
        )
        self.assertEqual(missing, [])
        self.assertEqual(gateway.contexts, [])

    def test_missing_identity_cannot_inspect_runtime(self) -> None:
        workflow, gateway = _workflow(RecordingClient({}), identity_present=False)

        with self.assertRaisesRegex(LookupError, "/setup"):
            workflow.list_profiles()

        self.assertEqual(gateway.contexts, [])

    def test_missing_account_cannot_inspect_runtime(self) -> None:
        workflow, gateway = _workflow(RecordingClient({}), account_present=False)

        with self.assertRaisesRegex(LookupError, "/setup"):
            workflow.list_profiles()

        self.assertEqual(gateway.contexts, [])

    def test_unregistered_account_cannot_inspect_runtime(self) -> None:
        workflow, gateway = _workflow(
            RecordingClient({}),
            account=_account(registration_status="syncing"),
        )

        with self.assertRaisesRegex(PermissionError, "/setup"):
            workflow.list_profiles()

        self.assertEqual(gateway.contexts, [])


class RecordingClient:
    def __init__(self, results: dict[str, object]) -> None:
        self.results = results
        self.calls: list[tuple[str, dict[str, object]]] = []

    def invoke(
        self,
        action: str,
        params: Mapping[str, object] | None = None,
        *,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ) -> Any:
        del timeout_seconds, deadline_monotonic
        payload = dict(params) if params is not None else {}
        self.calls.append((action, payload))
        return self.results[action]


class RecordingGateway:
    def __init__(self, client: RecordingClient) -> None:
        self.client = client
        self.contexts = []

    @contextmanager
    def open_session(self, context):
        self.contexts.append(context)
        yield self.client


def _workflow(
    client: RecordingClient,
    *,
    identity_present: bool = True,
    account_present: bool = True,
    account: AnkiAccount | None = None,
) -> tuple[AnkiRuntimeProfileWorkflow, RecordingGateway]:
    identities = Mock(spec=UserIdentityRepository)
    identities.user_for_identity.return_value = (
        _app_user() if identity_present else None
    )
    accounts = Mock(spec=AnkiAccountRepository)
    accounts.account_for_user.return_value = (
        account or _account() if account_present else None
    )
    gateway = RecordingGateway(client)
    return (
        AnkiRuntimeProfileWorkflow(
            gateway=gateway,
            identities=identities,
            accounts=accounts,
            context=DiscordRequestContext(user_id=123),
        ),
        gateway,
    )


def _app_user() -> AppUser:
    return AppUser(
        id=7,
        display_name="Actor",
        status="active",
        created_at="",
        updated_at="",
    )


def _account(*, registration_status: str = "registered") -> AnkiAccount:
    return AnkiAccount(
        account_id="account-7",
        app_user_id=7,
        display_label="Actor's Anki",
        anki_runtime_id="runtime-a",
        anki_profile_name="Owned Profile",
        registration_status=registration_status,
        sync_status="succeeded",
        last_sync_at="",
        last_sync_error="",
        registration_payload_json="{}",
        created_at="",
        updated_at="",
    )


if __name__ == "__main__":
    unittest.main()
