"""Dictionary-first delivery and owned, revision-safe local status reads."""

import asyncio
from contextlib import contextmanager
from dataclasses import replace
import threading
import unittest
from tests.helpers.selective_add_views import confirmed_unsplit_view

from anki_builder_app.concurrency.config import LookupWorkConfig
from anki_builder_app.concurrency.lookup import LookupExecutor
from anki_builder_app.deck_content.workflows.selective_add_models import SelectiveCardStatus
from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.deck_content.workflows.selective_card_state import SelectiveCardStateReviewRequiredError
from anki_builder_app.interfaces.discord.workflows.selective_add.preparation import (
    send_selective_add_preparation,
    send_selective_add_preview,
    send_selective_add_previews,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.requests import prepare_selective_add_preview_for_request
from tests.helpers.selective_add_views import buttons_by_label
from tests.helpers.selective_add_views import FakeContainer, WorkflowInteraction as FakeInteraction, _context
from tests.helpers.selective_workflows import FakeAnkiClientFactory, MultiReadingSenseLanguagePack, SelectiveLanguagePack, TERM, _workflow


class Message:
    def __init__(self):
        self.edits = []

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        return self


class Sender:
    def __init__(self):
        self.deliveries = []
        self.first = asyncio.Event()

    async def __call__(self, content, **kwargs):
        message = Message()
        self.deliveries.append((content, kwargs, message))
        self.first.set()
        return message


class LookupContainer(FakeContainer):
    def __init__(self, workflow):
        super().__init__(workflow=workflow)
        self.executor = LookupExecutor(LookupWorkConfig(8, 32, 4))

    def get(self, dependency):
        if dependency is LookupExecutor:
            return self.executor
        return super().get(dependency)


class GatedDictionary(SelectiveLanguagePack):
    def __init__(self):
        self.release = threading.Event()
        self.started = threading.Event()

    def dictionary_lookup(self, term, *, policy):
        if term == "slow":
            self.started.set()
            if not self.release.wait(timeout=3):
                raise TimeoutError("Synthetic dictionary gate was not released")
        if term == "bad":
            raise ConnectionError("Synthetic dictionary outage")
        return super().dictionary_lookup(term, policy=policy)


class CardStatusTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.containers = []

    async def asyncTearDown(self):
        for container in self.containers:
            await container.status_tasks.aclose()
            if isinstance(container, LookupContainer):
                await container.executor.aclose()

    def container(self, workflow, *, real_executor=False):
        result = LookupContainer(workflow) if real_executor else FakeContainer(workflow=workflow)
        self.containers.append(result)
        return result

    async def settle(self, view):
        self.assertIsNotNone(view.card_status.task)
        await asyncio.wait_for(view.card_status.task, timeout=3)

    async def test_dictionary_delivery_precedes_unavailable_anki_and_retry_preserves_draft(self):
        workflow = _workflow()
        container = self.container(workflow)
        sessions = workflow.repository_sessions
        available = False
        original_open = sessions.open

        @contextmanager
        def open_port():
            if not available:
                raise ConnectionError("Synthetic Anki outage")
            with original_open() as repository:
                yield repository

        sessions.open = open_port
        sender = Sender()
        self.assertTrue(await send_selective_add_preview(
            sender, container=container, context=_context(), raw_terms=TERM,
        ))
        content, kwargs, message = sender.deliveries[0]
        initial = kwargs["view"]
        self.assertIn("choose examples before saving", content)
        self.assertIs(initial.presented_preview.card_state_snapshot.status, SelectiveCardStatus.PENDING)
        self.assertTrue(initial.presented_preview.options[0].definition)
        self.assertEqual(sessions.open_count, 0)
        await self.settle(initial)
        unavailable = message.edits[-1]["view"]
        self.assertIs(unavailable.preview.card_state_snapshot.status, SelectiveCardStatus.UNAVAILABLE)
        self.assertTrue(unavailable.preview.options[0].definition)
        self.assertIn("Retry Card Status", buttons_by_label(unavailable))
        self.assertFalse(unavailable.custom_definition.disabled)
        before = unavailable.selection
        available = True
        interaction = FakeInteraction()
        interaction.message = message
        await buttons_by_label(unavailable)["Retry Card Status"].callback(interaction)
        await self.settle(unavailable)
        ready = message.edits[-1]["view"]
        self.assertIs(ready.preview.card_state_snapshot.status, SelectiveCardStatus.READY)
        self.assertEqual(ready.selection.bundle_pronunciations, before.bundle_pronunciations)
        self.assertEqual(ready.selection.definition_overrides, before.definition_overrides)
        self.assertEqual(sessions.open_count, 1)
        self.assertEqual(workflow.repository.client.sync_full_calls, 0)
        self.assertFalse(any(call[0] in {"add_notes", "update_note_fields"} for call in workflow.repository.client.calls))

    async def test_fast_words_publish_before_blocked_sibling_with_one_shared_read(self):
        pack = GatedDictionary()
        self.addCleanup(pack.release.set)
        workflow = _workflow(language_pack=pack)
        container = self.container(workflow, real_executor=True)
        sender = Sender()
        task = asyncio.create_task(send_selective_add_previews(
            sender, container=container, context=_context(), raw_terms="slow\nfast\nbad", max_terms=3,
        ))
        try:
            await asyncio.wait_for(sender.first.wait(), timeout=2)
            self.assertFalse(task.done())
            self.assertFalse(any(kwargs.get("view") and kwargs["view"].preview.term == "slow" for _, kwargs, _ in sender.deliveries))
            self.assertEqual(workflow.repository_sessions.open_count, 0)
        finally:
            pack.release.set()
        self.assertEqual(await asyncio.wait_for(task, timeout=3), 2)
        views = [kwargs["view"] for _, kwargs, _ in sender.deliveries if "view" in kwargs]
        self.assertEqual({view.preview.term for view in views}, {"slow", "fast"})
        self.assertTrue(any(content.startswith("Preview unavailable for bad:") for content, _, _ in sender.deliveries))
        await self.settle(views[0])
        self.assertEqual(workflow.repository_sessions.open_count, 1)
        self.assertEqual(workflow.repository.client.sync_full_calls, 0)

    async def test_invalid_batch_rejected_before_lookup_or_session_creation(self):
        workflow = _workflow()
        container = self.container(workflow, real_executor=True)
        sender = Sender()
        with self.assertRaises(ValueError):
            await send_selective_add_previews(
                sender, container=container, context=_context(), raw_terms="one\ntwo", max_terms=1,
            )
        self.assertEqual(sender.deliveries, [])
        self.assertEqual(len(container.session_store), 0)
        self.assertEqual(workflow.repository_sessions.open_count, 0)

    async def test_failed_word_delivery_does_not_orphan_session_or_block_siblings(self):
        for dictionary_outage in (False, True):
            with self.subTest(dictionary_outage=dictionary_outage):
                workflow = _workflow(language_pack=GatedDictionary() if dictionary_outage else SelectiveLanguagePack())
                container = self.container(workflow, real_executor=True)
                sender = Sender()

                async def send(content, *, sender=sender, **kwargs):
                    if "bad" in content or (kwargs.get("view") and kwargs["view"].preview.term == "bad"):
                        raise ConnectionError("Synthetic Discord delivery failure")
                    return await sender(content, **kwargs)

                count = await send_selective_add_previews(
                    send, container=container, context=_context(), raw_terms="one\nbad\ntwo", max_terms=3,
                )
                self.assertEqual(count, 2)
                self.assertEqual(len(container.session_store), 2)
                self.assertEqual({kwargs["view"].preview.term for _, kwargs, _ in sender.deliveries}, {"one", "two"})
                await self.settle(sender.deliveries[0][1]["view"])
                self.assertEqual(workflow.repository_sessions.open_count, 1)

    async def test_anki_read_does_not_block_dictionary_pool_and_shutdown_settles_it(self):
        workflow = _workflow()
        container = self.container(workflow, real_executor=True)
        entered, release = threading.Event(), threading.Event()
        original_open = workflow.repository_sessions.open

        @contextmanager
        def blocked_read():
            entered.set()
            if not release.wait(timeout=3):
                raise TimeoutError("Synthetic Anki read gate was not released")
            with original_open() as repository:
                yield repository

        workflow.repository_sessions.open = blocked_read
        sender = Sender()
        await send_selective_add_preview(sender, container=container, context=_context(), raw_terms=TERM)
        view = sender.deliveries[0][1]["view"]
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            self.assertTrue(await asyncio.wait_for(view.interaction_check(FakeInteraction()), timeout=1))
            other = await asyncio.wait_for(container.executor.run(
                999, prepare_selective_add_preview_for_request, container, _context(), "other",
            ), timeout=1)
            self.assertEqual(other.term, "other")
            self.assertIs(other.card_state_snapshot.status, SelectiveCardStatus.PENDING)
            closing = asyncio.create_task(container.status_tasks.aclose())
            turn = asyncio.Event()
            asyncio.get_running_loop().call_soon(turn.set)
            await turn.wait()
            self.assertFalse(closing.done())
        finally:
            release.set()
        await asyncio.wait_for(closing, timeout=2)
        self.assertTrue(view.card_status.task.done())
        self.assertFalse(view.sessions.get(view.session_id).card_state_loading)
        self.assertEqual(sender.deliveries[0][2].edits, [])

    async def test_selection_change_drops_late_status_result(self):
        workflow = _workflow()
        container = self.container(workflow)
        preview = prepare_selective_add_preview_for_request(container, _context(), TERM)
        sender = Sender()
        view = await send_selective_add_preparation(
            sender, container=container, context=_context(), preparation=preview, automatic_card_status=False,
        )
        _, revision = view.sessions.begin_card_state_read(view.session_id, expected_selection_revision=0)
        view.sessions.update(view.session_id, lambda selection: replace(selection, page=1))
        ready = workflow.preview.refresh_card_states(preview)
        await view.card_status.publish(ready, revision)
        self.assertEqual(sender.deliveries[0][2].edits, [])
        self.assertEqual(view.selection.page, 1)
        self.assertIs(view.preview.card_state_snapshot.status, SelectiveCardStatus.PENDING)

    async def test_retry_fits_four_reading_rows(self):
        workflow = _workflow(language_pack=MultiReadingSenseLanguagePack())
        container = self.container(workflow)
        preview = prepare_selective_add_preview_for_request(container, _context(), TERM)
        preview = replace(preview, bundles=tuple(preview.bundles[0] for _ in range(4)),
                          card_state_snapshot=replace(preview.card_state_snapshot, status=SelectiveCardStatus.UNAVAILABLE))
        view = await send_selective_add_preparation(
            Sender(), container=container, context=_context(), preparation=preview, automatic_card_status=False,
        )
        self.assertIn("Retry Card Status", buttons_by_label(view))
        self.assertLessEqual(sum(child.width for child in view.children if child.row == 0), 5)
        self.assertEqual(sum(child.width for child in view.children if child.row in {1, 2, 3, 4}), 20)

    async def test_status_update_preserves_current_reading_page(self):
        workflow = _workflow(language_pack=MultiReadingSenseLanguagePack())
        container = self.container(workflow)
        preview = prepare_selective_add_preview_for_request(container, _context(), TERM)
        preview = replace(preview, language_pack_id="chinese", bundles=tuple(preview.bundles[0] for _ in range(8)))
        original = await send_selective_add_preparation(
            Sender(), container=container, context=_context(), preparation=preview, automatic_card_status=False,
        )
        # Model an outstanding old-page read. Navigation must release its claim
        # without waiting for the Anki worker, and the new page must start a read.
        original.sessions.begin_card_state_read(original.session_id, expected_selection_revision=0)
        message = Message()
        interaction = FakeInteraction()
        interaction.response.edit_message = message.edit
        await buttons_by_label(original)["Next readings · 1/3"].callback(interaction)
        view = message.edits[-1]["view"]
        await self.settle(view)
        replacement = message.edits[-1]["view"]
        self.addCleanup(replacement.stop)
        self.assertEqual(replacement.pronunciation_page, 1)
        self.assertFalse(buttons_by_label(replacement)["Previous readings"].disabled)
        self.assertIn("Retry Card Status", buttons_by_label(replacement))

    async def test_pending_save_adds_new_once_but_existing_requires_second_save(self):
        key = _workflow().preview.build_preview(TERM).unsplit_target_identities[0][1]
        for existing in (False, True):
            with self.subTest(existing=existing):
                factory = FakeAnkiClientFactory(existing_note_keys=(key,) if existing else ())
                workflow = _workflow(client_factory=factory)
                container = self.container(workflow)
                preview = prepare_selective_add_preview_for_request(container, _context(), TERM)
                sender = Sender()
                view = await send_selective_add_preparation(
                    sender, container=container, context=_context(), preparation=preview, automatic_card_status=False,
                )
                interaction = FakeInteraction()
                await _confirmed(view).add_unsplit.callback(interaction)
                writes = [call for call in factory.client.calls if call[0] in {"add_notes", "update_note_fields"}]
                if existing:
                    self.assertEqual(writes, [])
                    refreshed = interaction.message.edits[-1]["view"]
                    self.assertIs(refreshed.preview.card_state_snapshot.status, SelectiveCardStatus.READY)
                    await refreshed.add_unsplit.callback(FakeInteraction())
                    writes = [call for call in factory.client.calls if call[0] in {"add_notes", "update_note_fields"}]
                    self.assertEqual([call[0] for call in writes], ["update_note_fields"])
                else:
                    self.assertEqual([call[0] for call in writes], ["add_notes"])

    async def test_failed_status_delivery_does_not_block_sibling_status(self):
        workflow = _workflow()
        container = self.container(workflow)
        sender = Sender()

        async def reject_edit(**kwargs):
            raise ConnectionError("Synthetic Discord edit failure")

        async def send(content, **kwargs):
            message = await sender(content, **kwargs)
            if kwargs["view"].preview.term == "one":
                message.edit = reject_edit
            return message

        self.assertEqual(await send_selective_add_previews(
            send, container=container, context=_context(), raw_terms="one\ntwo", max_terms=2,
        ), 2)
        await self.settle(sender.deliveries[0][1]["view"])
        sibling = next(message for _, kwargs, message in sender.deliveries if kwargs["view"].preview.term == "two")
        self.assertTrue(sibling.edits)
        self.assertIs(sibling.edits[-1]["view"].presented_preview.card_state_snapshot.status, SelectiveCardStatus.READY)
        self.assertEqual(workflow.repository_sessions.open_count, 1)

    async def test_failed_status_delivery_cannot_authorize_unseen_existing_card_update(self):
        key = _workflow().preview.build_preview(TERM).unsplit_target_identities[0][1]
        factory = FakeAnkiClientFactory(existing_note_keys=(key,))
        workflow = _workflow(client_factory=factory)
        container = self.container(workflow)
        sender = Sender()

        async def reject_edit(**kwargs):
            raise ConnectionError("Synthetic Discord edit failure")

        async def send(content, **kwargs):
            message = await sender(content, **kwargs)
            message.edit = reject_edit
            return message

        await send_selective_add_preview(send, container=container, context=_context(), raw_terms=TERM)
        view = sender.deliveries[0][1]["view"]
        await view.card_status.quiesce()
        view = _confirmed(view)
        view.after_delivery(reject_edit, view.current_payload())
        await self.settle(view)
        self.assertIs(view.preview.card_state_snapshot.status, SelectiveCardStatus.READY)
        self.assertIs(view.presented_preview.card_state_snapshot.status, SelectiveCardStatus.PENDING)
        interaction = FakeInteraction()
        await view.add_unsplit.callback(interaction)
        self.assertFalse(any(call[0] in {"add_notes", "update_note_fields"} for call in factory.client.calls))
        reviewed = interaction.message.edits[-1]["view"]
        await reviewed.add_unsplit.callback(FakeInteraction())
        writes = [call[0] for call in factory.client.calls if call[0] in {"add_notes", "update_note_fields"}]
        self.assertEqual(writes, ["update_note_fields"])

    async def test_pending_custom_definition_cannot_rewrite_existing_family_after_review(self):
        key = _workflow().preview.build_preview(TERM).unsplit_target_identities[0][1]
        factory = FakeAnkiClientFactory(existing_note_keys=(key,))
        workflow = _workflow(client_factory=factory)
        custom = workflow.preview.apply_custom_definition(
            workflow.preview.build_preview(TERM), DefinitionOverride("A custom sense"),
            bundle_index=0, bundle_pronunciations={},
        )
        with self.assertRaises(SelectiveCardStateReviewRequiredError):
            workflow.unsplit.upsert_unsplit(custom, bundle_pronunciations={}, user_id=123, guild_id=None)
        ready = workflow.preview.refresh_card_states(custom)
        self.assertTrue(ready.card_state_snapshot.family_conflicts)
        with self.assertRaisesRegex(ValueError, "family"):
            workflow.preview.apply_custom_definition(
                ready, DefinitionOverride("Another custom sense"), bundle_index=0, bundle_pronunciations={},
            )
        self.assertFalse(any(call[0] in {"add_notes", "update_note_fields"} for call in factory.client.calls))


def _confirmed(view):
    return confirmed_unsplit_view(view.session_id, sessions=view.sessions, container=view.container, context=view.context)
