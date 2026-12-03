"""Tests for trusted onboarding decisions."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from anki_builder_app.administration.actor import AdministrationActor
from anki_builder_app.administration.errors import AdministrationConflictError
from anki_builder_app.administration.errors import AdministrationBusyError
from anki_builder_app.administration.onboarding import OnboardingDecisionService
from anki_builder_app.user_onboarding.models import OnboardingRequest


def _request(status: str) -> OnboardingRequest:
    return OnboardingRequest(
        app_user_id=7,
        discord_user_id=22,
        display_name="Managed",
        status=status,
        selected_language_pack_id="",
        target_id="",
        sync_status="",
        sync_error="",
    )


class OnboardingDecisionServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.factory = MagicMock()
        self.work = MagicMock()
        self.factory.open.return_value.__enter__.return_value = self.work
        self.audit = MagicMock()
        self.service = OnboardingDecisionService(self.factory, self.audit)
        self.actor = AdministrationActor.trusted_web_session("admin-session")
        self.work.identities.identity_for_user.return_value = SimpleNamespace(
            provider_subject="22"
        )
        self.work.accounts.account_for_user.return_value = None
        self.work.sync_queue.has_active_lease.return_value = False
        self.work.mutation_outcomes.has_unresolved_for_user.return_value = False
        self.work.sync_queue.has_unfinished_mutation_recovery.return_value = False
        self.work.sync_queue.has_unfinished_sync.return_value = False

    def test_approve_and_deny_use_transactional_repository_and_audit(self) -> None:
        self.work.onboarding.approve.return_value = _request("approved")
        approved = self.service.approve(
            actor=self.actor,
            subject_app_user_id=7,
        )
        self.assertEqual(approved.status, "approved")
        self.work.onboarding.approve.assert_called_once_with(
            app_user_id=7,
            approved_by_app_user_id=None,
        )
        self.assertEqual(
            self.work.audit.record.call_args.args,
            ("administration.onboarding.approved",),
        )

        self.setUp()
        self.work.onboarding.deny.return_value = _request("denied")
        denied = self.service.deny(
            actor=self.actor,
            subject_app_user_id=7,
        )
        self.assertEqual(denied.status, "denied")
        self.assertEqual(
            self.work.audit.record.call_args.args,
            ("administration.onboarding.denied",),
        )

    def test_admission_pause_is_transactional_and_audited(self) -> None:
        self.work.onboarding.set_admission_paused.return_value = True

        paused = self.service.set_admission_paused(
            actor=self.actor,
            paused=True,
        )

        self.assertTrue(paused)
        self.work.onboarding.set_admission_paused.assert_called_once_with(True)
        self.work.audit.record.assert_called_once()
        self.assertEqual(
            self.work.audit.record.call_args.args,
            ("administration.onboarding.admission_paused",),
        )
        self.assertEqual(
            self.work.audit.record.call_args.kwargs["details"]["paused"],
            True,
        )

    def test_admission_pause_failure_is_audited(self) -> None:
        self.work.onboarding.set_admission_paused.side_effect = RuntimeError(
            "database unavailable"
        )

        with self.assertRaisesRegex(RuntimeError, "database unavailable"):
            self.service.set_admission_paused(
                actor=self.actor,
                paused=False,
            )

        self.audit.record.assert_called_once()
        self.assertEqual(
            self.audit.record.call_args.args,
            ("administration.onboarding.admission_control_failed",),
        )

    def test_missing_subject_identity_is_allowed_in_audit_context(self) -> None:
        self.work.identities.identity_for_user.return_value = None
        self.work.onboarding.approve.return_value = _request("approved")

        self.service.approve(
            actor=self.actor,
            subject_app_user_id=7,
        )

        self.assertIsNone(
            self.work.audit.record.call_args.kwargs["context"].subject_user_id
        )

    def test_repository_conflict_is_translated_and_failure_is_audited(self) -> None:
        self.work.onboarding.approve.side_effect = ValueError("already approved")

        with self.assertRaisesRegex(AdministrationConflictError, "already approved"):
            self.service.approve(
                actor=self.actor,
                subject_app_user_id=7,
            )

        event = self.audit.record.call_args
        self.assertEqual(
            event.args,
            ("administration.onboarding.approve_failed",),
        )
        self.assertEqual(event.kwargs["outcome"], "failed")
        self.assertEqual(event.kwargs["details"]["subject_app_user_id"], 7)

    def test_approval_rejects_preexisting_account_without_side_effects(self) -> None:
        self.work.accounts.account_for_user.return_value = SimpleNamespace(
            registration_status="registered"
        )

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "cannot replace an existing Anki account",
        ):
            self.service.approve(
                actor=self.actor,
                subject_app_user_id=7,
            )

        self.work.onboarding.approve.assert_not_called()
        self.work.audit.record.assert_not_called()

    def test_approval_observes_every_collection_mutation_fence(self) -> None:
        fences = (
            (self.work.sync_queue.has_active_lease, "synchronization is active"),
            (
                self.work.mutation_outcomes.has_unresolved_for_user,
                "mutation is unresolved",
            ),
            (
                self.work.sync_queue.has_unfinished_mutation_recovery,
                "mutation recovery is pending",
            ),
        )
        for fence, message in fences:
            with self.subTest(message=message):
                self.setUp()
                fence = {
                    "synchronization is active": self.work.sync_queue.has_active_lease,
                    "mutation is unresolved": (
                        self.work.mutation_outcomes.has_unresolved_for_user
                    ),
                    "mutation recovery is pending": (
                        self.work.sync_queue.has_unfinished_mutation_recovery
                    ),
                }[message]
                fence.return_value = True

                with self.assertRaisesRegex(AdministrationBusyError, message):
                    self.service.approve(
                        actor=self.actor,
                        subject_app_user_id=7,
                    )

                self.work.onboarding.approve.assert_not_called()
                self.work.audit.record.assert_not_called()


if __name__ == "__main__":
    unittest.main()
