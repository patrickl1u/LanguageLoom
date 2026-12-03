"""Tests for trusted user-sync administration."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from anki_builder_app.administration.actor import AdministrationActor
from anki_builder_app.administration.errors import AdministrationNotFoundError
from anki_builder_app.administration.sync import SyncAdministrationService

ACTOR = AdministrationActor.trusted_web_session("admin-session")


def _service() -> tuple[SyncAdministrationService, MagicMock, MagicMock]:
    factory = MagicMock()
    work = MagicMock()
    factory.open.return_value.__enter__.return_value = work
    worker = MagicMock()
    service = SyncAdministrationService(
        identities=MagicMock(),
        accounts=MagicMock(),
        profiles=MagicMock(),
        unit_of_work=factory,
        worker=worker,
        audit=MagicMock(),
    )
    return service, work, worker


class SyncAdministrationServiceTests(unittest.TestCase):
    def test_enqueue_user_requires_registered_account_and_audits_job(self) -> None:
        service, work, _worker = _service()
        work.identities.user_for_identity.return_value = SimpleNamespace(id=7)
        work.accounts.account_for_user.return_value = SimpleNamespace(
            registration_status="registered"
        )
        service.profiles.profiles_for_app_user.return_value = [
            SimpleNamespace(language_pack_id="japanese"),
            SimpleNamespace(language_pack_id="unsupported"),
        ]
        job = SimpleNamespace(id="job-1", status="queued")
        work.sync_queue.enqueue.return_value = job

        queued = service.enqueue_user(
            actor=ACTOR,
            subject_discord_user_id=22,
        )

        self.assertIs(queued, job)
        work.sync_queue.enqueue.assert_called_once_with(
            app_user_id=7,
            profile_count=1,
        )
        self.assertEqual(
            work.audit.record.call_args.args,
            ("administration.sync.queued",),
        )

        service, work, _worker = _service()
        work.identities.user_for_identity.return_value = None
        with self.assertRaises(AdministrationNotFoundError):
            service.enqueue_user(
                actor=ACTOR,
                subject_discord_user_id=22,
            )
        self.assertEqual(service.audit.record.call_args.kwargs["outcome"], "failed")

    def test_enqueue_all_skips_unowned_accounts_and_missing_identities(self) -> None:
        service, work, _worker = _service()
        work.accounts.list_accounts.return_value = [
            SimpleNamespace(app_user_id=None),
            SimpleNamespace(app_user_id=7),
            SimpleNamespace(app_user_id=8),
        ]
        work.identities.identity_for_user.side_effect = [
            None,
            SimpleNamespace(provider_subject="33"),
        ]
        service.profiles.profiles_for_app_user.return_value = [
            SimpleNamespace(language_pack_id="chinese")
        ]
        job = SimpleNamespace(id="job-1", status="queued")
        work.sync_queue.enqueue.return_value = job

        jobs = service.enqueue_all(actor=ACTOR)

        self.assertEqual(jobs, (job,))
        work.sync_queue.enqueue.assert_called_once_with(
            app_user_id=8,
            profile_count=1,
        )
        event = work.audit.record.call_args
        self.assertEqual(event.args, ("administration.sync.all_queued",))
        self.assertEqual(event.kwargs["details"]["subject_discord_user_ids"], [33])

    def test_run_once_audits_results_and_worker_failures(self) -> None:
        service, _work, worker = _service()
        jobs = (
            SimpleNamespace(id="job-1", status="done"),
            SimpleNamespace(id="job-2", status="failed"),
        )
        worker.run_once.return_value = jobs

        result = service.run_once(actor=ACTOR, max_jobs=5)

        self.assertEqual(result, jobs)
        worker.run_once.assert_called_once_with(max_jobs=5)
        self.assertEqual(
            service.audit.record.call_args.kwargs["details"]["job_statuses"],
            {"job-1": "done", "job-2": "failed"},
        )

        worker.run_once.side_effect = RuntimeError("worker failed")
        with self.assertRaisesRegex(RuntimeError, "worker failed"):
            service.run_once(actor=ACTOR)
        event = service.audit.record.call_args
        self.assertEqual(event.args, ("administration.sync.queue_run_failed",))
        self.assertEqual(event.kwargs["outcome"], "failed")


if __name__ == "__main__":
    unittest.main()
