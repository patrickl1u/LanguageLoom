"""Owner-bound confirmation and private persisted audio refresh progress."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
import logging

import discord

from anki_builder_app.audio.voices import voice_preset
from anki_builder_app.audio_refresh.models import (
    ACTIVE_REFRESH_STATES,
    AudioRefreshJob,
    AudioRefreshSnapshot,
    StaleAudioRefreshRequestError,
)
from anki_builder_app.audio_refresh.service import AudioRefreshService
from anki_builder_app.interfaces.audio_refresh_presentation import (
    GENERATION_LABELS,
    STATE_LABELS,
    SYNC_LABELS,
    can_retry_failed,
    wait_reason,
)
from anki_builder_app.interfaces.discord.presentation.adapter import EditableDiscordMessage
from anki_builder_app.interfaces.discord.workflows.anki_write import owned_write_callback
from anki_builder_app.study_profiles.models import StudyProfileContext
from anki_builder_app.study_profiles.settings import ProfileSettings


LOGGER = logging.getLogger(__name__)
REOPEN_AUDIO_PROGRESS = "Run /profile settings and select View audio progress to reopen this update."
PANEL_EXPIRED = "This panel expired. " + REOPEN_AUDIO_PROGRESS
_PANEL_SECONDS = 300


def _label(value: str) -> str:
    return discord.utils.escape_mentions(discord.utils.escape_markdown(value[:200]))


class _OwnedAudioPanel(discord.ui.View):
    def __init__(
        self, *, owner_id: int, context: StudyProfileContext,
        profile_name: str, service: AudioRefreshService,
    ) -> None:
        super().__init__(timeout=_PANEL_SECONDS)
        self.owner_id = owner_id
        self.context = replace(context, user_id=owner_id)
        self.profile_name = profile_name
        self.service = service
        self._message: EditableDiscordMessage | None = None
        self._expired = False
        self._busy = False
        self._edit_lock = asyncio.Lock()
        self._notice = ""

    def bind_message(self, message: EditableDiscordMessage) -> None:
        self._message = message

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Open /profile settings to view your own audio updates.", ephemeral=True,
            )
            return False
        if self._expired or self.is_finished():
            await interaction.response.send_message(PANEL_EXPIRED, ephemeral=True)
            return False
        return True

    async def _admit(self, interaction: discord.Interaction) -> bool:
        if not await self.interaction_check(interaction):
            return False
        if self._busy:
            await interaction.response.send_message(
                "This request is already being handled. Please wait.", ephemeral=True,
            )
            return False
        # Claim before the first yield so a delivered duplicate cannot race it.
        self._busy = True
        return True


class AudioRefreshConfirmationPanel(_OwnedAudioPanel):
    def __init__(
        self, *, owner_id: int, context: StudyProfileContext, profile_name: str,
        saved: ProfileSettings, snapshot: AudioRefreshSnapshot,
        service: AudioRefreshService,
    ) -> None:
        super().__init__(
            owner_id=owner_id, context=replace(context, profile_id=snapshot.profile_id),
            profile_name=profile_name, service=service,
        )
        self.saved = saved
        self.snapshot = snapshot
        self._stale = False
        self._finished = False

    def _controls(self) -> None:
        self.confirm.disabled = self._busy or self._expired or self._stale
        self.dismiss.disabled = self._busy or self._expired

    def content(self) -> str:
        return "\n".join((
            "**Update existing audio?**",
            f"Profile: **{_label(self.profile_name)}**",
            f"Deck: **{_label(self.snapshot.deck_name)}**",
            f"Saved voice: **{_label(self.saved.voice.label)}**",
            "Update both word and sentence audio on existing notes in this deck. Custom audio and manual audio edits are preserved.",
            "The update runs in the background. Cancel stops future notes; completed updates are kept.",
            "An active update for this profile will be reopened instead of duplicated.",
            "",
            PANEL_EXPIRED if self._expired else self._notice,
        )).strip()

    async def on_timeout(self) -> None:
        self._expired = True
        async with self._edit_lock:
            self._controls()
            if self._message is not None and not self._finished:
                try:
                    await self._message.edit(content=self.content(), view=self)
                except discord.HTTPException:
                    LOGGER.info("Expired audio confirmation could not be updated")
        self.stop()

    @discord.ui.button(label="Confirm audio update", style=discord.ButtonStyle.success)
    @owned_write_callback
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._admit(interaction):
            return
        async with self._edit_lock:
            try:
                if self._stale:
                    await interaction.response.send_message(
                        "The saved settings changed. Reopen /profile settings to review the audio update.",
                        ephemeral=True,
                    )
                    return
                self._notice = "Starting audio update…"
                self._controls()
                await interaction.response.edit_message(content=self.content(), view=self)
                job = await asyncio.to_thread(
                    self.service.start, self.context,
                    expected_settings=self.saved, expected_snapshot=self.snapshot,
                )
                if self._expired:
                    await interaction.edit_original_response(
                        content="Audio update requested. " + PANEL_EXPIRED, view=None,
                    )
                else:
                    progress = AudioRefreshProgressPanel(
                        owner_id=self.owner_id, context=self.context,
                        profile_name=self.profile_name, service=self.service, job=job,
                    )
                    message = await interaction.edit_original_response(
                        content=progress.content(), view=progress,
                    )
                    progress.bind_message(message)
                self._finished = True
                self.stop()
            except StaleAudioRefreshRequestError:
                self._stale = True
                self._notice = "The saved voice or deck changed. Reopen /profile settings and review the update again."
            except (ValueError, LookupError, PermissionError):
                self._stale = True
                self._notice = "This profile is unavailable for an audio update. Reopen /profile settings to review it."
            except Exception as error:
                LOGGER.warning("Audio refresh request unavailable failure_type=%s", type(error).__name__)
                self._notice = "Could not confirm the request. Use View audio progress before trying again."
            finally:
                self._busy = False
                self._controls()
                if not self._finished:
                    try:
                        await interaction.edit_original_response(content=self.content(), view=self)
                    except discord.HTTPException:
                        LOGGER.info("Audio confirmation result could not be refreshed")

    @discord.ui.button(label="Keep existing audio", style=discord.ButtonStyle.secondary)
    async def dismiss(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._admit(interaction):
            return
        self._finished = True
        self._expired = True
        await interaction.response.edit_message(content="Audio update not started. Your saved settings are unchanged.", view=None)
        self.stop()


class AudioRefreshProgressPanel(_OwnedAudioPanel):
    def __init__(
        self, *, owner_id: int, context: StudyProfileContext, profile_name: str,
        service: AudioRefreshService, job: AudioRefreshJob,
    ) -> None:
        super().__init__(
            owner_id=owner_id, context=replace(context, profile_id=job.snapshot.profile_id),
            profile_name=profile_name, service=service,
        )
        self.job = job
        self._poll_task: asyncio.Task[None] | None = None
        self._poll_paused = False
        self._deadline = asyncio.get_running_loop().time() + _PANEL_SECONDS
        self._controls()

    def _controls(self) -> None:
        disabled = self._busy or self._expired
        self.refresh.disabled = disabled
        self.cancel.disabled = disabled or self.job.state not in ACTIVE_REFRESH_STATES or self.job.cancel_requested
        self.retry.disabled = disabled or not can_retry_failed(self.job)

    def content(self) -> str:
        total = str(self.job.total_notes) if self.job.total_notes is not None else "not counted yet"
        counts = self.job.counts
        return "\n".join(row for row in (
            f"**Audio update · {STATE_LABELS[self.job.state]}**",
            f"Profile: **{_label(self.profile_name)}**",
            f"Deck: **{_label(self.job.snapshot.deck_name)}**",
            f"Saved voice: **{_label(voice_preset(self.job.snapshot.voice_id, 'zh').label)}**",
            f"Notes processed: **{self.job.processed_notes} / {total}**",
            f"Clips: **{counts.updated} updated · {counts.current} current · {counts.preserved} preserved · {counts.failed} failed**",
            f"Phase: {GENERATION_LABELS[self.job.generation_state]}",
            f"Sync: {SYNC_LABELS[self.job.sync_state]}",
            wait_reason(self.job),
            "Cancel stops future notes; completed updates are kept." if self.job.state in ACTIVE_REFRESH_STATES else "",
            self._notice,
            PANEL_EXPIRED if self._expired else (
                "Automatic updates paused. Select Refresh progress or reopen the panel. "
                if self._poll_paused else "Updates every 5 seconds while this panel is open. "
            ) + REOPEN_AUDIO_PROGRESS,
        ) if row)

    def bind_message(self, message: EditableDiscordMessage) -> None:
        super().bind_message(message)
        if self._poll_task is None and not self._expired and not self.is_finished():
            self._poll_task = asyncio.create_task(self._poll())

    def stop(self) -> None:
        task, self._poll_task = self._poll_task, None
        if task is not None and not task.done() and task is not asyncio.current_task(loop=task.get_loop()):
            task.cancel()
        super().stop()

    async def on_timeout(self) -> None:
        self._expired = True
        async with self._edit_lock:
            self._controls()
            if self._message is not None:
                try:
                    await self._message.edit(content=self.content(), view=self)
                except discord.HTTPException:
                    LOGGER.info("Expired audio progress could not be updated")
        self.stop()

    async def _poll(self) -> None:
        try:
            while not self._expired:
                await asyncio.sleep(5)
                if asyncio.get_running_loop().time() >= self._deadline:
                    await self.on_timeout()
                    return
                async with self._edit_lock:
                    if self._expired or self._busy:
                        continue
                    job = await asyncio.to_thread(self.service.status_for_owner, self.context, self.job.id)
                    if job is None:
                        self._notice = "This audio update is unavailable. " + REOPEN_AUDIO_PROGRESS
                        self._expired = True
                    else:
                        self.job = job
                    self._controls()
                    if self._message is not None:
                        await self._message.edit(content=self.content(), view=self)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            LOGGER.info("Audio progress polling stopped failure_type=%s", type(error).__name__)
            self._poll_paused = True
            async with self._edit_lock:
                if self._message is not None:
                    try:
                        await self._message.edit(content=self.content(), view=self)
                    except discord.HTTPException:
                        LOGGER.info("Paused audio progress could not be updated")
        finally:
            # A failed read leaves the explicit Refresh button available.
            self._poll_task = None

    async def _action(
        self, interaction: discord.Interaction,
        operation: Callable[[StudyProfileContext, str], AudioRefreshJob | None],
        notice: str,
    ) -> None:
        if not await self._admit(interaction):
            return
        async with self._edit_lock:
            try:
                self._notice = notice
                self._controls()
                await interaction.response.edit_message(content=self.content(), view=self)
                job = await asyncio.to_thread(operation, self.context, self.job.id)
                if job is None:
                    self._expired = True
                    self._notice = "This audio update is unavailable."
                else:
                    self.job = job
                    self._notice = ""
            except (ValueError, LookupError, PermissionError):
                self._notice = "This action is unavailable. Refresh progress or reopen the profile settings."
            except Exception as error:
                LOGGER.warning("Audio progress action unavailable failure_type=%s", type(error).__name__)
                self._notice = "Could not confirm the result. Refresh progress before trying again."
            finally:
                self._busy = False
                self._controls()
                try:
                    await interaction.edit_original_response(content=self.content(), view=self)
                except discord.HTTPException:
                    LOGGER.info("Audio progress result could not be refreshed")

    @discord.ui.button(label="Refresh progress", style=discord.ButtonStyle.secondary)
    async def refresh(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._action(interaction, self.service.status_for_owner, "Refreshing progress…")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.danger)
    @owned_write_callback
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._action(interaction, self.service.cancel_for_owner, "Requesting cancellation after the current note…")

    @discord.ui.button(label="Retry failed", style=discord.ButtonStyle.success)
    @owned_write_callback
    async def retry(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self.interaction_check(interaction):
            return
        if not can_retry_failed(self.job):
            await interaction.response.send_message(
                "Retry failed is available after audio processing and collection sync settle.", ephemeral=True,
            )
            return
        await self._action(interaction, self.service.retry_failed_for_owner, "Queueing failed notes…")
