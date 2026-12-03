"""Tests for SQLite-backed browser registration persistence."""

from __future__ import annotations

from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
import tempfile
import unittest

from anki_builder_app.registration.config import (
    RegistrationConfig,
    RegistrationInstanceConfig,
)
from anki_builder_app.registration.sqlite_repository import (
    SqliteRegistrationRepository,
)
from anki_builder_app.registration.models import RegistrationResetTicket
from anki_builder_app.users.database import RuntimeDatabase
from tests.helpers.canonical_users import canonical_user_adapters


class SqliteRegistrationRepositoryTests(unittest.TestCase):
    """Verify registration persistence uses explicit bootstrap configuration."""

    def test_three_to_two_retires_idle_desktop_across_restart_and_queues_third_user(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = _seeded_repository(users.database)
            instances = tuple(replace(_config().instances[0], id=f"registration-{i}")
                              for i in (1, 2, 3))
            repository.seed_instances(instances)
            _mark_instance_available(users.database)
            repository.seed_instances(instances[:2])
            restarted = SqliteRegistrationRepository(users.database, session_ttl_seconds=900)
            restarted.seed_instances(instances[:2])
            self.assertEqual([item.lifecycle_status for item in restarted.list_instances()],
                             ["available", "available"])
            with users.database.connect() as connection:
                retired = connection.execute(
                    "SELECT lifecycle_status FROM web_registration_instances WHERE id = 'registration-3'",
                ).fetchone()
            self.assertEqual(retired[0], "retired")
            self.assertIsNone(restarted.claim_instance_cleanup("registration-3"))
            owners = [users.identities.create_user(f"Owner {i}") for i in range(3)]
            results = [restarted.request_session(app_user_id=owner.id, web_session_id=str(i))
                       for i, owner in enumerate(owners)]
            self.assertEqual([item.state for item in results],
                             ["turn_ready", "turn_ready", "waiting"])
            active = [restarted.accept_session(app_user_id=owner.id, web_session_id=str(i))
                      for i, owner in enumerate(owners[:2])]
            self.assertTrue(all(item.started for item in active))
            self.assertEqual(len(restarted.active_sessions()), 2)
            self.assertEqual(results[2].position, 1)
            resumed = restarted.request_session(app_user_id=owners[2].id, web_session_id="new")
            self.assertEqual(resumed.request_id, results[2].request_id)
            self.assertEqual(resumed.position, 1)

    def test_failed_retirement_rolls_back_an_earlier_idle_instance(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = _seeded_repository(users.database)
            instances = tuple(replace(_config().instances[0], id=f"registration-{i}")
                              for i in (1, 2))
            repository.seed_instances(instances)
            claim = repository.claim_instance_cleanup("registration-2")
            self.assertIsNotNone(claim)
            before = repository.list_instances()
            with self.assertRaisesRegex(ValueError, "outstanding ownership"):
                repository.seed_instances(())
            self.assertEqual(repository.list_instances(), before)

    def test_retirement_rejects_outstanding_ownership_atomically(self) -> None:
        for phase in ("offer", "active", "finishing", "relay", "reset"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as temp_dir:
                users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
                repository = _seeded_repository(users.database)
                _mark_instance_available(users.database)
                owner = users.identities.create_user("Owner")
                result = repository.request_session(app_user_id=owner.id, web_session_id="browser")
                if phase != "offer":
                    result = repository.accept_session(app_user_id=owner.id, web_session_id="browser")
                if phase == "finishing":
                    repository.begin_finish_session(session_id=result.session.id,
                        app_user_id=owner.id, web_session_id="browser")
                if phase == "relay":
                    repository.claim_vnc_connection(session_id=result.session.id,
                        token=result.token, app_user_id=owner.id, web_session_id="browser")
                if phase in {"relay", "reset"}:
                    repository.require_cleanup(session_id=result.session.id,
                        app_user_id=owner.id, web_session_id="browser", terminal_status="canceled")
                if phase == "reset":
                    claim = repository.claim_instance_cleanup("registration-1")
                    repository.save_reset_ticket(claim,
                        RegistrationResetTicket("registration-1", "deployment", "old-pod", "old-uid"))
                    repository.fail_instance_cleanup(claim, "Waiting for replacement")
                before = repository.list_instances()
                with self.assertRaisesRegex(ValueError, "outstanding ownership"):
                    repository.seed_instances((replace(_config().instances[0], id="replacement"),))
                self.assertEqual(repository.list_instances(), before)

    def test_retired_desktop_reintroduction_requires_replacement_and_preserves_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = _seeded_repository(users.database)
            _mark_instance_available(users.database)
            owner = users.identities.create_user("Owner")
            result = _start_session(repository, app_user_id=owner.id, web_session_id="browser")
            repository.require_cleanup(session_id=result.session.id,
                app_user_id=owner.id, web_session_id="browser", terminal_status="canceled")
            claim = repository.claim_instance_cleanup("registration-1")
            ticket = RegistrationResetTicket("registration-1", "deployment", "old-pod", "old-uid")
            repository.save_reset_ticket(claim, ticket)
            repository.complete_instance_replacement(claim, ticket, "new-uid")
            replacement = replace(_config().instances[0], id="registration-2")
            repository.seed_instances((replacement,))
            repository.seed_instances((_config().instances[0], replacement))
            self.assertEqual(repository.list_instances()[0].lifecycle_status, "cleanup_required")
            self.assertIn("registration-1", repository.cleanup_required_instance_ids())
            with users.database.connect() as connection:
                history = connection.execute("SELECT status FROM web_registration_sessions WHERE id = ?",
                                             (result.session.id,)).fetchone()
            self.assertEqual(history[0], "canceled")

    def test_invalid_inventory_cannot_retire_instances(self) -> None:
        for invalid in ((_config().instances[0],) * 2,
                        (replace(_config().instances[0], id=""),)):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as temp_dir:
                users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
                repository = _seeded_repository(users.database)
                before = repository.list_instances()
                with self.assertRaisesRegex(ValueError, "registration inventory"):
                    repository.seed_instances(invalid)
                self.assertEqual(repository.list_instances(), before)

    def test_empty_configuration_disables_idle_registration_without_deleting_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = _seeded_repository(users.database)
            repository.seed_instances(())
            self.assertEqual(repository.list_instances(), ())
            self.assertEqual(repository.cleanup_required_instance_ids(), ())
            with users.database.connect() as connection:
                self.assertEqual(connection.execute(
                    "SELECT lifecycle_status FROM web_registration_instances",
                ).fetchone()[0], "retired")

    def test_new_browser_resumes_owners_slot_and_revokes_previous_cookie(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = _seeded_repository(users.database)
            repository.seed_instances(tuple(
                replace(_config().instances[0], id=f"registration-{index}")
                for index in range(1, 4)
            ))
            _mark_instance_available(users.database)
            owner = users.identities.create_user("Owner")
            first = _start_session(repository,
                app_user_id=owner.id, web_session_id="first-browser",
            )

            resumed = repository.request_session(
                app_user_id=owner.id, web_session_id="second-browser",
            )

            self.assertTrue(resumed.started)
            self.assertEqual(resumed.session.id, first.session.id)
            self.assertEqual(resumed.session.started_at, first.session.started_at)
            self.assertEqual(resumed.session.web_session_id, "second-browser")
            self.assertEqual(resumed.instance.id, first.instance.id)
            self.assertEqual(len(repository.active_sessions()), 1)
            self.assertIsNone(repository.validate_session_token(
                session_id=first.session.id, token=first.token,
                web_session_id="first-browser", app_user_id=owner.id,
            ))
            self.assertIsNotNone(repository.validate_session_token(
                session_id=resumed.session.id, token=resumed.token,
                web_session_id="second-browser", app_user_id=owner.id,
            ))
            self.assertEqual(sum(
                item.lifecycle_status == "available"
                for item in repository.list_instances()
            ), 2)

    def test_new_browser_cannot_start_another_session_during_finish(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = _seeded_repository(users.database)
            repository.seed_instances((
                _config().instances[0],
                replace(_config().instances[0], id="registration-2"),
            ))
            _mark_instance_available(users.database)
            owner = users.identities.create_user("Owner")
            first = _start_session(repository,
                app_user_id=owner.id, web_session_id="first-browser",
            )
            self.assertTrue(repository.begin_finish_session(
                session_id=first.session.id, web_session_id="first-browser",
                app_user_id=owner.id,
            ))

            repeated = repository.request_session(
                app_user_id=owner.id, web_session_id="second-browser",
            )

            self.assertFalse(repeated.started)
            self.assertIn("being saved", repeated.unavailable_reason)
            self.assertEqual(sum(
                item.lifecycle_status == "available"
                for item in repository.list_instances()
            ), 1)

    def test_constructor_does_not_seed_configured_instances(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")

            repository = SqliteRegistrationRepository(
                users.database,
                session_ttl_seconds=_config().session_ttl_seconds,
            )

            with users.database.connect() as connection:
                instance_count = connection.execute(
                    "SELECT COUNT(*) FROM web_registration_instances"
                ).fetchone()[0]
            instances = repository.list_instances()

        self.assertEqual(instance_count, 0)
        self.assertEqual(instances, ())

    def test_repository_seeds_instances_at_explicit_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = canonical_user_adapters(path)
            repository = _seeded_repository(users.database)

            instances = repository.list_instances()

        self.assertEqual(users.database.path, path)
        self.assertEqual(len(instances), 1)
        self.assertEqual(instances[0].id, "registration-1")
        self.assertEqual(instances[0].anki_connect_url, "http://anki:8765")
        self.assertEqual(instances[0].lifecycle_status, "cleanup_required")

    def test_repeat_seeding_preserves_reservation_and_cleanup_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = _seeded_repository(users.database)
            _mark_instance_available(users.database)
            owner = users.identities.create_user("Owner")
            started = _start_session(repository,
                app_user_id=owner.id,
                web_session_id="owner-browser",
            )
            reserved_config = replace(
                _config().instances[0],
                anki_connect_url="http://replacement:8765",
                vnc_host="replacement-vnc",
            )

            repository.seed_instances((reserved_config,))

            reserved = repository.list_instances()[0]
            repository.require_cleanup(
                session_id=started.session.id,
                web_session_id="owner-browser",
                app_user_id=owner.id,
                terminal_status="canceled",
            )
            with users.database.connect() as connection:
                connection.execute(
                    """
                    UPDATE web_registration_instances
                    SET cleanup_error = 'reset failed'
                    WHERE id = 'registration-1'
                    """
                )
            cleanup_config = replace(
                reserved_config,
                anki_connect_url="http://final:8765",
                vnc_host="final-vnc",
            )

            repository.seed_instances((cleanup_config,))

            cleanup_required = repository.list_instances()[0]

        self.assertEqual(reserved.lifecycle_status, "reserved")
        self.assertEqual(reserved.reserved_session_id, started.session.id)
        self.assertEqual(reserved.anki_connect_url, "http://replacement:8765")
        self.assertEqual(cleanup_required.lifecycle_status, "cleanup_required")
        self.assertEqual(cleanup_required.reserved_session_id, started.session.id)
        self.assertEqual(cleanup_required.cleanup_error, "reset failed")
        self.assertEqual(cleanup_required.anki_connect_url, "http://final:8765")

    def test_session_operations_require_canonical_owner(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            owner = users.identities.create_user("Owner")
            other = users.identities.create_user("Other")
            repository = _seeded_repository(users.database)
            _mark_instance_available(users.database)

            started = _start_session(repository,
                app_user_id=owner.id,
                web_session_id="browser-session",
            )
            wrong_owner = repository.validate_session_token(
                session_id=started.session.id,
                token=started.token,
                web_session_id="browser-session",
                app_user_id=other.id,
            )
            validated = repository.validate_session_token(
                session_id=started.session.id,
                token=started.token,
                web_session_id="browser-session",
                app_user_id=owner.id,
            )
            wrong_cancel = repository.require_cleanup(
                session_id=started.session.id,
                web_session_id="browser-session",
                app_user_id=other.id,
                terminal_status="canceled",
            )
            canceled = repository.require_cleanup(
                session_id=started.session.id,
                web_session_id="browser-session",
                app_user_id=owner.id,
                terminal_status="canceled",
            )
            cleanup = repository.claim_instance_cleanup("registration-1")
            self.assertIsNotNone(cleanup)
            ticket = RegistrationResetTicket("registration-1", "deployment", "old-pod", "old-uid")
            repository.save_reset_ticket(cleanup, ticket)
            repository.complete_instance_replacement(cleanup, ticket, "new-uid")

            restarted = _start_session(repository,
                app_user_id=owner.id,
                web_session_id="browser-session",
            )
            with self.assertRaisesRegex(ValueError, "not being finished"):
                repository.finish_session(restarted.session.id, other.id)
            self.assertTrue(
                repository.begin_finish_session(
                    session_id=restarted.session.id,
                    web_session_id="browser-session",
                    app_user_id=owner.id,
                )
            )
            repository.finish_session(restarted.session.id, owner.id)
            active_sessions = repository.active_sessions()

        self.assertIsNone(wrong_owner)
        self.assertIsNotNone(validated)
        self.assertEqual(validated[0].app_user_id, owner.id)
        self.assertFalse(wrong_cancel)
        self.assertTrue(canceled)
        self.assertEqual(active_sessions, ())

    def test_deleting_canonical_user_quarantines_registration_instance(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            owner = users.identities.create_user("Deleted Owner")
            replacement = users.identities.create_user("Replacement")
            repository = _seeded_repository(users.database)
            _mark_instance_available(users.database)
            started = _start_session(repository,
                app_user_id=owner.id,
                web_session_id="deleted-browser",
            )

            users.identities.delete_user(owner.id)
            replacement_start = repository.request_session(
                app_user_id=replacement.id,
                web_session_id="replacement-browser",
            )
            cleanup = repository.claim_instance_cleanup("registration-1")

        self.assertTrue(started.started)
        self.assertFalse(replacement_start.started)
        self.assertEqual(replacement_start.state, "waiting")
        self.assertEqual(replacement_start.position, 1)
        self.assertIsNotNone(cleanup)
        self.assertIsNone(cleanup.app_user_id)

    def test_active_lookup_and_reacquire_are_scoped_to_canonical_owner(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            owner = users.identities.create_user("Owner")
            other = users.identities.create_user("Other")
            repository = _seeded_repository(users.database)
            _mark_instance_available(users.database)
            first = _start_session(repository,
                app_user_id=owner.id,
                web_session_id="owner-browser",
            )

            active = repository.active_session_for_web_session(
                web_session_id="owner-browser",
                app_user_id=owner.id,
            )
            wrong_owner = repository.active_session_for_web_session(
                web_session_id="owner-browser",
                app_user_id=other.id,
            )
            unavailable = repository.request_session(
                app_user_id=other.id,
                web_session_id="other-browser",
            )
            reacquired = repository.request_session(
                app_user_id=owner.id,
                web_session_id="owner-browser",
            )
            old_token = repository.validate_session_token(
                session_id=first.session.id,
                token=first.token,
                web_session_id="owner-browser",
                app_user_id=owner.id,
            )
            new_token = repository.validate_session_token(
                session_id=reacquired.session.id,
                token=reacquired.token,
                web_session_id="owner-browser",
                app_user_id=owner.id,
            )

        self.assertEqual(active[0].app_user_id, owner.id)
        self.assertIsNone(wrong_owner)
        self.assertFalse(unavailable.started)
        self.assertEqual(unavailable.state, "waiting")
        self.assertEqual(unavailable.position, 1)
        self.assertEqual(reacquired.session.id, first.session.id)
        self.assertIsNone(old_token)
        self.assertIsNotNone(new_token)

    def test_session_deadline_and_expiration_are_owner_scoped(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            owner = users.identities.create_user("Owner")
            other = users.identities.create_user("Other")
            repository = _seeded_repository(users.database)
            _mark_instance_available(users.database)
            started = _start_session(repository,
                app_user_id=owner.id,
                web_session_id="owner-browser",
            )
            started_at = datetime.fromisoformat(started.session.started_at)

            almost_expired = repository.session_seconds_remaining(
                started.session,
                now=started_at + timedelta(seconds=899),
            )
            expired = repository.session_seconds_remaining(
                started.session,
                now=started_at + timedelta(seconds=900),
            )
            naive_session = replace(
                started.session,
                started_at=started_at.replace(tzinfo=None).isoformat(),
            )
            naive_remaining = repository.session_seconds_remaining(
                naive_session,
                now=(started_at + timedelta(seconds=899)).replace(tzinfo=None),
            )
            wrong_owner = repository.require_cleanup(
                session_id=started.session.id,
                web_session_id="owner-browser",
                app_user_id=other.id,
                terminal_status="expired",
            )
            quarantined = repository.require_cleanup(
                session_id=started.session.id,
                web_session_id="owner-browser",
                app_user_id=owner.id,
                terminal_status="expired",
            )
            replacement = repository.request_session(
                app_user_id=other.id,
                web_session_id="other-browser",
            )
            instance_status = repository.list_instances()[0].lifecycle_status

        self.assertEqual(almost_expired, 1.0)
        self.assertEqual(expired, 0.0)
        self.assertEqual(naive_remaining, 1.0)
        self.assertFalse(wrong_owner)
        self.assertTrue(quarantined)
        self.assertFalse(replacement.started)
        self.assertEqual(instance_status, "cleanup_required")

    def test_fifo_offers_three_desktops_and_preserves_position_across_browsers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = _seeded_repository(users.database)
            repository.seed_instances(tuple(
                replace(_config().instances[0], id=f"registration-{index}")
                for index in range(1, 4)
            ))
            _mark_instance_available(users.database)
            owners = [users.identities.create_user(f"Owner {index}") for index in range(5)]

            admissions = [repository.request_session(
                app_user_id=owner.id, web_session_id=f"browser-{index}",
            ) for index, owner in enumerate(owners)]
            resumed = repository.request_session(
                app_user_id=owners[3].id, web_session_id="replacement-browser",
            )

        self.assertEqual([item.state for item in admissions], [
            "turn_ready", "turn_ready", "turn_ready", "waiting", "waiting",
        ])
        self.assertEqual([item.position for item in admissions[3:]], [1, 2])
        self.assertEqual(resumed.request_id, admissions[3].request_id)
        self.assertEqual(resumed.position, 1)

    def test_declined_or_expired_offer_advances_exact_fifo_head(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = _seeded_repository(users.database)
            _mark_instance_available(users.database)
            owners = [users.identities.create_user(f"Owner {index}") for index in range(3)]
            first = repository.request_session(app_user_id=owners[0].id, web_session_id="first")
            second = repository.request_session(app_user_id=owners[1].id, web_session_id="second")
            third = repository.request_session(app_user_id=owners[2].id, web_session_id="third")

            self.assertTrue(repository.cancel_waiting_request(
                app_user_id=owners[0].id, web_session_id="first",
            ))
            second_ready = repository.registration_status(
                app_user_id=owners[1].id, web_session_id="second",
            )
            with users.database.connect() as connection:
                connection.execute(
                    "UPDATE web_registration_admissions SET offered_at = ? WHERE id = ?",
                    ((datetime.now(UTC) - timedelta(minutes=2)).isoformat(timespec="seconds"),
                     second.request_id),
                )
            third_ready = repository.registration_status(
                app_user_id=owners[2].id, web_session_id="third",
            )

        self.assertEqual(first.state, "turn_ready")
        self.assertEqual(second.state, "waiting")
        self.assertEqual(third.state, "waiting")
        self.assertEqual(second_ready.state, "turn_ready")
        self.assertEqual(third_ready.state, "turn_ready")

    def test_waiting_presence_expiry_and_acceptance_timer_are_separate(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = _seeded_repository(users.database)
            _mark_instance_available(users.database)
            active_owner = users.identities.create_user("Active")
            waiting_owner = users.identities.create_user("Waiting")
            next_owner = users.identities.create_user("Next")
            offer = repository.request_session(
                app_user_id=active_owner.id, web_session_id="active-browser",
            )
            with users.database.connect() as connection:
                connection.execute(
                    "UPDATE web_registration_admissions SET created_at = ? WHERE id = ?",
                    ((datetime.now(UTC) - timedelta(hours=1)).isoformat(timespec="seconds"),
                     offer.request_id),
                )
            active = repository.accept_session(
                app_user_id=active_owner.id, web_session_id="active-browser",
            )
            waiting = repository.request_session(
                app_user_id=waiting_owner.id, web_session_id="waiting-browser",
            )
            next_waiting = repository.request_session(
                app_user_id=next_owner.id, web_session_id="next-browser",
            )
            with users.database.connect() as connection:
                connection.execute(
                    "UPDATE web_registration_admissions SET last_seen_at = ? WHERE id = ?",
                    ((datetime.now(UTC) - timedelta(minutes=3)).isoformat(timespec="seconds"),
                     waiting.request_id),
                )
            next_status = repository.registration_status(
                app_user_id=next_owner.id, web_session_id="next-browser",
            )

        self.assertTrue(active.started)
        self.assertGreater(repository.session_seconds_remaining(active.session), 295)
        self.assertEqual(waiting.state, "waiting")
        self.assertEqual(next_waiting.position, 2)
        self.assertEqual(next_status.position, 1)

    def test_capacity_rate_limit_and_concurrent_reconnects_are_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = SqliteRegistrationRepository(
                users.database, session_ttl_seconds=300, waiting_capacity=2,
                max_new_entries_per_hour=2,
            )
            repository.seed_instances((_config().instances[0],))
            owners = [users.identities.create_user(f"Owner {index}") for index in range(4)]
            first = repository.request_session(app_user_id=owners[0].id, web_session_id="first")
            with ThreadPoolExecutor(max_workers=2) as workers:
                reconnects = [workers.submit(
                    repository.request_session,
                    app_user_id=owners[0].id, web_session_id=f"again-{index}",
                ) for index in range(2)]
                repeated = [future.result(timeout=5) for future in reconnects]
            second = repository.request_session(app_user_id=owners[1].id, web_session_id="second")
            full = repository.request_session(app_user_id=owners[2].id, web_session_id="third")
            repository.registration_status(
                app_user_id=owners[0].id, web_session_id="stable-browser",
            )
            repository.cancel_waiting_request(
                app_user_id=owners[0].id, web_session_id="stable-browser",
            )
            retry = repository.request_session(app_user_id=owners[0].id, web_session_id="retry")
            repository.cancel_waiting_request(app_user_id=owners[0].id, web_session_id="retry")
            limited = repository.request_session(app_user_id=owners[0].id, web_session_id="limited")

        self.assertTrue(all(item.request_id == first.request_id for item in repeated))
        self.assertEqual(second.position, 2)
        self.assertEqual(full.state, "failed")
        self.assertIn("full", full.unavailable_reason)
        self.assertEqual(retry.state, "waiting")
        self.assertEqual(limited.state, "failed")
        self.assertIn("this hour", limited.unavailable_reason)

    def test_stale_session_is_expired_and_quarantined_for_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            owner = users.identities.create_user("Owner")
            repository = _seeded_repository(users.database)
            _mark_instance_available(users.database)
            started = _start_session(repository,
                app_user_id=owner.id,
                web_session_id="owner-browser",
            )
            with users.database.connect() as connection:
                connection.execute(
                    "UPDATE web_registration_sessions SET started_at = ? WHERE id = ?",
                    (
                        (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
                        started.session.id,
                    ),
                )

            repository.mark_expired_sessions_for_cleanup()

            with users.database.connect() as connection:
                status = connection.execute(
                    "SELECT status FROM web_registration_sessions WHERE id = ?",
                    (started.session.id,),
                ).fetchone()["status"]
            instance = repository.list_instances()[0]

        self.assertEqual(status, "expired")
        self.assertEqual(instance.lifecycle_status, "cleanup_required")

    def test_abandoned_finish_claim_is_expired_and_quarantined(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            owner = users.identities.create_user("Owner")
            repository = _seeded_repository(users.database)
            _mark_instance_available(users.database)
            started = _start_session(repository,
                app_user_id=owner.id,
                web_session_id="owner-browser",
            )
            self.assertTrue(
                repository.begin_finish_session(
                    session_id=started.session.id,
                    web_session_id="owner-browser",
                    app_user_id=owner.id,
                )
            )
            with users.database.connect() as connection:
                connection.execute(
                    "UPDATE web_registration_sessions SET last_seen_at = ? WHERE id = ?",
                    (
                        (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
                        started.session.id,
                    ),
                )

            repository.mark_expired_sessions_for_cleanup()

            with users.database.connect() as connection:
                status = connection.execute(
                    "SELECT status FROM web_registration_sessions WHERE id = ?",
                    (started.session.id,),
                ).fetchone()["status"]
            instance = repository.list_instances()[0]

        self.assertEqual(status, "expired")
        self.assertEqual(instance.lifecycle_status, "cleanup_required")

    def test_cleanup_rejects_non_terminal_status(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            owner = users.identities.create_user("Owner")
            repository = _seeded_repository(users.database)
            _mark_instance_available(users.database)
            started = _start_session(repository,
                app_user_id=owner.id,
                web_session_id="owner-browser",
            )

            with self.assertRaisesRegex(ValueError, "canceled or expired"):
                repository.require_cleanup(
                    session_id=started.session.id,
                    web_session_id="owner-browser",
                    app_user_id=owner.id,
                    terminal_status="finished",
                )

    def test_cleanup_lease_excludes_concurrent_worker_and_expiry_fences_old_worker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            users = canonical_user_adapters(Path(directory) / "profiles.sqlite3")
            repository = _seeded_repository(users.database)
            first = repository.claim_instance_cleanup("registration-1")
            self.assertIsNotNone(first)
            self.assertIsNone(repository.claim_instance_cleanup("registration-1"))
            with users.database.connect() as connection:
                connection.execute(
                    "UPDATE web_registration_instances SET cleanup_claimed_at = ? WHERE id = ?",
                    ((datetime.now(UTC) - timedelta(minutes=20)).isoformat(), "registration-1"),
                )
            reclaimed = repository.claim_instance_cleanup("registration-1", lease_seconds=60)
            self.assertIsNotNone(reclaimed)
            self.assertNotEqual(first.claim_token, reclaimed.claim_token)
            with self.assertRaisesRegex(ValueError, "lease was lost"):
                repository.reset_ticket(first)
            self.assertFalse(repository.fail_instance_cleanup(first, "stale worker"))
            self.assertIsNone(repository.reset_ticket(reclaimed))


def _config() -> RegistrationConfig:
    return RegistrationConfig(
        instances=(
            RegistrationInstanceConfig(
                id="registration-1",
                anki_connect_url="http://anki:8765",
                vnc_host="anki-vnc",
                vnc_port=5900,
            ),
        ),
        session_ttl_seconds=900,
        vnc_connect_timeout_seconds=10.0,
    )


def _seeded_repository(
    database: RuntimeDatabase,
) -> SqliteRegistrationRepository:
    config = _config()
    repository = SqliteRegistrationRepository(
        database,
        session_ttl_seconds=config.session_ttl_seconds,
    )
    repository.seed_instances(config.instances)
    return repository


def _mark_instance_available(database: RuntimeDatabase) -> None:
    with database.connect() as connection:
        connection.execute(
            """
            UPDATE web_registration_instances
            SET lifecycle_status = 'available', cleanup_error = ''
            """
        )


class VncConnectionOwnershipTests(unittest.TestCase):
    def test_vnc_connection_is_exclusive_across_repository_instances(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = _seeded_repository(users.database)
            second_repository = SqliteRegistrationRepository(
                users.database, session_ttl_seconds=900,
            )
            _mark_instance_available(users.database)
            owner = users.identities.create_user("Owner")
            started = _start_session(repository,
                app_user_id=owner.id, web_session_id="browser",
            )
            credentials = dict(
                session_id=started.session.id, token=started.token,
                web_session_id="browser", app_user_id=owner.id,
            )
            self.assertIsNone(repository.claim_vnc_connection(
                **dict(credentials, token="wrong-token"),
            ))
            with ThreadPoolExecutor(max_workers=2) as workers:
                claims = [workers.submit(store.claim_vnc_connection, **credentials)
                          for store in (repository, second_repository)]
                connections = [claim.result(timeout=5) for claim in claims]
            connected = [value for value in connections if value is not None]
            self.assertEqual(len(connected), 1)
            self.assertTrue(repository.vnc_connection_is_active(connected[0]))
            second_repository.release_vnc_connection("unrelated-connection")
            self.assertTrue(repository.vnc_connection_is_active(connected[0]))
            second_repository.release_vnc_connection(connected[0])
            self.assertIsNotNone(repository.claim_vnc_connection(**credentials))

    def test_finishing_cannot_release_a_desktop_with_an_open_vnc_connection(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = _seeded_repository(users.database)
            _mark_instance_available(users.database)
            owner = users.identities.create_user("Owner")
            started = _start_session(repository,
                app_user_id=owner.id, web_session_id="browser",
            )
            connection_id = repository.claim_vnc_connection(
                session_id=started.session.id, token=started.token,
                web_session_id="browser", app_user_id=owner.id,
            )
            self.assertIsNotNone(connection_id)
            repository.begin_finish_session(
                session_id=started.session.id, web_session_id="browser",
                app_user_id=owner.id,
            )
            self.assertFalse(repository.vnc_connection_is_active(connection_id))
            repository.finish_session(started.session.id, owner.id)
            self.assertEqual(repository.list_instances()[0].lifecycle_status,
                             "cleanup_required")
            cleanup = repository.claim_instance_cleanup(started.instance.id)
            self.assertIsNotNone(cleanup)
            ticket = RegistrationResetTicket("registration-1", "deployment", "old-pod", "old-uid")
            repository.save_reset_ticket(cleanup, ticket)
            self.assertTrue(repository.complete_instance_replacement(cleanup, ticket, "new-uid"))
            self.assertEqual(repository.list_instances()[0].lifecycle_status, "available")
            next_session = _start_session(repository, app_user_id=owner.id, web_session_id="next-browser")
            next_connection = repository.claim_vnc_connection(
                session_id=next_session.session.id, token=next_session.token,
                web_session_id="next-browser", app_user_id=owner.id,
            )
            self.assertIsNotNone(next_connection)
            # An old relay finally closing must not remove the next relay's fence.
            repository.release_vnc_connection(connection_id)
            self.assertTrue(repository.vnc_connection_is_active(next_connection))


def _start_session(
    repository: SqliteRegistrationRepository,
    *,
    app_user_id: int,
    web_session_id: str,
):
    offered = repository.request_session(
        app_user_id=app_user_id, web_session_id=web_session_id,
    )
    if offered.state != "turn_ready":
        return offered
    return repository.accept_session(
        app_user_id=app_user_id, web_session_id=web_session_id,
    )


if __name__ == "__main__":
    unittest.main()
