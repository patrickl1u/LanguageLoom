"""Dictionary-only drafts and real authorization/admission/durable Save fences."""

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.anki_runtime.admission import AnkiAdmissionWaitBudget
from anki_builder_app.anki_runtime.client import AnkiGatewayClientFactory
from anki_builder_app.anki_runtime.errors import AnkiAdmissionTimeoutError
from anki_builder_app.anki_runtime.repository_session import GatewayAnkiNoteRepositorySessionFactory
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity, PreWriteSyncBlockedError, armed_mutation,
)
from anki_builder_app.external.http import ExternalHttpResponse
from anki_builder_app.interfaces.discord.permissions import AnkiAccessPolicy
from anki_builder_app.interfaces.discord.workflows.selective_add.requests import (
    prepare_selective_add_preview_for_request, upsert_unsplit_for_request,
)
from anki_builder_app.deck_content.workflows.selective_add_models import SelectiveCardStatus
from tests.helpers.canonical_users import canonical_user_adapters
from tests.helpers.anki_runtime_client import _failure
from tests.helpers.selective_add_views import FakeContainer, FakeRequestContainer, _context
from tests.helpers.selective_workflows import TERM, _workflow
from tests.helpers.post_write_sync import _Repository, _account, _coordinator, _operation


class AddContentionTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.users = canonical_user_adapters(Path(directory.name) / "profiles.sqlite3")
        self.user = self.users.identities.ensure_user_for_identity("discord", "123", "Owner")
        self.users.accounts.upsert_account(_account(self.user.id))
        fixture = _workflow(owner_user_id=123)
        profiles = self.users.profile_repository()
        profiles.upsert_profile(fixture.profile)
        self.profile = profiles.profile_by_id(fixture.profile.profile_id)
        self.first_repository = _Repository(app_user_id=self.user.id)
        self.first = _coordinator(self.users, self.user.id)
        receipt = self.first.preflight(self.first_repository)
        self.intent = self.first.arm(
            self.first_repository,
            armed_mutation(MutationIdentity("first-add"), pre_sync=receipt),
        )
        self.assertEqual(self.users.accounts.account_for_user(self.user.id).sync_status, "blocked")
        self.clock = _Clock()
        self.http = _GatewayHttp(self.clock, self.profile)
        self.progress = []
        self.budget = AnkiAdmissionWaitBudget(
            clock=self.clock, sleep=self.clock.sleep, progress=self.progress.append,
        )
        sessions = GatewayAnkiNoteRepositorySessionFactory(
            profile=self.profile, card_template=fixture.preview.card_template,
            gateway=AnkiGatewayClientFactory(
                gateway_url="http://synthetic-gateway", http_client=self.http,
                timeout_seconds=10, queue_timeout_seconds=30, dry_run=False,
            ),
            operation=replace(
                _operation(self.user.id), operation_id="second-preview", actor_user_id=123,
                profile_id=self.profile.profile_id,
            ),
            audit_logger=fixture.repository.audit_logger,
            audit_context=fixture.repository.audit_context,
            sync_after_write=True, admission=self.budget,
        )
        fixture = replace(
            fixture, profile=self.profile, repository_sessions=sessions,
            preview=replace(fixture.preview, repository_sessions=sessions),
            sync_coordinator=_coordinator(self.users, self.user.id),
            unsplit=replace(fixture.unsplit, profile=self.profile, repository_sessions=sessions,
                            sync_coordinator=_coordinator(self.users, self.user.id)),
        )
        self.container = _AuthorizedContainer(fixture, self.users)
        self.context = replace(_context(), request_id="second-preview", admission_wait_enabled=True)

    def preview(self):
        return prepare_selective_add_preview_for_request(
            self.container, self.context, TERM,
        )

    def save(self):
        return upsert_unsplit_for_request(self.container, self.context, self.preview(), {})

    def finish_first(self):
        self.first.complete(self.first_repository, self.intent)
        self.http.busy = False

    def test_preview_neither_waits_nor_syncs_while_another_mutation_is_armed(self):
        preview = self.preview()
        self.assertEqual(preview.profile_id, self.profile.profile_id)
        self.assertIs(preview.card_state_snapshot.status, SelectiveCardStatus.PENDING)
        self.assertTrue(preview.options[0].definition)
        self.assertEqual(self.progress, [])
        self.assertEqual(self.budget.remaining_seconds, 300)
        self.assertEqual(self.http.sync_calls, 0)
        self.assertEqual(self.http.actions, [])
        self.assertEqual(self.users.accounts.account_for_user(self.user.id).sync_status, "blocked")

    def test_pending_save_waits_then_syncs_before_write_validation(self):
        self.clock.after_wait = self.finish_first
        with self.assertRaises(_ValidationReached):
            self.save()

        self.assertTrue(any(p.state == "waiting" and p.waited_seconds >= 30 for p in self.progress))
        self.assertEqual(self.budget.remaining_seconds, 269)
        self.assertEqual(self.http.sync_calls, 1)
        self.assertEqual(self.http.sessions, 0)
        self.assertEqual(self.first_repository.sync_calls, 2)
        self.assertEqual(self.users.accounts.account_for_user(self.user.id).sync_status, "media_pending")
        # The external validation gate prevents a card write, after proving
        # the live Save path owns admission and a fresh collection sync.
        self.assertEqual(self.http.actions, ["version"])

    def test_abandoned_intent_blocks_after_admission_without_sync_or_preview_reads(self):
        self.clock.after_wait = lambda: setattr(self.http, "busy", False)
        with self.assertRaises(PreWriteSyncBlockedError) as raised:
            self.save()
        self.assertEqual(raised.exception.outcome.error_code, "mutation_recovery_required")
        self.assertEqual(self.http.sync_calls, 0)
        self.assertEqual(self.http.actions, [])
        self.assertEqual(self.http.sessions, 0)
        self.assertEqual(self.users.accounts.account_for_user(self.user.id).sync_status, "blocked")

    def test_changed_target_while_waiting_cannot_use_the_old_preview_binding(self):
        def finish_and_change_target():
            self.finish_first()
            target = self.users.targets.target_by_id(self.profile.profile_id)
            self.users.targets.upsert_target(replace(target, deck_name="Different deck"))
        self.clock.after_wait = finish_and_change_target
        with self.assertRaises(PreWriteSyncBlockedError) as raised:
            self.save()
        self.assertEqual(raised.exception.outcome.error_code, "account_binding_changed")
        self.assertEqual(self.http.sync_calls, 0)
        self.assertEqual(self.http.actions, [])
        self.assertEqual(self.http.sessions, 0)

    def test_timeout_does_not_start_a_second_mutation_or_clear_the_first(self):
        with self.assertRaises(AnkiAdmissionTimeoutError):
            self.save()
        self.assertEqual(self.budget.remaining_seconds, 0)
        self.assertEqual(self.http.sessions, 0)
        self.assertEqual(self.http.sync_calls, 0)
        self.assertEqual(self.http.actions, [])
        self.assertEqual(self.users.accounts.account_for_user(self.user.id).sync_status, "blocked")


class _AuthorizedContainer(FakeContainer):
    def __init__(self, workflow, users):
        super().__init__(workflow=workflow)
        self.policy = AnkiAccessPolicy(users.identities, users.accounts)

    def __call__(self, values):
        return _AuthorizedScope(self, values)


class _AuthorizedScope(FakeRequestContainer):
    def get(self, dependency):
        if dependency is AnkiAccessPolicy:
            return self.parent.policy
        if dependency is DiscordRequestContext:
            return self.values[dependency]
        return super().get(dependency)


class _Clock:
    def __init__(self):
        self.now = 0.0
        self.after_wait = lambda: None

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.after_wait()


class _ValidationReached(RuntimeError):
    """External Anki validation gate: this fixture never permits card writes."""


class _GatewayHttp:
    """External peer with one held lane; never accepts a card mutation."""

    def __init__(self, clock, profile):
        self.clock = clock
        self.profile = profile
        self.busy = True
        self.sessions = 0
        self.sync_calls = 0
        self.actions = []

    def execute(self, request):
        if request.operation == "open_session":
            if self.busy:
                self.clock.now += request.json_body["queue_timeout_seconds"]
                raise _failure(429)
            self.sessions += 1
            payload = {"session_id": "synthetic-session"}
        elif request.operation == "close_session":
            self.sessions -= 1
            payload = None
        elif request.operation == "sync":
            self.sync_calls += 1
            payload = {"job_id": "synthetic-sync", "mode": "collection", "result": {}, "error": None}
        else:
            action = request.json_body["action"]
            self.actions.append(action)
            if action == "version":
                raise _ValidationReached("Synthetic Anki validation gate reached")
            elif action == "deckNames":
                result = [self.profile.deck_name]
            elif action == "modelNames":
                result = [self.profile.model_name]
            elif action == "findNotes":
                result = []
            else:
                raise AssertionError("unexpected preview action: " + action)
            payload = {"result": result, "error": None}
        return ExternalHttpResponse(
            status_code=200, body=json.dumps(payload).encode(), encoding="utf-8", headers=(),
        )
