"""Private audio controls preserve captured ownership and persisted job progress."""

import asyncio
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from anki_builder_app.audio_refresh.models import AudioRefreshCounts, StaleAudioRefreshRequestError
from anki_builder_app.audio_refresh.service import AudioRefreshService
from anki_builder_app.audio_refresh.repository import SqliteAudioRefreshRepository
from anki_builder_app.audio.previews import VoicePreviews
from anki_builder_app.interfaces.discord.commands.audio_refresh import (
    AudioRefreshConfirmationPanel, AudioRefreshProgressPanel,
)
from anki_builder_app.study_profiles.models import StudyProfileContext
from anki_builder_app.study_profiles.settings import ProfileSettings
from anki_builder_app.persistence.unit_of_work import SqliteCanonicalUnitOfWorkFactory, SqliteProfileSettingsReader
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.interfaces.discord.commands.profile_settings import ProfileSettingsPanel
from tests.helpers.audio_refresh import audio_job, refresh_fixture


class AudioRefreshPanelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.job = audio_job()
        self.context = StudyProfileContext(user_id=123, profile_id="one")
        self.service = Mock(spec=AudioRefreshService)
        self.service.start.return_value = self.job
        self.service.status_for_owner.return_value = self.job
        self.service.cancel_for_owner.return_value = replace(self.job, state="cancel_requested", cancel_requested=True)
        self.service.retry_failed_for_owner.return_value = self.job

    def confirmation(self):
        panel = AudioRefreshConfirmationPanel(
            owner_id=123, context=self.context, profile_name="Chinese",
            saved=ProfileSettings("one", self.job.snapshot.voice_id, "advanced", "both", 0),
            snapshot=self.job.snapshot, service=self.service,
        )
        self.addCleanup(panel.stop)
        return panel

    def progress(self, job=None):
        panel = AudioRefreshProgressPanel(
            owner_id=123, context=self.context, profile_name="Chinese",
            job=job or self.job, service=self.service,
        )
        self.addCleanup(panel.stop)
        return panel

    async def test_confirmation_admits_once_and_attaches_returned_existing_job(self):
        panel = self.confirmation()
        entered = threading.Event()
        finish = threading.Event()
        self.addCleanup(finish.set)
        def start(*args, **kwargs):
            entered.set()
            self.assertTrue(finish.wait(2))
            return self.job
        self.service.start.side_effect = start
        interaction = _interaction()
        first = asyncio.create_task(panel.confirm.callback(interaction))
        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
        self.assertIn("Starting audio update", interaction.response.edit_message.call_args.kwargs["content"])
        duplicate = _interaction()
        await panel.confirm.callback(duplicate)
        self.assertTrue(duplicate.response.send_message.call_args.kwargs["ephemeral"])
        finish.set()
        await first
        self.service.start.assert_called_once_with(
            self.context, expected_settings=panel.saved, expected_snapshot=self.job.snapshot,
        )
        progress = interaction.edit_original_response.call_args.kwargs["view"]
        self.addCleanup(progress.stop)
        self.assertEqual(progress.job.id, self.job.id)
        # A delivered old confirmation cannot start a second job after transition.
        await panel.confirm.callback(_interaction())
        self.assertEqual(self.service.start.call_count, 1)

    async def test_all_callbacks_reject_another_owner_before_service_calls(self):
        confirm = self.confirmation()
        progress = self.progress(audio_job(state="completed_with_errors", counts=AudioRefreshCounts(failed=1)))
        for control in (confirm.confirm, confirm.dismiss, progress.refresh, progress.cancel, progress.retry):
            with self.subTest(control=control.label):
                interaction = _interaction(456)
                await control.callback(interaction)
                self.assertTrue(interaction.response.send_message.call_args.kwargs["ephemeral"])
        self.assertEqual(self.service.mock_calls, [])

    async def test_stale_confirmation_never_exposes_error_or_allows_blind_retry(self):
        panel = self.confirmation()
        self.service.start.side_effect = StaleAudioRefreshRequestError("private account details")
        interaction = _interaction()
        await panel.confirm.callback(interaction)
        self.assertTrue(panel.confirm.disabled)
        self.assertIn("Reopen /profile settings", panel.content())
        self.assertNotIn("private account details", panel.content())

    async def test_expiry_disables_controls_without_cancelling_work(self):
        panel = self.progress()
        message = SimpleNamespace(edit=AsyncMock())
        panel.bind_message(message)
        await panel.on_timeout()
        self.assertTrue(all(control.disabled for control in panel.children))
        self.assertIn("View audio progress", message.edit.call_args.kwargs["content"])
        await panel.cancel.callback(_interaction())
        self.service.cancel_for_owner.assert_not_called()

    async def test_admitted_start_finishes_after_panel_expires(self):
        panel = self.confirmation()
        entered = threading.Event()
        finish = threading.Event()
        self.addCleanup(finish.set)
        def start(*args, **kwargs):
            entered.set()
            self.assertTrue(finish.wait(2))
            return self.job
        self.service.start.side_effect = start
        interaction = _interaction()
        starting = asyncio.create_task(panel.confirm.callback(interaction))
        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
        expiry = asyncio.create_task(panel.on_timeout())
        await asyncio.sleep(0)
        finish.set()
        await asyncio.gather(starting, expiry)
        self.assertEqual(self.service.start.call_count, 1)
        self.assertIn("Audio update requested", interaction.edit_original_response.call_args.kwargs["content"])
        self.assertIsNone(interaction.edit_original_response.call_args.kwargs["view"])

    async def test_cancel_and_refresh_keep_captured_profile_and_counts(self):
        job = audio_job(state="running", processed_notes=2, total_notes=7,
                        counts=AudioRefreshCounts(updated=3, current=1, preserved=4))
        panel = self.progress(job)
        self.service.cancel_for_owner.return_value = replace(job, state="cancel_requested", cancel_requested=True)
        await panel.cancel.callback(_interaction())
        self.service.cancel_for_owner.assert_called_once_with(self.context, job.id)
        self.assertTrue(panel.cancel.disabled)
        self.assertIn("2 / 7", panel.content())
        self.assertIn("3 updated · 1 current · 4 preserved · 0 failed", panel.content())
        self.assertIn("completed updates are kept", panel.content())
        self.service.status_for_owner.return_value = replace(job, state="cancelled")
        await panel.refresh.callback(_interaction())
        self.service.status_for_owner.assert_called_once_with(self.context, job.id)
        self.assertIn("Cancelled", panel.content())

    async def test_retry_requires_failed_settled_job_and_sync_boundary(self):
        for state, sync, allowed in (
            ("running", "not_required", False), ("waiting_sync", "pending", False),
            ("blocked", "unknown", False), ("cancelled", "synchronized", False),
            ("completed_with_errors", "synchronized", True),
            ("completed_with_errors", "media_pending", False),
        ):
            with self.subTest(state=state, sync=sync):
                self.service.retry_failed_for_owner.reset_mock()
                panel = self.progress(audio_job(state=state, sync_state=sync, counts=AudioRefreshCounts(failed=2)))
                self.assertEqual(panel.retry.disabled, not allowed)
                await panel.retry.callback(_interaction())
                self.assertEqual(self.service.retry_failed_for_owner.call_count, int(allowed))

    async def test_sync_upload_pending_is_not_reported_as_sync_complete(self):
        panel = self.progress(audio_job(state="completed", generation_state="completed", sync_state="media_pending"))
        self.assertIn("Audio upload pending", panel.content())
        self.assertNotIn("Sync complete", panel.content())
        self.assertNotIn("ETA", panel.content())
        self.assertNotIn("%", panel.content())

    async def test_failed_automatic_read_reports_paused_without_leaking_error(self):
        panel = self.progress()
        self.service.status_for_owner.side_effect = RuntimeError("private storage details")
        next_tick = asyncio.Event()
        edited = asyncio.Event()
        async def tick(_seconds):
            await next_tick.wait()
            next_tick.clear()
        async def edit(**kwargs):
            edited.set()
        message = SimpleNamespace(edit=AsyncMock(side_effect=edit))
        with patch("anki_builder_app.interfaces.discord.commands.audio_refresh.asyncio.sleep", side_effect=tick):
            panel.bind_message(message)
            next_tick.set()
            await asyncio.wait_for(edited.wait(), timeout=2)
            panel.stop()
        self.assertIn("Automatic updates paused", message.edit.call_args.kwargs["content"])
        self.assertNotIn("private storage details", panel.content())
        self.assertFalse(panel.refresh.disabled)
        self.service.cancel_for_owner.assert_not_called()

    async def test_real_persisted_job_reopens_after_panel_expiry_and_service_restart(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "profiles.sqlite3"
            fixture = refresh_fixture(path)
            saved = fixture.settings.read(fixture.profile)
            snapshot = fixture.service.snapshot_for_owner(fixture.context, expected_settings=saved)
            confirmation = AudioRefreshConfirmationPanel(
                owner_id=101, context=fixture.context, profile_name=fixture.profile.display_name,
                saved=saved, snapshot=snapshot, service=fixture.service,
            )
            self.addCleanup(confirmation.stop)
            started = _interaction(101)
            await confirmation.confirm.callback(started)
            original = started.edit_original_response.call_args.kwargs["view"]
            self.addCleanup(original.stop)
            await original.on_timeout()

            database = RuntimeDatabase.open(path)
            restarted = AudioRefreshService(
                SqliteCanonicalUnitOfWorkFactory(database), SqliteProfileSettingsReader(database),
                SqliteAudioRefreshRepository(database),
            )
            settings = ProfileSettingsPanel(
                owner_id=101, profile=fixture.profile, context=fixture.context,
                saved=saved, preferences=fixture.settings, previews=Mock(spec=VoicePreviews),
                audio_refresh=restarted,
            )
            self.addCleanup(settings.stop)
            reopened = _interaction(101)
            await settings.audio_progress.callback(reopened)
            progress = reopened.followup.send.call_args.kwargs["view"]
            self.addCleanup(progress.stop)
            self.assertEqual(progress.job.id, original.job.id)
            self.assertEqual(progress.job.state, "queued")
            self.assertEqual(len(restarted.repository.list_jobs()), 1)
            self.assertTrue(reopened.followup.send.call_args.kwargs["ephemeral"])

            # A new confirmation of the same saved target attaches to that job.
            duplicate = AudioRefreshConfirmationPanel(
                owner_id=101, context=fixture.context, profile_name=fixture.profile.display_name,
                saved=saved, snapshot=snapshot, service=restarted,
            )
            self.addCleanup(duplicate.stop)
            attached = _interaction(101)
            await duplicate.confirm.callback(attached)
            attached_progress = attached.edit_original_response.call_args.kwargs["view"]
            self.addCleanup(attached_progress.stop)
            self.assertEqual(attached_progress.job.id, progress.job.id)
            self.assertEqual(len(restarted.repository.list_jobs()), 1)
            progress.stop()
            attached_progress.stop()


def _interaction(user_id=123):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock(), defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(edit=AsyncMock()))),
        edit_original_response=AsyncMock(return_value=SimpleNamespace(edit=AsyncMock())),
    )
