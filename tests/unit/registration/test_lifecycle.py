"""Browser requests reserve/quarantine; only trusted background reset releases."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
import tempfile
import unittest

from anki_builder_app.registration.config import RegistrationInstanceConfig
from anki_builder_app.registration.lifecycle import RegistrationLifecycleService
from anki_builder_app.registration.sqlite_repository import SqliteRegistrationRepository
from tests.helpers.canonical_users import canonical_user_adapters


class RegistrationLifecycleServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.users = canonical_user_adapters(Path(directory.name) / "profiles.sqlite3")
        self.owner = self.users.identities.create_user("Owner")
        self.replacement = self.users.identities.create_user("Replacement")
        self.repository = SqliteRegistrationRepository(self.users.database, session_ttl_seconds=300)
        self.instance = RegistrationInstanceConfig("registration-1", "http://desktop:8765", "desktop", 5900)
        self.repository.seed_instances((self.instance,))
        self.service = RegistrationLifecycleService(self.repository)

    def ready(self) -> None:
        with self.users.database.connect() as connection:
            connection.execute("UPDATE web_registration_instances SET lifecycle_status = 'available'")

    def start(self):
        offered = self.service.request_session(
            app_user_id=self.owner.id, web_session_id="owner-browser", actor_user_id=101,
        )
        if offered.state != "turn_ready":
            return offered
        return self.service.accept_session(
            app_user_id=self.owner.id, web_session_id="owner-browser", actor_user_id=101,
        )

    def test_new_desktop_cannot_be_allocated_before_initial_trusted_reset(self) -> None:
        self.assertFalse(self.start().started)
        self.assertEqual(self.repository.list_instances()[0].lifecycle_status, "cleanup_required")

    def test_healthy_desktop_can_be_allocated_while_peer_waits_for_reset(self) -> None:
        self.ready()
        self.repository.seed_instances((self.instance, replace(self.instance, id="registration-2")))
        self.assertTrue(self.start().started)
        self.assertEqual(self.repository.list_instances()[1].lifecycle_status, "cleanup_required")

    def test_cancel_and_expiry_revoke_access_without_releasing_used_desktop(self) -> None:
        self.ready()
        started = self.start()
        self.assertTrue(self.service.cancel_session(
            session=started.session, web_session_id="owner-browser",
            app_user_id=self.owner.id, actor_user_id=101,
        ))
        self.assertFalse(self.service.expire_session(
            session=started.session, web_session_id="owner-browser",
            app_user_id=self.owner.id, actor_user_id=101,
        ))
        self.assertIsNone(self.repository.validate_session_token(
            session_id=started.session.id, token=started.token,
            web_session_id="owner-browser", app_user_id=self.owner.id,
        ))
        self.assertFalse(self.service.request_session(
            app_user_id=self.replacement.id, web_session_id="other", actor_user_id=202,
        ).started)
        self.assertEqual(self.repository.list_instances()[0].lifecycle_status, "cleanup_required")

    def test_recovery_only_confirms_quarantined_instances_not_reserved_ones(self) -> None:
        self.assertTrue(self.service.recover_instance("registration-1", actor_user_id=101))
        self.ready()
        self.assertTrue(self.start().started)
        self.assertFalse(self.service.recover_instance("registration-1", actor_user_id=101))
        self.assertFalse(self.service.recover_instance("production-anki", actor_user_id=101))

    def test_deleted_owner_does_not_make_a_used_desktop_available(self) -> None:
        self.ready()
        self.assertTrue(self.start().started)
        self.users.identities.delete_user(self.owner.id)
        self.assertFalse(self.service.request_session(
            app_user_id=self.replacement.id, web_session_id="other", actor_user_id=202,
        ).started)
        self.assertEqual(self.repository.list_instances()[0].lifecycle_status, "cleanup_required")

    def test_finishing_cannot_expire_and_finished_desktop_requires_replacement(self) -> None:
        self.ready()
        started = self.start()
        self.assertTrue(self.repository.begin_finish_session(
            session_id=started.session.id, web_session_id="owner-browser", app_user_id=self.owner.id,
        ))
        self.assertFalse(self.service.expire_session(
            session=started.session, web_session_id="owner-browser",
            app_user_id=self.owner.id, actor_user_id=101,
        ))
        self.repository.finish_session(started.session.id, self.owner.id)
        self.assertEqual(self.repository.list_instances()[0].lifecycle_status, "cleanup_required")

    def test_failed_save_resumes_only_before_deadline(self) -> None:
        self.ready()
        started = self.start()
        for session, expected in (
            (started.session, "reserved"),
            (replace(started.session, started_at=(datetime.now(UTC) - timedelta(hours=1)).isoformat()),
             "cleanup_required"),
        ):
            with self.subTest(expected=expected):
                self.assertTrue(self.repository.begin_finish_session(
                    session_id=started.session.id, web_session_id="owner-browser", app_user_id=self.owner.id,
                ))
                self.service.recover_failed_finish(session, actor_user_id=101)
                self.assertEqual(self.repository.list_instances()[0].lifecycle_status, expected)


if __name__ == "__main__":
    unittest.main()
