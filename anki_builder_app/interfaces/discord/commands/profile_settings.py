"""Private profile settings with atomic saves and prepared voice previews."""

from __future__ import annotations

import asyncio
import io
import logging

import discord
from anki_builder_app.interfaces.discord.workflows.card_controls import CardButtonStyle
from anki_builder_app.interfaces.discord.workflows.anki_write import owned_write_callback

from anki_builder_app.interfaces.discord.presentation.chinese import (
    ChineseDisplayFormatter,
)
from anki_builder_app.audio.previews import (
    PREVIEW_TEXT,
    VoicePreviews,
    VoicePreviewUnavailable,
)
from anki_builder_app.audio.voices import (
    CHINESE_VOICES,
    EdgeVoiceSettings,
    voice_preset,
)
from anki_builder_app.audio_refresh.service import AudioRefreshService
from anki_builder_app.audio_refresh.models import StaleAudioRefreshRequestError
from .audio_refresh import AudioRefreshConfirmationPanel, AudioRefreshProgressPanel
from anki_builder_app.interfaces.discord.presentation.adapter import (
    EditableDiscordMessage,
)
from dataclasses import replace
from typing import TypedDict, cast
from anki_builder_app.study_profiles.preferences import ChineseDisplayMode
from anki_builder_app.study_profiles.models import StudyProfile, StudyProfileContext
from anki_builder_app.study_profiles.settings import (
    ProfileSettings,
    ProfileSettingsService,
    StaleProfileSettingsError,
)


logger = logging.getLogger(__name__)

DISPLAY_LABELS = {
    "both": "Both",
    "simplified": "Simplified only",
    "traditional": "Traditional only",
}
CHINESE_DISPLAY_HELP = (
    "Changes how Chinese appears in Discord. "
    "Example selection and the text saved to Anki stay unchanged."
)
EXPIRED_MESSAGE = "Panel expired. Run /profile settings again."


class ProfileSettingsPanelDependencies(TypedDict):
    owner_id: int
    profile: StudyProfile
    context: StudyProfileContext
    saved: ProfileSettings
    preferences: ProfileSettingsService
    previews: VoicePreviews
    audio_refresh: AudioRefreshService


class ProfileSettingsPanel(discord.ui.View):
    """Only the invoking owner can save settings for the opened profile."""

    def __init__(
        self,
        *,
        owner_id: int,
        profile: StudyProfile,
        context: StudyProfileContext,
        saved: ProfileSettings,
        preferences: ProfileSettingsService,
        previews: VoicePreviews,
        audio_refresh: AudioRefreshService,
    ) -> None:
        super().__init__(timeout=300)
        self.owner_id = owner_id
        self.profile = profile
        self.context = replace(context, user_id=owner_id, profile_id=profile.profile_id)
        self.saved = saved
        self.pending = saved
        self.preferences = preferences
        self.previews = previews
        self.audio_refresh = audio_refresh
        self._message: EditableDiscordMessage | None = None
        self._expired = False
        self._saving = False
        self._audio_opening = False
        self._notice = ""
        self._edit_lock = asyncio.Lock()
        self._selection_idle = asyncio.Event()
        self._selection_idle.set()
        self._selecting = 0
        self._selection_revision: dict[str, int] = {}
        self._update_options()

    def _update_options(self) -> None:
        self.choose.options = [
            discord.SelectOption(
                label=preset.label,
                value=preset.preset_id,
                description=preset.description,
                default=preset.preset_id == self.pending.voice_id,
            )
            for preset in CHINESE_VOICES
        ]
        self.difficulty.options = [
            discord.SelectOption(
                label=value.title(),
                value=value,
                default=value == self.pending.example_difficulty,
                description=(
                    "Prefer easier examples. Auto-Split unavailable; manual selection remains available."
                    if value == "beginner"
                    else "Standard example ranking. Auto-Split available."
                ),
            )
            for value in ("beginner", "advanced")
        ]
        self.display.options = [
            discord.SelectOption(
                label=label, value=value, default=value == self.pending.chinese_display
            )
            for value, label in (
                ("both", "Both"),
                ("simplified", "Simplified only"),
                ("traditional", "Traditional only"),
            )
        ]
        for control in (
            self.choose,
            self.difficulty,
            self.display,
            self.preview,
            self.save,
        ):
            control.disabled = self._expired or self._saving
        self.save.disabled = self._expired or self._saving or self.pending == self.saved
        self.update_audio.disabled = (
            self._expired or self._saving or self._audio_opening or self.pending != self.saved
        )
        self.audio_progress.disabled = self._expired or self._saving or self._audio_opening

    def bind_message(self, message: EditableDiscordMessage) -> None:
        """Retain the delivered private panel for its expiry update."""
        self._message = message

    async def on_timeout(self) -> None:
        self._expired = True
        async with self._edit_lock:
            self._update_options()
            if self._message is not None:
                try:
                    await self._message.edit(content=self.content(), view=self)
                except discord.HTTPException:
                    logger.info("Expired settings panel could not be updated")
        self.stop()

    async def _reject_expired(self, interaction: discord.Interaction) -> bool:
        if self._expired:
            await interaction.followup.send(EXPIRED_MESSAGE, ephemeral=True)
        return self._expired

    def content(self) -> str:
        pairs = (
            ("Voice", self.saved.voice.label, self.pending.voice.label),
            (
                "Example difficulty",
                self.saved.example_difficulty.title(),
                self.pending.example_difficulty.title(),
            ),
            (
                "Chinese display",
                DISPLAY_LABELS[self.saved.chinese_display],
                DISPLAY_LABELS[self.pending.chinese_display],
            ),
        )
        changed = sum(saved != pending for _, saved, pending in pairs)
        rows = [
            f"**{label}:** {saved} → **{pending}** (unsaved)"
            if saved != pending
            else f"**{label}:** {saved}"
            for label, saved, pending in pairs
        ]
        status = (
            f"{changed} unsaved change{'s' if changed != 1 else ''}. Select Save changes to apply."
            if changed
            else "No unsaved changes."
        )
        if self._expired:
            status = EXPIRED_MESSAGE + (
                " Unsaved changes were not saved." if changed else ""
            )
        elif self._saving:
            status = "Saving changes…"
        elif self._notice:
            status = self._notice + "\n" + status
        display = ChineseDisplayFormatter(self.pending.chinese_display, "zh")
        voice_help = (
            "Edge chooses its own pronunciation; manual audio edits change spoken text."
            if isinstance(self.pending.voice.settings, EdgeVoiceSettings)
            else "IndexTTS manual audio edits support pronunciation overrides."
        )
        return "\n".join(
            (
                f"**{discord.utils.escape_markdown(self.profile.display_name)}**",
                f"Deck: **{discord.utils.escape_markdown(self.profile.deck_name)}**",
                *rows,
                f"Display sample: {display.word('學習', '学习')}",
                f"Sentence sample: {display.text('我每天學習中文。')}",
                "English: I study Chinese every day.",
                *(
                    ("Both word forms; sentences keep their original script.",)
                    if self.pending.chinese_display == "both" else ()
                ),
                "",
                status,
                "",
                CHINESE_DISPLAY_HELP,
                "Preview voice plays a prepared sample without saving. Saved settings apply to future operations for this profile.",
                "Update existing audio uses the saved voice. Save changes first if you have unsaved settings.",
                voice_help,
            )
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Open /profile settings to change your own preferences.", ephemeral=True
            )
            return False
        if self._expired:
            await interaction.response.send_message(EXPIRED_MESSAGE, ephemeral=True)
            return False
        return True

    @discord.ui.select(placeholder="Choose your Chinese voice", row=0)
    async def choose(
        self, interaction: discord.Interaction, select: discord.ui.Select
    ) -> None:
        await self._select(
            interaction, "voice_id", voice_preset(select.values[0], "zh").preset_id
        )

    @discord.ui.select(placeholder="Example difficulty", row=1)
    async def difficulty(
        self, interaction: discord.Interaction, select: discord.ui.Select
    ) -> None:
        await self._select(interaction, "example_difficulty", select.values[0])

    @discord.ui.select(placeholder="Chinese display", row=2)
    async def display(
        self, interaction: discord.Interaction, select: discord.ui.Select
    ) -> None:
        await self._select(interaction, "chinese_display", select.values[0])

    async def _select(
        self, interaction: discord.Interaction, field: str, value: str
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        revision = self._selection_revision.get(field, 0) + 1
        self._selection_revision[field] = revision
        self._selecting += 1
        self._selection_idle.clear()
        try:
            await interaction.response.defer()
            async with self._edit_lock:
                if await self._reject_expired(interaction):
                    return
                if revision == self._selection_revision[field]:
                    if field == "voice_id":
                        self.pending = replace(self.pending, voice_id=value)
                    elif field == "example_difficulty":
                        self.pending = replace(self.pending, example_difficulty=value)
                    elif field == "chinese_display":
                        self.pending = replace(
                            self.pending,
                            chinese_display=cast(ChineseDisplayMode, value),
                        )
                    else:
                        raise ValueError("Unknown settings field")
                    self._notice = ""
                    self._update_options()
                    await interaction.edit_original_response(
                        content=self.content(), view=self
                    )
        finally:
            self._selecting -= 1
            if not self._selecting:
                self._selection_idle.set()

    @discord.ui.button(
        label="Preview voice", style=discord.ButtonStyle.secondary, row=3
    )
    async def preview(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        while True:
            await self._selection_idle.wait()
            async with self._edit_lock:
                if await self._reject_expired(interaction):
                    return
                if self._selection_idle.is_set():
                    preset = self.pending.voice
                    display_mode = self.pending.chinese_display
                    break
        try:
            audio = await asyncio.to_thread(self.previews.read, preset)
        except VoicePreviewUnavailable as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        attachment = discord.File(io.BytesIO(audio), filename=f"{preset.preset_id}.mp3")
        try:
            await interaction.followup.send(
                f"{preset.label}\n{ChineseDisplayFormatter(display_mode, 'zh').text(PREVIEW_TEXT)}\nPreview only — your saved voice has not changed.",
                file=attachment,
                ephemeral=True,
            )
        finally:
            attachment.close()

    @discord.ui.button(label="Update existing audio", style=discord.ButtonStyle.primary, row=4)
    async def update_audio(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._open_audio_panel(interaction, confirm=True)

    @discord.ui.button(label="View audio progress", style=discord.ButtonStyle.secondary, row=4)
    async def audio_progress(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._open_audio_panel(interaction, confirm=False)

    async def _open_audio_panel(self, interaction: discord.Interaction, *, confirm: bool) -> None:
        if not await self.interaction_check(interaction):
            return
        if self._audio_opening:
            await interaction.response.send_message("Your audio panel is opening. Please wait.", ephemeral=True)
            return
        self._audio_opening = True
        self._update_options()
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            while True:
                await self._selection_idle.wait()
                async with self._edit_lock:
                    if await self._reject_expired(interaction):
                        return
                    if not self._selection_idle.is_set():
                        continue
                    panel: AudioRefreshConfirmationPanel | AudioRefreshProgressPanel
                    if confirm:
                        if self._saving or self.pending != self.saved:
                            await interaction.followup.send(
                                "Save your settings changes before updating existing audio. The update uses the saved voice.",
                                ephemeral=True,
                            )
                            return
                        snapshot = await asyncio.to_thread(
                            self.audio_refresh.snapshot_for_owner, self.context,
                            expected_settings=self.saved,
                        )
                        panel = AudioRefreshConfirmationPanel(
                            owner_id=self.owner_id, context=self.context,
                            profile_name=self.profile.display_name, saved=self.saved,
                            snapshot=snapshot, service=self.audio_refresh,
                        )
                    else:
                        job = await asyncio.to_thread(self.audio_refresh.status_for_owner, self.context)
                        if job is None:
                            await interaction.followup.send("No audio update has been requested for this profile.", ephemeral=True)
                            return
                        panel = AudioRefreshProgressPanel(
                            owner_id=self.owner_id, context=self.context,
                            profile_name=self.profile.display_name, service=self.audio_refresh, job=job,
                        )
                    if self._expired:
                        panel.stop()
                        await interaction.followup.send(EXPIRED_MESSAGE, ephemeral=True)
                        return
                    message = await interaction.followup.send(
                        panel.content(), view=panel, ephemeral=True, wait=True,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    panel.bind_message(message)
                    return
        except StaleAudioRefreshRequestError:
            await interaction.followup.send("The saved settings or deck changed. Reopen /profile settings to review the audio update.", ephemeral=True)
        except (ValueError, LookupError, PermissionError):
            await interaction.followup.send("This profile is unavailable for audio updates. Reopen /profile settings to review it.", ephemeral=True)
        except Exception as error:
            logger.warning("Audio panel unavailable failure_type=%s", type(error).__name__)
            await interaction.followup.send("Audio progress is temporarily unavailable. Please reopen the panel shortly.", ephemeral=True)
        finally:
            self._audio_opening = False
            self._update_options()

    @discord.ui.button(label="Save changes", style=CardButtonStyle.SAVE, row=3)
    @owned_write_callback
    async def save(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        if self._saving:
            await interaction.response.send_message("Settings are already being saved. Please wait.", ephemeral=True)
            return
        self._saving = True
        try:
            self._update_options()
            await interaction.response.edit_message(content=self.content(), view=self)
            while True:
                await self._selection_idle.wait()
                async with self._edit_lock:
                    if await self._reject_expired(interaction):
                        return
                    if not self._selection_idle.is_set():
                        continue
                    preset = self.pending
                    if preset == self.saved:
                        await interaction.followup.send(
                            "No unsaved changes. Choose a setting before saving.",
                            ephemeral=True,
                        )
                        return
                    try:
                        self.saved = await asyncio.to_thread(
                            self.preferences.save,
                            self.context,
                            expected=self.saved,
                            voice_id=preset.voice_id,
                            example_difficulty=preset.example_difficulty,
                            chinese_display=preset.chinese_display,
                        )
                    except StaleProfileSettingsError:
                        try:
                            self.profile, self.saved = await asyncio.to_thread(
                                self.preferences.for_owner, self.context
                            )
                        except (ValueError, LookupError, PermissionError) as refresh_error:
                            await interaction.followup.send(
                                str(refresh_error), ephemeral=True
                            )
                            return
                        self.pending = self.saved
                        self._notice = "Settings changed in another panel. Saved values refreshed. Review and reselect your changes."
                        self._update_options()
                        await interaction.edit_original_response(
                            content=self.content(), view=self
                        )
                        await interaction.followup.send(self._notice, ephemeral=True)
                        return
                    except (ValueError, LookupError, PermissionError) as exc:
                        await interaction.followup.send(str(exc), ephemeral=True)
                        return
                    except Exception:
                        logger.exception("Unable to save profile settings")
                        await interaction.followup.send(
                            "Could not save your settings. Please try again.",
                            ephemeral=True,
                        )
                        return
                    self.pending = self.saved
                    self._notice = ""
                    self._update_options()
                    await interaction.edit_original_response(
                        content=self.content(), view=self
                    )
                    await interaction.followup.send(
                        f"Settings saved for {discord.utils.escape_markdown(self.profile.display_name)}.",
                        ephemeral=True,
                    )
                    return
        finally:
            async with self._edit_lock:
                self._saving = False
                self._update_options()
                try:
                    await interaction.edit_original_response(content=self.content(), view=self)
                except discord.HTTPException:
                    logger.info("Settings result could not be refreshed")
