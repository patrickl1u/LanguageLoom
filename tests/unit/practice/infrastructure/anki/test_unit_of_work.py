"""Tests for gateway-backed practice Anki units of work."""

from __future__ import annotations

from contextlib import contextmanager
import unittest

from anki_builder_app.anki_runtime import AnkiOperationPriority
from anki_builder_app.practice.infrastructure.anki.unit_of_work import (
    GatewayPracticeAnkiUnitOfWork,
)
from anki_builder_app.practice.infrastructure.anki.sync_policy import (
    PracticeSyncRequiredError,
)


class GatewayPracticeAnkiUnitOfWorkTests(unittest.TestCase):
    def test_one_gateway_session_owns_sync_and_repository_reads(self) -> None:
        client = RecordingClient()
        gateway = RecordingGateway(client)
        canonical = RecordingCanonicalUnitOfWork(gateway)
        unit = _practice_unit(gateway, canonical)

        with unit.open("practice_daily_plan") as access:
            access.sync_policy.ensure_fresh_progress()
            self.assertEqual(access.repository.count_due_cards(), 2)

        self.assertEqual(client.calls[0], ("sync", {}))
        self.assertIn(
            'deck:"Chinese::Practice" note:"Chinese Model" is:due',
            client.calls[1][1]["query"],
        )
        self.assertEqual(len(gateway.contexts), 1)
        operation = gateway.contexts[0]
        self.assertEqual(operation.runtime_id, "runtime-a")
        self.assertEqual(operation.profile_name, "AnkiBuilderUser-123")
        self.assertEqual(operation.account_id, "account-7")
        self.assertEqual(operation.app_user_id, 7)
        self.assertEqual(operation.actor_user_id, 123)
        self.assertEqual(operation.profile_id, "profile-a")
        self.assertEqual(operation.priority, AnkiOperationPriority.BACKGROUND)
        self.assertEqual(
            operation.profile_sync_state,
            {"syncKey": "stored-key", "hostNum": 4},
        )
        self.assertEqual(
            canonical.checks,
            ["active_lease", "unresolved_mutation", "mutation_recovery"],
        )
        self.assertTrue(canonical.opened_inside_runtime_lane)

    def test_progress_sync_rejects_each_durable_fence_before_client_sync(self) -> None:
        cases = (
            ({"active_lease": True}, "正在执行同步"),
            ({"unresolved_mutation": True}, "尚未解决"),
            ({"mutation_recovery": True}, "恢复尚未完成"),
        )
        for flags, expected_message in cases:
            with self.subTest(flags=flags):
                client = RecordingClient()
                gateway = RecordingGateway(client)
                canonical = RecordingCanonicalUnitOfWork(gateway, **flags)
                unit = _practice_unit(gateway, canonical)

                with unit.open("practice_daily_plan") as access:
                    with self.assertRaisesRegex(
                        PracticeSyncRequiredError,
                        expected_message,
                    ):
                        access.sync_policy.ensure_fresh_progress()

                self.assertEqual(client.calls, [])
                self.assertTrue(canonical.opened_inside_runtime_lane)


class RecordingGateway:
    def __init__(self, client) -> None:
        self.client = client
        self.contexts = []
        self.runtime_lane_active = False

    @contextmanager
    def open_session(self, context):
        self.contexts.append(context)
        self.runtime_lane_active = True
        try:
            yield self.client
        finally:
            self.runtime_lane_active = False


class RecordingCanonicalUnitOfWork:
    def __init__(
        self,
        gateway: RecordingGateway,
        *,
        active_lease: bool = False,
        unresolved_mutation: bool = False,
        mutation_recovery: bool = False,
    ) -> None:
        self.gateway = gateway
        self.active_lease = active_lease
        self.unresolved_mutation = unresolved_mutation
        self.mutation_recovery = mutation_recovery
        self.checks: list[str] = []
        self.opened_inside_runtime_lane = False
        self.sync_queue = _SyncQueue(self)
        self.mutation_outcomes = _MutationOutcomes(self)

    @contextmanager
    def open(self):
        self.opened_inside_runtime_lane = self.gateway.runtime_lane_active
        if not self.opened_inside_runtime_lane:
            raise AssertionError("canonical fence opened outside runtime lane")
        yield self


class _SyncQueue:
    def __init__(self, owner: RecordingCanonicalUnitOfWork) -> None:
        self.owner = owner

    def has_active_lease(self, app_user_id: int) -> bool:
        self.owner.checks.append("active_lease")
        if app_user_id != 7:
            raise AssertionError(app_user_id)
        return self.owner.active_lease

    def has_unfinished_mutation_recovery(self, app_user_id: int) -> bool:
        self.owner.checks.append("mutation_recovery")
        if app_user_id != 7:
            raise AssertionError(app_user_id)
        return self.owner.mutation_recovery


class _MutationOutcomes:
    def __init__(self, owner: RecordingCanonicalUnitOfWork) -> None:
        self.owner = owner

    def has_unresolved_for_user(self, app_user_id: int) -> bool:
        self.owner.checks.append("unresolved_mutation")
        if app_user_id != 7:
            raise AssertionError(app_user_id)
        return self.owner.unresolved_mutation


class RecordingClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def sync_full(self) -> None:
        self.calls.append(("sync", {}))

    def invoke(self, action, params=None, **kwargs):
        del kwargs
        payload = dict(params or {})
        self.calls.append((action, payload))
        if action == "findCards":
            return [1, 2]
        raise AssertionError(action)


def _practice_unit(
    gateway: RecordingGateway,
    canonical: RecordingCanonicalUnitOfWork,
) -> GatewayPracticeAnkiUnitOfWork:
    return GatewayPracticeAnkiUnitOfWork(
        gateway=gateway,
        canonical_unit_of_work=canonical,
        runtime_id="runtime-a",
        profile_name="AnkiBuilderUser-123",
        account_id="account-7",
        app_user_id=7,
        actor_user_id=123,
        profile_id="profile-a",
        priority=AnkiOperationPriority.BACKGROUND,
        profile_sync_state={"syncKey": "stored-key", "hostNum": 4},
        model_name="Chinese Model",
        deck_name="Chinese::Practice",
        sync_before_progress=True,
        allow_stale_progress=False,
    )


if __name__ == "__main__":
    unittest.main()
