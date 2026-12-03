"""The personal picker separates choosing, previewing and saving."""

import asyncio
import discord
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

from anki_builder_app.audio.previews import VoicePreviewUnavailable
from anki_builder_app.audio.voices import CHINESE_DEFAULT_VOICE, CHINESE_VOICES
from anki_builder_app.interfaces.discord.commands.profile_settings import (
    ProfileSettingsPanel,
)
from anki_builder_app.interfaces.discord.presentation.chinese import (
    ChineseDisplayFormatter,
)
from tests.unit.study_profiles import test_settings as settings_tests
from anki_builder_app.audio_refresh.service import AudioRefreshService
from tests.helpers.audio_refresh import audio_job


class ProfileSettingsPanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        fixture = settings_tests.ProfileSettingsTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.profile = fixture.profile
        self.context = fixture.context
        self.preferences = fixture.service
        self.previews = _PreparedSamples()
        self.audio_refresh = Mock(spec=AudioRefreshService)
        self.audio_refresh.snapshot_for_owner.return_value = audio_job().snapshot
        self.audio_refresh.status_for_owner.return_value = audio_job()
        self.view = ProfileSettingsPanel(
            owner_id=123,
            profile=self.profile,
            context=self.context,
            saved=self.preferences.read(self.profile),
            preferences=self.preferences,
            previews=self.previews,
            audio_refresh=self.audio_refresh,
        )
        self.addCleanup(self.view.stop)
        self.assertTrue(self.view.save.disabled)

    async def test_pending_display_samples_match_actual_sentence_projection(self):
        original = self.preferences.read(self.profile)
        for mode in ("both", "simplified", "traditional", "both"):
            with self.subTest(mode=mode):
                await self.view._select(_interaction(123), "chinese_display", mode)
                display = ChineseDisplayFormatter(mode, "zh")
                lines = self.view.content().splitlines()
                self.assertIn(f"Display sample: {display.word('學習', '学习')}", lines)
                self.assertIn(f"Sentence sample: {display.text('我每天學習中文。')}", lines)
                self.assertIn("English: I study Chinese every day.", lines)
                self.assertEqual(self.preferences.read(self.profile), original)
                self.assertEqual(self.view.save.disabled, mode == "both")
        self.assertIn(
            "Both word forms; sentences keep their original script.",
            self.view.content(),
        )

    async def test_audio_confirmation_uses_saved_voice_and_captured_profile(self):
        interaction = _interaction(123)
        await self.view.update_audio.callback(interaction)
        call = interaction.followup.send.call_args
        confirmation = call.kwargs["view"]
        self.addCleanup(confirmation.stop)
        self.assertTrue(call.kwargs["ephemeral"])
        self.assertIn(self.view.saved.voice.label, call.args[0])
        self.assertIn("Deck", call.args[0])
        self.assertIn("both word and sentence audio", call.args[0])
        self.assertIn("Custom audio", call.args[0])
        self.assertEqual(confirmation.context.profile_id, self.profile.profile_id)
        self.audio_refresh.snapshot_for_owner.assert_called_once_with(
            self.view.context, expected_settings=self.view.saved,
        )
        self.audio_refresh.start.assert_not_called()

    async def test_unsaved_changes_block_audio_start_but_progress_can_reopen(self):
        await self.view._select(_interaction(123), "chinese_display", "simplified")
        self.assertTrue(self.view.update_audio.disabled)
        self.assertFalse(self.view.audio_progress.disabled)
        rejected = _interaction(123)
        await self.view.update_audio.callback(rejected)
        self.assertIn("Save your settings", rejected.followup.send.call_args.args[0])
        self.audio_refresh.snapshot_for_owner.assert_not_called()
        reopened = _interaction(123)
        await self.view.audio_progress.callback(reopened)
        progress = reopened.followup.send.call_args.kwargs["view"]
        self.addCleanup(progress.stop)
        self.assertEqual(progress.job.id, "refresh-one")
        self.audio_refresh.status_for_owner.assert_called_once_with(self.view.context)

    async def test_audio_controls_check_owner_even_when_callback_directly_delivered(self):
        for control in (self.view.update_audio, self.view.audio_progress, self.view.preview):
            with self.subTest(control=control.label):
                interaction = _interaction(456)
                await control.callback(interaction)
                self.assertTrue(interaction.response.send_message.call_args.kwargs["ephemeral"])
        self.audio_refresh.snapshot_for_owner.assert_not_called()
        self.audio_refresh.status_for_owner.assert_not_called()
        self.assertEqual(self.previews.requests, [])

    async def test_reopening_progress_without_a_job_gives_private_empty_state(self):
        self.audio_refresh.status_for_owner.return_value = None
        interaction = _interaction(123)
        await self.view.audio_progress.callback(interaction)
        self.assertEqual(interaction.followup.send.call_args.kwargs, {"ephemeral": True})
        self.assertIn("No audio update", interaction.followup.send.call_args.args[0])

    async def test_stale_audio_confirmation_reopens_review_without_starting(self):
        from anki_builder_app.audio_refresh.models import StaleAudioRefreshRequestError
        self.audio_refresh.snapshot_for_owner.side_effect = StaleAudioRefreshRequestError("private details")
        interaction = _interaction(123)
        await self.view.update_audio.callback(interaction)
        self.assertIn("Reopen /profile settings", interaction.followup.send.call_args.args[0])
        self.assertNotIn("private details", interaction.followup.send.call_args.args[0])
        self.audio_refresh.start.assert_not_called()

    async def test_compact_rows_explain_choices_and_only_mark_changes(self):
        content = self.view.content()
        self.assertIn("No unsaved changes.", content)
        self.assertNotIn("Pending:", content)
        self.assertIn("**Voice:**", content)
        self.assertIn("**Example difficulty:** Beginner", content)
        self.assertIn("Display sample: 學習 / 学习", content)
        self.assertIn("Example selection and the text saved to Anki stay unchanged.", content)
        self.assertIn("Both word forms; sentences keep their original script.", content)
        self.assertIn("Sentence sample: 我每天學習中文。", content)
        self.assertIn(
            "Auto-Split unavailable", self.view.difficulty.options[0].description
        )
        self.assertIn(
            "Auto-Split available", self.view.difficulty.options[1].description
        )
        await self.view._select(_interaction(123), "chinese_display", "simplified")
        await self.view._select(_interaction(123), "example_difficulty", "advanced")
        content = self.view.content()
        self.assertIn("Both → **Simplified only** (unsaved)", content)
        self.assertIn("Sentence sample: 我每天学习中文。", content)
        self.assertNotIn("Both word forms", content)
        self.assertIn("2 unsaved changes.", content)
        self.assertIn("Display sample: 学习", content)
        await self._select(CHINESE_VOICES[3])
        self.assertIn(
            "IndexTTS manual audio edits support pronunciation overrides",
            self.view.content(),
        )
        self.assertNotIn("Edge chooses", self.view.content())
        interaction = _interaction(123)
        await self.view.save.callback(interaction)
        self.assertIn(
            self.profile.display_name, interaction.followup.send.await_args.args[0]
        )
        self.assertIn("No unsaved changes.", self.view.content())
        self.assertNotIn("(unsaved)", self.view.content())
        self.assertLess(len(self.view.content()), 2000)
        self.assertEqual(len(self.view.to_components()), 5)

    async def test_expiry_disables_delivered_controls_and_does_not_save_pending(self):
        message = SimpleNamespace(edit=AsyncMock())
        self.view.bind_message(message)
        original = self.preferences.read(self.profile)
        await self.view._select(_interaction(123), "chinese_display", "simplified")
        await self.view.on_timeout()
        self.assertTrue(all(child.disabled for child in self.view.children))
        self.assertIn("Panel expired", message.edit.await_args.kwargs["content"])
        self.assertIn("Unsaved changes were not saved", self.view.content())
        self.assertEqual(self.preferences.read(self.profile), original)
        await self.view.save.callback(_interaction(123))
        self.assertEqual(self.preferences.read(self.profile), original)
        self.assertFalse(await self.view.interaction_check(_interaction(123)))

    async def test_expiry_during_delayed_selection_does_not_reenable_controls(self):
        started, release = asyncio.Event(), asyncio.Event()
        interaction = _interaction(123)

        async def defer():
            started.set()
            await release.wait()

        interaction.response.defer.side_effect = defer
        task = asyncio.create_task(
            self.view._select(interaction, "chinese_display", "traditional")
        )
        await started.wait()
        await self.view.on_timeout()
        release.set()
        await task
        self.assertEqual(self.view.pending, self.view.saved)
        self.assertTrue(all(child.disabled for child in self.view.children))
        interaction.edit_original_response.assert_not_awaited()

    async def test_save_feedback_is_visible_and_second_save_is_not_queued(self):
        await self._select(CHINESE_VOICES[1])
        started, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def delayed(function, *args, **kwargs):
            calls.append(function)
            started.set()
            await release.wait()
            return function(*args, **kwargs)
        first = _interaction(123)
        with patch("anki_builder_app.interfaces.discord.commands.profile_settings.asyncio.to_thread", new=delayed):
            task = asyncio.create_task(self.view.save.callback(first))
            try:
                await started.wait()
                self.assertIn("Saving changes", first.response.edit_message.await_args.kwargs["content"])
                self.assertTrue(all(child.disabled for child in self.view.children))
                duplicate = _interaction(123)
                await self.view.save.callback(duplicate)
                self.assertTrue(duplicate.response.send_message.await_args.kwargs["ephemeral"])
                self.assertEqual(len(calls), 1)
            finally:
                release.set()
                await task
        self.assertEqual(self.preferences.read(self.profile).voice, CHINESE_VOICES[1])
        self.assertNotIn("Saving changes", self.view.content())

    async def test_expiry_allows_admitted_atomic_save_to_finish(self):
        await self._select(CHINESE_VOICES[1])
        started, release = asyncio.Event(), asyncio.Event()

        async def delayed(function, *args, **kwargs):
            started.set()
            await release.wait()
            return function(*args, **kwargs)

        message = SimpleNamespace(edit=AsyncMock())
        self.view.bind_message(message)
        with patch(
            "anki_builder_app.interfaces.discord.commands.profile_settings.asyncio.to_thread",
            new=delayed,
        ):
            saving = asyncio.create_task(self.view.save.callback(_interaction(123)))
            await started.wait()
            expiring = asyncio.create_task(self.view.on_timeout())
            asyncio.get_running_loop().call_soon(release.set)
            await asyncio.gather(saving, expiring)
        self.assertEqual(self.preferences.read(self.profile).voice, CHINESE_VOICES[1])
        self.assertTrue(all(child.disabled for child in self.view.children))
        self.assertIn("Panel expired", message.edit.await_args.kwargs["content"])
        self.assertNotIn("Unsaved changes were not saved", self.view.content())

    async def test_expiry_message_failure_never_changes_preferences(self):
        original = self.preferences.read(self.profile)
        message = SimpleNamespace(
            edit=AsyncMock(
                side_effect=discord.NotFound(
                    SimpleNamespace(status=404, reason="deleted"), "deleted"
                )
            )
        )
        self.view.bind_message(message)
        await self.view.on_timeout()
        self.assertEqual(self.preferences.read(self.profile), original)
        self.assertTrue(all(child.disabled for child in self.view.children))

    async def test_other_user_cannot_interact(self):
        self.assertIn("Edge chooses its own pronunciation", self.view.content())
        interaction = _interaction(456)
        self.assertFalse(await self.view.interaction_check(interaction))
        interaction.response.send_message.assert_awaited_once()

    async def test_preview_does_not_save_and_save_does_not_need_preview(self):
        interaction = _interaction(123)
        self.assertTrue(await self.view.interaction_check(interaction))
        await self._select(CHINESE_VOICES[1])
        for _ in range(2):
            await self.view.preview.callback(interaction)
        self.assertEqual(
            self.preferences.read(self.profile).voice, CHINESE_DEFAULT_VOICE
        )
        self.assertEqual(self.previews.requests, [CHINESE_VOICES[1]] * 2)
        # Select another voice, saving without previewing it.
        await self._select(CHINESE_VOICES[2])
        self.assertFalse(self.view.save.disabled)
        await self.view.save.callback(interaction)
        self.assertEqual(self.preferences.read(self.profile).voice, CHINESE_VOICES[2])
        self.assertEqual(self.view.saved.voice, CHINESE_VOICES[2])
        self.assertTrue(self.view.save.disabled)

    async def test_save_waits_for_an_inflight_selection_before_reading_pending(self):
        selection_started = asyncio.Event()
        release_selection = asyncio.Event()
        choose_interaction = _interaction(123)

        async def defer_selection():
            selection_started.set()
            await release_selection.wait()

        choose_interaction.response.defer.side_effect = defer_selection
        with patch.object(
            type(self.view.choose),
            "values",
            new_callable=PropertyMock,
            return_value=[CHINESE_VOICES[1].preset_id],
        ):
            choose_task = asyncio.create_task(
                self.view.choose.callback(choose_interaction)
            )
            await selection_started.wait()
            save_task = asyncio.create_task(self.view.save.callback(_interaction(123)))
            try:
                with self.assertRaises(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(save_task), timeout=0.05)
            finally:
                release_selection.set()
                await asyncio.gather(choose_task, save_task)

        self.assertEqual(self.view.pending.voice, CHINESE_VOICES[1])
        self.assertEqual(self.view.saved.voice, CHINESE_VOICES[1])
        self.assertEqual(self.preferences.read(self.profile).voice, CHINESE_VOICES[1])
        self.assertTrue(self.view.save.disabled)

    async def test_older_selection_cannot_replace_a_newer_completed_selection(self):
        first_started = asyncio.Event()
        release_first = asyncio.Event()
        first_interaction = _interaction(123)

        async def defer_first():
            first_started.set()
            await release_first.wait()

        first_interaction.response.defer.side_effect = defer_first
        with patch.object(
            type(self.view.choose),
            "values",
            new_callable=PropertyMock,
            return_value=[CHINESE_VOICES[1].preset_id],
        ):
            first = asyncio.create_task(self.view.choose.callback(first_interaction))
            await first_started.wait()
        try:
            await self._select(CHINESE_VOICES[2])
        finally:
            release_first.set()
            await first

        self.assertEqual(self.view.pending.voice, CHINESE_VOICES[2])
        self.assertEqual(self.view.saved.voice, CHINESE_DEFAULT_VOICE)
        self.assertFalse(self.view.save.disabled)

    async def test_preview_waits_for_an_inflight_selection(self):
        selection_started = asyncio.Event()
        release_selection = asyncio.Event()
        choose_interaction = _interaction(123)

        async def defer_selection():
            selection_started.set()
            await release_selection.wait()

        choose_interaction.response.defer.side_effect = defer_selection
        with patch.object(
            type(self.view.choose),
            "values",
            new_callable=PropertyMock,
            return_value=[CHINESE_VOICES[1].preset_id],
        ):
            choose_task = asyncio.create_task(
                self.view.choose.callback(choose_interaction)
            )
            await selection_started.wait()
            preview_task = asyncio.create_task(
                self.view.preview.callback(_interaction(123))
            )
            try:
                with self.assertRaises(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(preview_task), timeout=0.05)
            finally:
                release_selection.set()
                await asyncio.gather(choose_task, preview_task)

        self.assertEqual(self.previews.requests, [CHINESE_VOICES[1]])

    async def test_unavailable_preview_does_not_prevent_saving(self):
        self.previews.unavailable = True
        interaction = _interaction(123)
        await self._select(CHINESE_VOICES[3])
        await self.view.preview.callback(interaction)
        interaction.followup.send.assert_awaited_with(
            "Preview unavailable", ephemeral=True
        )
        await self.view.save.callback(interaction)
        self.assertEqual(self.preferences.read(self.profile).voice, CHINESE_VOICES[3])

    async def test_all_settings_save_together_and_stale_panel_requires_review(self):
        other = ProfileSettingsPanel(
            owner_id=123,
            profile=self.profile,
            context=self.context,
            saved=self.preferences.read(self.profile),
            preferences=self.preferences,
            previews=self.previews,
            audio_refresh=self.audio_refresh,
        )
        self.addCleanup(other.stop)
        await self._select(CHINESE_VOICES[1])
        await self.view._select(_interaction(123), "example_difficulty", "advanced")
        await self.view._select(_interaction(123), "chinese_display", "traditional")
        await self.view.save.callback(_interaction(123))
        saved = self.preferences.read(self.profile)
        self.assertEqual(
            (saved.voice, saved.example_difficulty, saved.chinese_display),
            (CHINESE_VOICES[1], "advanced", "traditional"),
        )
        await other._select(_interaction(123), "chinese_display", "simplified")
        interaction = _interaction(123)
        await other.save.callback(interaction)
        self.assertEqual(self.preferences.read(self.profile), saved)
        self.assertEqual(other.pending, saved)
        self.assertIn("Review", interaction.followup.send.await_args.args[0])
        self.assertTrue(other.save.disabled)
        await other._select(_interaction(123), "chinese_display", "simplified")
        await other.save.callback(_interaction(123))
        self.assertEqual(
            self.preferences.read(self.profile).chinese_display, "simplified"
        )

    async def test_failed_atomic_save_keeps_pending_changes_for_review(self):
        await self._select(CHINESE_VOICES[1])
        original = self.preferences.read(self.profile)
        with patch.object(
            type(self.preferences), "save", side_effect=RuntimeError("disk full")
        ):
            await self.view.save.callback(_interaction(123))
        self.assertEqual(self.preferences.read(self.profile), original)
        self.assertEqual(self.view.saved, original)
        self.assertEqual(self.view.pending.voice, CHINESE_VOICES[1])
        self.assertFalse(self.view.save.disabled)

    async def _select(self, preset):
        with patch.object(
            type(self.view.choose),
            "values",
            new_callable=PropertyMock,
            return_value=[preset.preset_id],
        ):
            await self.view.choose.callback(_interaction(123))
        self.assertEqual(self.view.pending.voice, preset)
        self.assertEqual(
            [o.value for o in self.view.choose.options if o.default], [preset.preset_id]
        )


class _PreparedSamples:
    def __init__(self):
        self.requests = []
        self.unavailable = False

    def read(self, preset):
        self.requests.append(preset)
        if self.unavailable:
            raise VoicePreviewUnavailable("Preview unavailable")
        return b"prepared-sample"


def _interaction(user_id):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        response=SimpleNamespace(
            send_message=AsyncMock(), defer=AsyncMock(), edit_message=AsyncMock()
        ),
        followup=SimpleNamespace(send=AsyncMock()),
        edit_original_response=AsyncMock(),
    )
