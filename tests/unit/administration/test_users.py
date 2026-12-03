"""Tests for trusted canonical-user administration."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from anki_builder_app.administration.actor import AdministrationActor
from anki_builder_app.administration.errors import (
    AdministrationBusyError,
    AdministrationNotFoundError,
)
from anki_builder_app.administration.users import UserAdministrationService


class RecordingRuntimeCleanup:
    def __init__(self) -> None:
        self.removed_target_ids: list[str] = []

    def remove_target(self, target_id: str) -> None:
        self.removed_target_ids.append(target_id)


class UserAdministrationServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.factory = MagicMock()
        self.work = MagicMock()
        self.factory.open.return_value.__enter__.return_value = self.work
        self.work.sync_queue.has_active_lease.return_value = False
        self.work.sync_queue.has_unfinished_mutation_recovery.return_value = False
        self.work.mutation_outcomes.has_unresolved_for_user.return_value = False
        self.work.accounts.account_for_user.return_value = None
        self.audit = MagicMock()
        self.actor = AdministrationActor.trusted_web_session("admin-session")
        self.runtime_cleanup = RecordingRuntimeCleanup()
        self.service = UserAdministrationService(
            identities=MagicMock(),
            unit_of_work=self.factory,
            audit=self.audit,
            runtime_cleanup=self.runtime_cleanup,
        )

    def test_save_and_rename_use_default_labels_and_transactional_audit(self) -> None:
        created = SimpleNamespace(id=7, display_name="old")
        saved = SimpleNamespace(id=7, display_name="Web User 22")
        self.work.identities.ensure_user_for_identity.return_value = created
        self.work.identities.update_user.return_value = saved

        result = self.service.save_user(
            actor=self.actor,
            subject_discord_user_id=22,
            display_name=" ",
        )
        self.assertIs(result, saved)
        self.work.identities.update_user.assert_called_once_with(7, "Web User 22")
        self.assertEqual(
            self.work.audit.record.call_args.args,
            ("administration.user.saved",),
        )

        self.setUp()
        self.work.identities.user_for_identity.return_value = created
        self.work.identities.update_user.return_value = saved
        result = self.service.rename_user(
            actor=self.actor,
            subject_discord_user_id=22,
            display_name=" ",
        )
        self.assertIs(result, saved)
        self.assertEqual(
            self.work.audit.record.call_args.args,
            ("administration.user.renamed",),
        )

    def test_rename_missing_user_and_save_failure_are_audited(self) -> None:
        self.work.identities.user_for_identity.return_value = None
        with self.assertRaises(AdministrationNotFoundError):
            self.service.rename_user(
                actor=self.actor,
                subject_discord_user_id=22,
                display_name="Managed",
            )
        self.assertEqual(self.audit.record.call_args.kwargs["outcome"], "failed")

        self.setUp()
        self.work.identities.ensure_user_for_identity.side_effect = RuntimeError(
            "database failed"
        )
        with self.assertRaisesRegex(RuntimeError, "database failed"):
            self.service.save_user(
                actor=self.actor,
                subject_discord_user_id=22,
                display_name="Managed",
            )
        self.assertEqual(self.audit.record.call_args.kwargs["outcome"], "failed")

    def test_delete_removes_metadata_and_requests_exact_runtime_cleanup(
        self,
    ) -> None:
        user = SimpleNamespace(id=7)
        self.work.identities.user_for_identity.return_value = user
        self.work.sync_queue.has_active_lease.return_value = False
        self.work.targets.delete_targets_for_user.return_value = (
            "safe-target",
            "../outside",
        )

        deleted = self.service.delete_user(
            actor=self.actor,
            subject_discord_user_id=22,
        )

        self.assertEqual(deleted.target_ids, ("safe-target", "../outside"))
        self.work.identities.delete_user.assert_called_once_with(7)
        self.assertEqual(
            self.runtime_cleanup.removed_target_ids,
            ["safe-target", "../outside"],
        )

    def test_delete_does_not_request_cleanup_when_commit_fails(self) -> None:
        self.work.identities.user_for_identity.return_value = SimpleNamespace(
            id=7
        )
        self.work.sync_queue.has_active_lease.return_value = False
        self.work.targets.delete_targets_for_user.return_value = (
            "safe-target",
        )
        self.factory.open.return_value.__exit__.side_effect = RuntimeError(
            "commit failed"
        )

        with self.assertRaisesRegex(RuntimeError, "commit failed"):
            self.service.delete_user(
                actor=self.actor,
                subject_discord_user_id=22,
            )

        self.assertEqual(self.runtime_cleanup.removed_target_ids, [])
        self.assertEqual(self.audit.record.call_args.kwargs["outcome"], "failed")

    def test_delete_translates_missing_and_active_sync(self) -> None:
        self.work.identities.user_for_identity.return_value = None
        with self.assertRaises(AdministrationNotFoundError):
            self.service.delete_user(
                actor=self.actor,
                subject_discord_user_id=22,
            )
        self.assertEqual(self.runtime_cleanup.removed_target_ids, [])

        self.setUp()
        self.work.identities.user_for_identity.return_value = SimpleNamespace(id=7)
        self.work.sync_queue.has_active_lease.return_value = True
        with self.assertRaises(AdministrationBusyError):
            self.service.delete_user(
                actor=self.actor,
                subject_discord_user_id=22,
            )
        self.assertEqual(self.audit.record.call_args.kwargs["outcome"], "failed")
        self.assertEqual(self.runtime_cleanup.removed_target_ids, [])

    def test_delete_refuses_unresolved_or_unfinished_mutation_recovery(self) -> None:
        self.work.identities.user_for_identity.return_value = SimpleNamespace(id=7)
        self.work.mutation_outcomes.has_unresolved_for_user.return_value = True

        with self.assertRaisesRegex(AdministrationBusyError, "mutation is unresolved"):
            self.service.delete_user(
                actor=self.actor,
                subject_discord_user_id=22,
            )

        self.work.targets.delete_targets_for_user.assert_not_called()
        self.work.identities.delete_user.assert_not_called()

        self.setUp()
        self.work.identities.user_for_identity.return_value = SimpleNamespace(id=7)
        self.work.sync_queue.has_unfinished_mutation_recovery.return_value = True

        with self.assertRaisesRegex(
            AdministrationBusyError,
            "synchronization is unfinished",
        ):
            self.service.delete_user(
                actor=self.actor,
                subject_discord_user_id=22,
            )

        self.work.targets.delete_targets_for_user.assert_not_called()
        self.work.identities.delete_user.assert_not_called()
        self.assertEqual(self.runtime_cleanup.removed_target_ids, [])

    def test_delete_refuses_account_owned_by_an_active_lifecycle(self) -> None:
        self.work.identities.user_for_identity.return_value = SimpleNamespace(id=7)

        for registration_status in ("maintenance", "syncing", "future-active"):
            with self.subTest(registration_status=registration_status):
                self.work.accounts.account_for_user.return_value = SimpleNamespace(
                    registration_status=registration_status
                )

                with self.assertRaisesRegex(
                    AdministrationBusyError,
                    "active lifecycle operation",
                ):
                    self.service.delete_user(
                        actor=self.actor,
                        subject_discord_user_id=22,
                    )

                self.work.targets.delete_targets_for_user.assert_not_called()
                self.work.sync_queue.delete_for_user.assert_not_called()
                self.work.identities.delete_user.assert_not_called()
                self.work.sync_queue.has_active_lease.assert_not_called()
                self.assertEqual(self.runtime_cleanup.removed_target_ids, [])


if __name__ == "__main__":
    unittest.main()
