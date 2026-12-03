"""Reset safety across lost responses and durable cleanup lease turnover."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from anki_builder_app.registration.config import RegistrationInstanceConfig
from anki_builder_app.registration.reset import (
    RegistrationPod,
    RegistrationResetService,
    RegistrationResetWorker,
    RegistrationWorkload,
)
from anki_builder_app.registration.sqlite_repository import SqliteRegistrationRepository
from tests.helpers.canonical_users import canonical_user_adapters


class PodControl:
    """An external peer with separately controllable list and direct observations."""

    def __init__(self) -> None:
        self.old = RegistrationPod("desktop-old", "old-uid", "deployment-uid", False, True, True)
        self.workload = RegistrationWorkload("deployment-uid", True, True, (self.old,))
        self.current: RegistrationPod | None = self.old
        self.deleted: list[str] = []
        self.lose_delete_response = False
        self.inspections = 0

    def inspect(self, instance_id: str) -> RegistrationWorkload:
        assert instance_id == "registration-1"
        self.inspections += 1
        return self.workload

    def pod(self, instance_id: str, name: str) -> RegistrationPod | None:
        assert instance_id == "registration-1" and name == self.old.name
        return self.current

    def delete(self, instance_id: str, pod: RegistrationPod) -> None:
        assert instance_id == "registration-1" and pod.uid == self.old.uid
        self.deleted.append(pod.uid)
        self.current = replace(pod, terminating=True)
        if self.lose_delete_response:
            raise TimeoutError("response lost")

    def replaced(self) -> RegistrationPod:
        replacement = replace(self.old, name="desktop-new", uid="new-uid")
        self.workload = replace(self.workload, pods=(replacement,))
        self.current = None
        return replacement


class RegistrationResetServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.users = canonical_user_adapters(Path(directory.name) / "profiles.sqlite3")
        self.repository = SqliteRegistrationRepository(self.users.database, session_ttl_seconds=300)
        self.repository.seed_instances((RegistrationInstanceConfig(
            id="registration-1", anki_connect_url="http://desktop:8765",
            vnc_host="desktop", vnc_port=5900,
        ),))
        self.claim = self.repository.claim_instance_cleanup("registration-1")
        self.assertIsNotNone(self.claim)
        self.pods = PodControl()
        self.service = RegistrationResetService(self.repository, self.pods)

    def test_old_pod_must_disappear_and_replacement_must_be_ready(self) -> None:
        self.assertFalse(self.service.advance(self.claim))
        self.assertEqual(self.pods.deleted, ["old-uid"])
        self.assertFalse(self.service.advance(self.claim))
        self.assertEqual(self.pods.deleted, ["old-uid"])
        replacement = self.pods.replaced()
        for pending in (
            replace(replacement, ready=False),
            replace(replacement, disposable=False),
            replace(replacement, terminating=True),
        ):
            with self.subTest(pending=pending):
                self.pods.workload = replace(self.pods.workload, pods=(pending,))
                self.assertFalse(self.service.advance(self.claim))
                self.assertEqual(self.repository.list_instances()[0].lifecycle_status, "cleaning")
        self.pods.workload = replace(self.pods.workload, pods=(replacement,))
        self.assertTrue(self.service.advance(self.claim))
        self.assertEqual(self.repository.list_instances()[0].lifecycle_status, "available")

    def test_missing_from_list_is_not_proof_old_pod_was_deleted(self) -> None:
        self.assertFalse(self.service.advance(self.claim))
        self.pods.replaced()
        self.pods.current = replace(self.pods.old, terminating=True)
        self.assertFalse(self.service.advance(self.claim))
        self.assertFalse(self.repository.reset_completed(self.claim))

    def test_lost_delete_response_and_new_lease_keep_original_target(self) -> None:
        self.pods.lose_delete_response = True
        with self.assertRaises(TimeoutError):
            self.service.advance(self.claim)
        ticket = self.repository.reset_ticket(self.claim)
        self.assertEqual(ticket.pod_uid, "old-uid")
        self.assertTrue(self.repository.fail_instance_cleanup(self.claim, "reset pending"))
        retry = self.repository.claim_instance_cleanup("registration-1")
        self.assertIsNotNone(retry)
        restarted = SqliteRegistrationRepository(self.users.database, session_ttl_seconds=300)
        service = RegistrationResetService(restarted, self.pods)
        self.assertFalse(service.advance(retry))
        self.assertEqual(restarted.reset_ticket(retry), ticket)
        self.pods.replaced()
        self.assertTrue(service.advance(retry))
        self.assertEqual(self.pods.deleted, ["old-uid"])

    def test_completed_request_replay_does_not_touch_next_users_desktop(self) -> None:
        self.assertFalse(self.service.advance(self.claim))
        self.pods.replaced()
        self.assertTrue(self.service.advance(self.claim))
        owner = self.users.identities.create_user("Next Owner")
        offered = self.repository.request_session(app_user_id=owner.id, web_session_id="next-browser")
        session = self.repository.accept_session(app_user_id=owner.id, web_session_id="next-browser")
        self.assertEqual(offered.state, "turn_ready")
        self.assertTrue(session.started)
        inspections = self.pods.inspections
        self.assertTrue(self.service.advance(self.claim))
        self.assertEqual(self.pods.inspections, inspections)
        self.assertEqual(self.repository.list_instances()[0].reserved_session_id, session.session.id)

    def test_stale_lease_cannot_issue_cluster_request(self) -> None:
        self.assertTrue(self.repository.fail_instance_cleanup(self.claim, "retry"))
        self.assertIsNotNone(self.repository.claim_instance_cleanup("registration-1"))
        with self.assertRaisesRegex(ValueError, "lease was lost"):
            self.service.advance(self.claim)
        self.assertEqual(self.pods.inspections, 0)
        self.assertEqual(self.pods.deleted, [])

    def test_deployment_recreation_and_wrong_pod_owner_fail_closed(self) -> None:
        self.assertFalse(self.service.advance(self.claim))
        self.pods.replaced()
        self.pods.workload = replace(self.pods.workload, deployment_uid="other-deployment")
        with self.assertRaisesRegex(ValueError, "deployment changed"):
            self.service.advance(self.claim)
        self.pods.workload = replace(self.pods.workload, deployment_uid="deployment-uid",
                                    pods=(replace(self.pods.old, deployment_uid="unrelated"),))
        with self.assertRaisesRegex(ValueError, "ownership"):
            self.service.advance(self.claim)
        self.assertFalse(self.repository.reset_completed(self.claim))

    def test_unsafe_or_ambiguous_workload_does_not_select_deletion_target(self) -> None:
        self.pods.workload = replace(self.pods.workload, disposable=False)
        with self.assertRaisesRegex(ValueError, "not disposable"):
            self.service.advance(self.claim)
        for workload in (
            replace(self.pods.workload, disposable=True, active=False),
            replace(self.pods.workload, disposable=True, pods=()),
            replace(self.pods.workload, disposable=True, pods=(self.pods.old, self.pods.old)),
        ):
            with self.subTest(workload=workload):
                self.pods.workload = workload
                self.assertFalse(self.service.advance(self.claim))
                self.assertIsNone(self.repository.reset_ticket(self.claim))
        self.assertEqual(self.pods.deleted, [])

    def test_ticket_cannot_be_changed_or_completed_with_the_original_pod(self) -> None:
        self.assertFalse(self.service.advance(self.claim))
        ticket = self.repository.reset_ticket(self.claim)
        with self.assertRaisesRegex(ValueError, "target changed"):
            self.repository.save_reset_ticket(self.claim, replace(ticket, pod_uid="new-uid"))
        self.assertEqual(self.repository.reset_ticket(self.claim), ticket)
        with self.assertRaisesRegex(ValueError, "different UID"):
            self.repository.complete_instance_replacement(self.claim, ticket, ticket.pod_uid)
        self.assertEqual(self.repository.list_instances()[0].lifecycle_status, "cleaning")

    def test_worker_retains_ticket_and_quarantine_until_replacement_ready(self) -> None:
        self.repository.fail_instance_cleanup(self.claim, "pending")
        worker = RegistrationResetWorker(self.repository, self.service)
        self.assertFalse(worker.advance("registration-1"))
        self.assertEqual(self.repository.list_instances()[0].lifecycle_status, "cleanup_required")
        self.assertFalse(worker.advance("registration-1"))
        self.assertEqual(self.pods.deleted, ["old-uid"])
        self.pods.replaced()
        self.assertTrue(worker.advance("registration-1"))
        self.assertEqual(self.repository.list_instances()[0].lifecycle_status, "available")
        self.assertFalse(worker.advance("registration-1"))
        self.assertEqual(self.pods.deleted, ["old-uid"])

    def test_worker_failure_is_sanitized_and_does_not_discard_reset_ticket(self) -> None:
        self.repository.fail_instance_cleanup(self.claim, "pending")
        self.pods.lose_delete_response = True
        worker = RegistrationResetWorker(self.repository, self.service)
        with self.assertLogs("anki_builder_app.registration.reset", level="WARNING") as logs:
            self.assertFalse(worker.advance("registration-1"))
        self.assertNotIn("response lost", " ".join(logs.output))
        instance = self.repository.list_instances()[0]
        self.assertEqual(instance.lifecycle_status, "cleanup_required")
        self.assertEqual(instance.cleanup_error, "Desktop reset failed (TimeoutError)")
        retry = self.repository.claim_instance_cleanup("registration-1")
        self.assertEqual(self.repository.reset_ticket(retry).pod_uid, "old-uid")


if __name__ == "__main__":
    unittest.main()
