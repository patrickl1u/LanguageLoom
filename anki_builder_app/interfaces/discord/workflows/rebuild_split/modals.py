"""Custom example and definition modals for split rebuild."""

from __future__ import annotations

import discord

from anki_builder_app.content.definition_lookup import (
    DEFAULT_CUSTOM_DEFINITION_SOURCE,
    DefinitionOverride,
    normalize_definition_override,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import (
    EditSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
)
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.presentation import edit_discord_payload
from anki_builder_app.interfaces.discord.workflows.edit_session import (
    RebuildSessionBound,
)

from .navigation_port import RebuildSplitNavigator
from .presentation import rebuild_example_selection_payload


class RebuildCustomExampleModal(
    RebuildSessionBound,
    discord.ui.Modal,
):
    """Free-text example input for one split-rebuild sense."""

    sentence_input: discord.ui.TextInput = discord.ui.TextInput(
        label="Example sentence",
        style=discord.TextStyle.paragraph,
        placeholder=(
            "Enter an example sentence containing the target term..."
        ),
        required=True,
        max_length=300,
    )
    source_input: discord.ui.TextInput = discord.ui.TextInput(
        label="Example source (default: custom)",
        placeholder="custom",
        required=False,
        max_length=60,
    )

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: EditSessionService,
        rebuild_sessions: RebuildSessionService,
        navigator: RebuildSplitNavigator,
    ) -> None:
        super().__init__(title="Custom Example")
        self._bind_rebuild_session(
            session_id,
            sessions,
            rebuild_sessions,
        )
        self.navigator = navigator

    async def on_submit(self, interaction: discord.Interaction) -> None:
        sentence = str(self.sentence_input.value or "").strip()
        if not sentence:
            await interaction.response.send_message(
                "Example sentence is required.",
                ephemeral=True,
            )
            return
        self.update_rebuild_selection(
            lambda selection: selection.with_custom_example(
                sentence,
                str(self.source_input.value or ""),
            )
        )
        view = self.navigator.example_selection_view()
        display = self.navigator.display()
        await edit_discord_payload(
            interaction.response.edit_message,
            rebuild_example_selection_payload(
                self.rebuild_selection
            , display=display), display=display,
            view=view,
        )


class RebuildCustomDefinitionModal(
    RebuildSessionBound,
    discord.ui.Modal,
):
    """Free-text definition override for one split-rebuild sense."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: EditSessionService,
        rebuild_sessions: RebuildSessionService,
        navigator: RebuildSplitNavigator,
        default_definition: str = "",
        default_source: str = DEFAULT_CUSTOM_DEFINITION_SOURCE,
    ) -> None:
        super().__init__(title="Custom Definition")
        self._bind_rebuild_session(
            session_id,
            sessions,
            rebuild_sessions,
        )
        self.navigator = navigator
        self.definition_input = discord.ui.TextInput(
            label="Definition",
            style=discord.TextStyle.paragraph,
            placeholder="Enter the definition to use on the card...",
            default=default_definition[:1000] or None,
            required=True,
            max_length=1000,
        )
        self.source_input = discord.ui.TextInput(
            label="Definition source (default: custom)",
            placeholder=DEFAULT_CUSTOM_DEFINITION_SOURCE,
            default=default_source[:60] if default_source else None,
            required=False,
            max_length=60,
        )
        self.add_item(self.definition_input)
        self.add_item(self.source_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        override = DefinitionOverride(
            definition=str(self.definition_input.value or ""),
            source=str(self.source_input.value or ""),
            part_of_speech="",
        )
        if not normalize_definition_override(override).has_definition:
            await interaction.response.send_message(
                "Definition cannot be empty.",
                ephemeral=False,
            )
            return
        self.update_rebuild_selection(
            lambda selection: selection.with_definition_override(
                override
            )
        )
        view = self.navigator.example_selection_view()
        display = self.navigator.display()
        await edit_discord_payload(
            interaction.response.edit_message,
            rebuild_example_selection_payload(
                self.rebuild_selection
            , display=display), display=display,
            view=view,
        )
