"""Discord existing-card editor view."""

from __future__ import annotations

import asyncio

import discord
from .action_feedback import ActionFeedback
from anki_builder_app.interfaces.discord.workflows.card_controls import CardButtonStyle
from anki_builder_app.concurrency.execution import ProviderExecutor

from anki_builder_app.interfaces.discord.container_access import (
    interaction_matches_owner_scope,
)

from anki_builder_app.deck_content.templates import (
    CardTemplate,
    EDIT_ACTION_ADD_IMAGE,
    EDIT_ACTION_CUSTOM_DEFINITION,
    EDIT_ACTION_CUSTOM_EXAMPLE,
    EDIT_ACTION_EDIT_EXAMPLE,
    EDIT_ACTION_LOOKUP_DEFINITION,
    EDIT_ACTION_NEW_EXAMPLE,
    EDIT_ACTION_REBUILD_CARD,
    EDIT_ACTION_REDO_WORD_AUDIO,
)
from anki_builder_app.deck_content.sense_split import (
    is_strict_sense_key,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.content.definition_lookup import (
    DEFAULT_CUSTOM_DEFINITION_SOURCE,
    DefinitionOverride,
    normalize_definition_override,
)
from anki_builder_app.content.llm.sense_fallback.models import (
    LLM_GENERATED_EXAMPLE_FLAG,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePresenter,
    send_discord_payload,
)
from anki_builder_app.interfaces.discord.edit_callbacks.definition import (
    EditDefinitionGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.note_query import (
    EditNoteQueryGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_callbacks.sentence_audio import (
    EditSentenceAudioGateway,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.examples import (
    ExamplePickerSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import EditSessionId
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.sentence_audio import (
    SentenceAudioSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.word_audio import (
    WordAudioSessionService,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_presentation import (
    state_display_term,
    strip_html,
    template_field_value,
)
from anki_builder_app.interfaces.discord.workflows.edit_session import EditSessionBound
from anki_builder_app.interfaces.discord.workflows.edit_definition import (
    DefinitionUpdatePreviewView as _DefinitionUpdatePreviewView,
    EditDefinitionModal as _EditDefinitionModal,
)
from anki_builder_app.interfaces.discord.workflows.edit_sibling_selection import (
    SplitSiblingSelectView as _SplitSiblingSelectView,
)
from anki_builder_app.interfaces.discord.workflows.edit_word_audio import (
    WordAudioModal as _WordAudioModal,
)
from anki_builder_app.interfaces.discord.workflows import edit_examples as _edit_examples
from anki_builder_app.interfaces.discord.workflows import edit_image as _edit_image
from anki_builder_app.interfaces.discord.workflows import rebuild_cards as _rebuild_cards
from anki_builder_app.interfaces.discord.workflows.edit_definition_presentation import (
    definition_update_preview_payload,
)


# ============================================================================
# /edit command — interactive card editor
# ============================================================================

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _state_field_value(state: NoteEditState, template: CardTemplate, field_name: str | None) -> str:
    return template_field_value(template, state.fields, field_name)


def _definition_value(state: NoteEditState, template: CardTemplate) -> str:
    return _state_field_value(state, template, template.definition_field)


def _example_value(state: NoteEditState, template: CardTemplate) -> str:
    return _state_field_value(state, template, template.example_field)


class EditCardView(EditSessionBound, discord.ui.View):
    def __init__(
        self,
        session_id: EditSessionId,
        sessions: EditSessionService,
        *,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
    ):
        super().__init__(timeout=600)
        self._feedback = ActionFeedback()
        self._bind_edit_session(session_id, sessions)
        self.callback_scope = callback_scope
        self.query = EditNoteQueryGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.sentence_audio = EditSentenceAudioGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.definitions = EditDefinitionGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.word_sessions = callback_scope.container.get(
            WordAudioSessionService
        )
        self.sentence_sessions = callback_scope.container.get(
            SentenceAudioSessionService
        )
        self.example_sessions = callback_scope.container.get(
            ExamplePickerSessionService
        )
        self.rebuild_sessions = callback_scope.container.get(
            RebuildSessionService
        )
        self.presenter = presenter
        self._apply_template_edit_actions()

    def _apply_template_edit_actions(self) -> None:
        for child in list(self.children):
            action_id = getattr(child, "custom_id", None)
            if action_id == "split.view_siblings" and not is_strict_sense_key(self.state.note_key):
                self.remove_item(child)
                continue
            if (
                isinstance(action_id, str)
                and action_id.startswith("edit.")
                and not self.query.card_template_for_state(
                    self.state
                ).supports_edit_action(action_id)
            ):
                self.remove_item(child)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return False
        return await self._feedback.available(interaction)

    def _check(self, interaction: discord.Interaction) -> bool:
        return interaction_matches_owner_scope(
            interaction,
            user_id=self.user_id,
            guild_id=self.callback_scope.context.guild_id,
        )

    @discord.ui.button(label="Redo Word Audio", style=CardButtonStyle.SECONDARY, row=0, custom_id=EDIT_ACTION_REDO_WORD_AUDIO)
    async def redo_word_audio(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        await interaction.response.send_modal(
            _WordAudioModal(
                self.session_id,
                interaction.message,
                sessions=self.sessions,
                word_sessions=self.word_sessions,
                callback_scope=self.callback_scope,
                presenter=self.presenter,
                view_factory=EditCardView,
            )
        )

    @discord.ui.button(label="New Example", style=CardButtonStyle.SECONDARY, row=0, custom_id=EDIT_ACTION_NEW_EXAMPLE)
    async def new_example(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        async with self._feedback.panel(interaction, self, "Loading examples…", current=lambda: bool(self.sessions.get(self.session_id))) as admitted:
            if not admitted:
                return

            await _edit_examples.send_example_picker(
                interaction,
                session_id=self.session_id,
                edit_message=interaction.message,
                sessions=self.sessions,
                picker_sessions=self.example_sessions,
                sentence_sessions=self.sentence_sessions,
                callback_scope=self.callback_scope,
                presenter=self.presenter,
                view_factory=EditCardView,
            )

    @discord.ui.button(label="Edit Example", style=CardButtonStyle.SECONDARY, row=0, custom_id=EDIT_ACTION_EDIT_EXAMPLE)
    async def edit_example(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        template = self.query.card_template_for_state(self.state)
        if not self.sentence_audio.strip_html_for_tts(
            _example_value(self.state, template)
        ):
            await interaction.response.send_message("This card has no current example to edit.", ephemeral=False)
            return
        await interaction.response.send_modal(
            _edit_examples.EditCurrentExampleModal(
                self.session_id,
                interaction.message,
                sessions=self.sessions,
                sentence_sessions=self.sentence_sessions,
                callback_scope=self.callback_scope,
                presenter=self.presenter,
                view_factory=EditCardView,
            )
        )

    @discord.ui.button(label="Custom Example", style=CardButtonStyle.SECONDARY, row=0, custom_id=EDIT_ACTION_CUSTOM_EXAMPLE)
    async def custom_example(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        await interaction.response.send_modal(
            _edit_examples.CustomExampleModal(
                self.session_id,
                interaction.message,
                sessions=self.sessions,
                sentence_sessions=self.sentence_sessions,
                callback_scope=self.callback_scope,
                presenter=self.presenter,
                view_factory=EditCardView,
            )
        )

    @discord.ui.button(
        label="Custom Definition",
        style=CardButtonStyle.SECONDARY,
        row=1,
        custom_id=EDIT_ACTION_CUSTOM_DEFINITION,
    )
    async def custom_definition(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        template = self.query.card_template_for_state(self.state)
        current_definition = strip_html(_definition_value(self.state, template))
        await interaction.response.send_modal(
            _EditDefinitionModal(
                self.session_id,
                interaction.message,
                sessions=self.sessions,
                callback_scope=self.callback_scope,
                presenter=self.presenter,
                view_factory=EditCardView,
                default_definition=current_definition,
                default_source=DEFAULT_CUSTOM_DEFINITION_SOURCE,
            )
        )

    @discord.ui.button(
        label="Lookup Definition",
        style=CardButtonStyle.SECONDARY,
        row=1,
        custom_id=EDIT_ACTION_LOOKUP_DEFINITION,
    )
    async def lookup_definition(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        async with self._feedback.panel(interaction, self, "Looking up definition…", current=lambda: bool(self.sessions.get(self.session_id))) as admitted:
            if not admitted:
                return
            try:
                result = await self.callback_scope.container.get(ProviderExecutor).run(
                    self.user_id, self.definitions.lookup, self.state,
                )
            except Exception:
                await interaction.followup.send("Definition lookup is unavailable. Please try again.", ephemeral=False)
                return
            if not result.has_definition:
                await interaction.followup.send(
                    f"No definition found: {result.reason or result.status}",
                    ephemeral=False,
                )
                return
            override = DefinitionOverride(
                definition=result.definition_en,
                source=result.definition_source,
                definition_flag=LLM_GENERATED_EXAMPLE_FLAG,
            )
            display = self.callback_scope.display()
            await send_discord_payload(
                interaction.followup.send,
                definition_update_preview_payload(
                    self.state,
                    self.query.card_template_for_state(self.state),
                    override,
                 display=display), display=display,
                view=_DefinitionUpdatePreviewView(
                    self.session_id,
                    override,
                    interaction.message,
                    sessions=self.sessions,
                    callback_scope=self.callback_scope,
                    presenter=self.presenter,
                    view_factory=EditCardView,
                ),
            )

    async def apply_custom_definition(
        self,
        interaction: discord.Interaction,
        override: DefinitionOverride,
    ) -> None:
        override = normalize_definition_override(override)
        display = self.callback_scope.display()
        await send_discord_payload(
            interaction.response.send_message,
            definition_update_preview_payload(
                self.state,
                self.query.card_template_for_state(self.state),
                override,
             display=display), display=display,
            view=_DefinitionUpdatePreviewView(
                self.session_id,
                override,
                interaction.message,
                sessions=self.sessions,
                callback_scope=self.callback_scope,
                presenter=self.presenter,
                view_factory=EditCardView,
            ),
        )

    @discord.ui.button(label="Add Image", style=CardButtonStyle.SECONDARY, row=1, custom_id=EDIT_ACTION_ADD_IMAGE)
    async def add_image(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        await interaction.response.send_message(
            "Choose which image field to update.",
            view=_edit_image.ImageUploadTargetView(
                self.session_id,
                interaction.message,
                sessions=self.sessions,
                callback_scope=self.callback_scope,
                presenter=self.presenter,
                view_factory=EditCardView,
            ),
            ephemeral=False,
        )

    @discord.ui.button(label="View Siblings", style=CardButtonStyle.SECONDARY, row=2, custom_id="split.view_siblings")
    async def view_siblings(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        async with self._feedback.panel(interaction, self, "Loading related cards…", current=lambda: bool(self.sessions.get(self.session_id))) as admitted:
            if not admitted:
                return
            siblings = await asyncio.to_thread(
                self.query.find_split_siblings,
                self.state,
            )
            if len(siblings) <= 1:
                await interaction.followup.send("No split siblings found for this card.", ephemeral=False)
                return
            await interaction.followup.send(
                "Select a split sibling to edit.",
                view=_SplitSiblingSelectView(
                    self.sessions.create_many(
                        siblings,
                        user_id=self.user_id,
                        guild_id=interaction.guild_id,
                    ),
                    sessions=self.sessions,
                    callback_scope=self.callback_scope,
                    presenter=self.presenter,
                    view_factory=EditCardView,
                ),
                ephemeral=False,
            )

    @discord.ui.button(label="Rebuild Card", style=CardButtonStyle.SECONDARY, row=1, custom_id=EDIT_ACTION_REBUILD_CARD)
    async def rebuild_card(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        async with self._feedback.panel(interaction, self, "Preparing rebuilt card…", current=lambda: bool(self.sessions.get(self.session_id))) as admitted:
            if not admitted:
                return
            await _rebuild_cards.send_rebuild_preview(
                interaction,
                word=state_display_term(
                    self.state,
                    self.query.card_template_for_state(self.state),
                ),
                session_id=self.session_id,
                sessions=self.sessions,
                rebuild_sessions=self.rebuild_sessions,
                edit_message=interaction.message,
                callback_scope=self.callback_scope,
                presenter=self.presenter,
                view_factory=EditCardView,
            )
