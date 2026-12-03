"""Discord controls for updating existing-card image fields."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.workflows.sync_feedback import send_mutation_payload

import asyncio
from pathlib import Path
import re

import discord
import logging
from anki_builder_app.interfaces.anki_write_errors import write_failure_message
from .action_feedback import WorkingView
from .anki_write import owned_write_callback
from anki_builder_app.interfaces.discord.edit_sessions.image_uploads import ImageUploadSessions

from anki_builder_app.concurrency.execution import MutationExecutor

from anki_builder_app.interfaces.discord.container_access import (
    interaction_matches_owner_scope,
)

from anki_builder_app.deck_content.mutation_results import (
    EditMutationRecoveryRequiredError,
)
from anki_builder_app.interfaces.discord.edit_callbacks.note_mutation import (
    EditNoteMutationGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.note_query import (
    EditNoteQueryGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import (
    EditSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
    EditSessionNotFound,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePresenter,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactory,
    refresh_edit_card_message,
)
from anki_builder_app.interfaces.discord.workflows.edit_session import EditSessionBound


SUPPORTED_IMAGE_EXTENSIONS = frozenset({".gif", ".jpeg", ".jpg", ".png", ".webp"})
SUPPORTED_IMAGE_CONTENT_PREFIX = "image/"
IMAGE_UPLOAD_TIMEOUT_SECONDS = 120


def _image_label(label: str) -> str:
    return label if "image" in label.casefold() else f"{label} image"


def _safe_media_stem(value: str) -> str:
    stem = Path(value).stem.lower()
    stem = re.sub(r"[^a-z0-9_-]+", "_", stem).strip("_")
    return stem or "image"


def _uploaded_image_filename(note_id: int, field_name: str, original_name: str) -> str:
    extension = Path(original_name).suffix.lower()
    if extension not in SUPPORTED_IMAGE_EXTENSIONS:
        extension = ".png"
    stem = _safe_media_stem(original_name)
    field_key = _safe_media_stem(field_name)
    return f"discord_{note_id}_{field_key}_{stem}{extension}"


def _is_supported_image_attachment(attachment: discord.Attachment) -> bool:
    content_type = (attachment.content_type or "").casefold()
    extension = Path(attachment.filename).suffix.lower()
    return (
        content_type.startswith(SUPPORTED_IMAGE_CONTENT_PREFIX)
        or extension in SUPPORTED_IMAGE_EXTENSIONS
    )


class ImageUploadTargetButton(discord.ui.Button):
    def __init__(self, label: str, field_name: str) -> None:
        super().__init__(
            label=_image_label(label).title(),
            style=discord.ButtonStyle.secondary,
        )
        self.field_name = field_name

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if not isinstance(view, ImageUploadTargetView):
            await interaction.response.send_message(
                "Image upload view is no longer available.",
                ephemeral=True,
            )
            return
        await view.upload_to_field(interaction, self.field_name)


class ImageUploadTargetView(EditSessionBound, discord.ui.View):
    """Choose a template image field and persist one uploaded attachment."""

    def __init__(
        self,
        session_id: EditSessionId,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        super().__init__(timeout=180)
        self._bind_edit_session(session_id, sessions)
        self.edit_message = edit_message
        self.callback_scope = callback_scope
        self.query = EditNoteQueryGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.mutations = EditNoteMutationGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.uploads = callback_scope.container.get(ImageUploadSessions)
        self.presenter = presenter
        self.view_factory = view_factory
        template = self.query.card_template_for_state(self.state)
        self._target_labels = {
            field_name: _image_label(label)
            for label, field_name in template.image_fields
        }
        for field_name, label in self._target_labels.items():
            self.add_item(ImageUploadTargetButton(label, field_name))

    async def _wait_for_image_message(
        self,
        interaction: discord.Interaction,
        *,
        user_id: int,
    ) -> discord.Attachment | None:
        channel = interaction.channel
        if channel is None:
            await interaction.followup.send(
                "Could not read this channel.",
                ephemeral=True,
            )
            return None
        channel_id = channel.id

        def check(message: discord.Message) -> bool:
            return (
                message.author.id == user_id
                and message.channel.id == channel_id
                and bool(message.attachments)
            )

        try:
            message = await interaction.client.wait_for(
                "message",
                check=check,
                timeout=IMAGE_UPLOAD_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            await interaction.followup.send(
                "Timed out waiting for an image.",
                ephemeral=True,
            )
            return None

        for attachment in message.attachments:
            if _is_supported_image_attachment(attachment):
                return attachment
        await interaction.followup.send(
            "That message did not include a supported image.",
            ephemeral=True,
        )
        return None

    @owned_write_callback
    async def upload_to_field(
        self,
        interaction: discord.Interaction,
        field_name: str,
    ) -> None:
        try:
            current = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.response.send_message(
                "This edit session is no longer available.",
                ephemeral=True,
            )
            return
        if not interaction_matches_owner_scope(
            interaction,
            user_id=current.user_id,
            guild_id=current.guild_id,
        ):
            await interaction.response.send_message(
                "Not your session.", ephemeral=True
            )
            return

        if self.is_finished():
            await interaction.response.send_message("This image update is already complete. Use the current card controls.", ephemeral=True)
            return
        label = self._target_labels.get(field_name)
        if label is None:
            await interaction.response.send_message(
                "This image target is no longer available.",
                ephemeral=True,
            )
            return
        channel = interaction.channel
        if channel is None:
            await interaction.response.send_message("Upload images from a channel.", ephemeral=True)
            return
        token = self.uploads.claim(current.user_id, channel.id)
        if token is None:
            await interaction.response.send_message("An image upload is already waiting or being saved in this channel. Finish that upload first.", ephemeral=True)
            return
        try:
            await interaction.response.edit_message(
                content=f"Upload one image in this channel for `{label}` within 2 minutes.",
                view=WorkingView("Waiting for image…"),
            )
            attachment = await self._wait_for_image_message(
                interaction,
                user_id=current.user_id,
            )
            if attachment is None:
                return

            try:
                state = self.state
            except EditSessionNotFound:
                await interaction.followup.send(
                    "This edit session is no longer available.",
                    ephemeral=True,
                )
                return
            filename = _uploaded_image_filename(
                state.note_id,
                field_name,
                attachment.filename,
            )
            display = self.callback_scope.display()
            try:
                await interaction.message.edit(content=f"Saving image to `{label}`…", view=WorkingView("Saving image…"))
                image_data = await attachment.read()
                result = await self.callback_scope.container.get(
                    MutationExecutor
                ).run(
                    current.user_id,
                    self.mutations.update_image_field,
                    state,
                    field_name,
                    filename,
                    image_data,
                    mutation_id=interaction.id,
                )
            except EditMutationRecoveryRequiredError as exc:
                for item in self.children:
                    item.disabled = True
                self.stop()
                await interaction.message.edit(view=self)
                await send_mutation_payload(
                    interaction.followup.send,
                    self.presenter.edit_mutation_result(exc.result, str(exc)), display=display,
                    ephemeral=True,
                    container=self.callback_scope.container, context=self.callback_scope.context,
                    mutation=exc.result.mutation,
                )
                return
            except Exception as exc:
                logging.getLogger(__name__).warning("Edit action failed (%s)", type(exc).__name__)
                await interaction.followup.send(
                    write_failure_message(exc),
                    ephemeral=True,
                )
                return

            try:
                await refresh_edit_card_message(
                    self.edit_message.edit,
                    self.session_id,
                    self.sessions,
                    callback_scope=self.callback_scope,
                    presenter=self.presenter,
                    view_factory=self.view_factory,
                )
            except Exception:
                pass

            for item in self.children:
                item.disabled = True
            self.stop()
            await send_mutation_payload(
                interaction.followup.send,
                self.presenter.edit_mutation_result(result, f"Updated `{label}`."), display=display,
                ephemeral=False,
                container=self.callback_scope.container, context=self.callback_scope.context,
                mutation=result.mutation,
            )
        finally:
            try:
                self.sessions.get(self.session_id)
                await interaction.message.edit(content="Image upload finished." if self.is_finished() else "Choose an image field to try again.", view=None if self.is_finished() else self)
            except (discord.HTTPException, EditSessionNotFound):
                pass
            finally:
                self.uploads.release(current.user_id, channel.id, token)
