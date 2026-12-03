"""Custom-definition modal stage for selective add."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter, display_for_request

from anki_builder_app.concurrency.lookup import LookupExecutor
from collections.abc import Callable

import discord
from anki_builder_app.interfaces.discord.workflows.card_controls import CardButtonStyle

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.content.definition_lookup import (
    DEFAULT_CUSTOM_DEFINITION_SOURCE,
    DefinitionOverride,
    normalize_definition_override,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveSenseSelection,
)
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
    EditSessionNotFound,
    SelectiveAddRefreshInProgressError,
    SelectiveAddSelectionNotCurrentError,
)
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import (
    SelectiveAddSessionService,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePayload,
    edit_discord_payload,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.preview import (
    selective_preview_payload_with_pronunciations,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.evidence import (
    definition_override_for_bundle,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.options import (
    selective_bundle_existing_card_states,
    selective_bundle_options,
    selective_bundle_requires_edit,
    selective_card_state_status,
    truncate,
)
from .requests import (
    apply_custom_definition_for_request,
    context_for_interaction,
)
from anki_builder_app.interfaces.discord.workflows.anki_write import owned_write_callback
from .view_ports import SelectivePreviewView
from .session import (
    SelectiveAddLoadingView,
    SelectiveSessionBound,
    check_live_session_owner,
    check_session_owner,
)


MAX_CUSTOM_DEFINITION_FAMILIES = 25
MAX_CUSTOM_DEFINITION_LENGTH = 4_000


def _definition_family_label(
    selection: SelectiveSenseSelection,
    bundle_index: int,
    display: ChineseDisplayFormatter,
) -> str:
    preview = selection.preview
    bundle = preview.bundles[bundle_index]
    options = selective_bundle_options(preview, bundle_index)
    sense_label = "sense" if len(options) == 1 else "senses"
    pronunciation = (
        selection.bundle_pronunciation_map.get(bundle_index)
        or bundle.pronunciation
        or preview.seed_pronunciation
    )
    reading = f" · {pronunciation}" if pronunciation else ""
    return truncate(
        f"Card {bundle_index + 1} · "
        f"{bundle.family_label} · "
        f"{len(options)} {sense_label}{reading}",
        100, display=display,
    )


def _definition_family_description(
    selection: SelectiveSenseSelection,
    bundle_index: int,
    display: ChineseDisplayFormatter,
) -> str:
    preview = selection.preview
    options = sorted(
        selective_bundle_options(preview, bundle_index),
        key=lambda option: option.sense_index,
    )
    first_definition = " ".join(options[0].definition.split())
    existing = selective_bundle_existing_card_states(
        preview,
        bundle_index,
        bundle_pronunciations=selection.bundle_pronunciation_map,
    )
    if existing:
        states = " / ".join(
            selective_card_state_status(state) for state in existing
        )
        return truncate(
            f"{states} · use /edit · {first_definition}",
            100, display=display,
        )
    source = (
        "Custom definition"
        if bundle_index in preview.bundle_definition_override_map
        else "Dictionary definition"
    )
    return truncate(f"New · {source} · {first_definition}", 100, display=display)


class SelectiveDefinitionFamilyMenu(discord.ui.Select):
    """Choose the exact unsplit family targeted by a custom definition."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        preview_view_factory: Callable[[], SelectivePreviewView],
        bundle_indices: tuple[int, ...],
    ) -> None:
        source = sessions.get(session_id)
        self._session_id = session_id
        self._sessions = sessions
        self._container = container
        self._context = context
        self._preview_view_factory = preview_view_factory
        self._selection_revision = source.selection_revision
        self._review_revision = source.auto_split_review_revision
        display = display_for_request(container, context)
        options = [
            discord.SelectOption(
                label=_definition_family_label(
                    source.selection,
                    bundle_index, display,
                ),
                value=str(bundle_index),
                description=_definition_family_description(
                    source.selection,
                    bundle_index, display,
                ),
            )
            for bundle_index in bundle_indices[
                :MAX_CUSTOM_DEFINITION_FAMILIES
            ]
        ]
        super().__init__(
            placeholder="Choose a card family to customize...",
            options=options,
            min_values=1,
            max_values=1,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            current = self._sessions.get(self._session_id)
        except EditSessionNotFound:
            await interaction.response.send_message(
                "This add-card session is no longer active.",
                ephemeral=True,
            )
            return
        if (
            current.selection_revision != self._selection_revision
            or current.auto_split_review_revision != self._review_revision
        ):
            await interaction.response.send_message(
                "This card-family menu is stale. Use the latest preview.",
                ephemeral=True,
            )
            return
        bundle_index = int(self.values[0])
        preview = current.selection.preview
        if selective_bundle_requires_edit(
            preview,
            bundle_index,
            bundle_pronunciations=current.selection.bundle_pronunciation_map,
        ):
            await interaction.response.send_message(
                "This exact card family already exists. Use `/edit` to "
                "change or restructure its definitions without losing "
                "schedule or sense identity.",
                ephemeral=True,
            )
            return
        default = definition_override_for_bundle(preview, bundle_index)
        await interaction.response.send_modal(
            SelectivePreviewDefinitionModal(
                self._session_id,
                sessions=self._sessions,
                container=self._container,
                context=self._context,
                preview_view_factory=self._preview_view_factory,
                default_definition=default.definition,
                default_source=default.source,
                default_part_of_speech=default.part_of_speech,
                bundle_index=bundle_index,
            )
        )


class SelectiveDefinitionFamilyView(
    SelectiveSessionBound,
    discord.ui.View,
):
    """Target selector shown when one preview would write several cards."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        preview_view_factory: Callable[[], SelectivePreviewView],
        bundle_indices: tuple[int, ...],
    ) -> None:
        super().__init__(timeout=600)
        self._bind_selective_session(session_id, sessions)
        self.container = container
        self.context = context
        self.preview_view_factory = preview_view_factory
        source = sessions.get(session_id)
        self.selection_revision = source.selection_revision
        self.review_revision = source.auto_split_review_revision
        self.add_item(
            SelectiveDefinitionFamilyMenu(
                session_id,
                sessions=sessions,
                container=container,
                context=context,
                preview_view_factory=preview_view_factory,
                bundle_indices=bundle_indices,
            )
        )

    async def interaction_check(
        self,
        interaction: discord.Interaction,
    ) -> bool:
        try:
            current = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.response.send_message(
                "This add-card session is no longer active.",
                ephemeral=True,
            )
            return False
        if not await check_session_owner(
            interaction, current.user_id, current.guild_id,
        ):
            return False
        if current.refreshing or current.saving:
            await interaction.response.send_message(
                "This add-card operation is already in progress.",
                ephemeral=True,
            )
            return False
        if (
            current.selection_revision != self.selection_revision
            or current.auto_split_review_revision != self.review_revision
        ):
            await interaction.response.send_message(
                "This card-family menu is stale. Use the latest preview.",
                ephemeral=True,
            )
            return False
        return True

    def current_payload(self) -> DiscordMessagePayload:
        selection = self.selection
        preview_payload = selective_preview_payload_with_pronunciations(
            selection.preview,
            selection.bundle_pronunciation_map,
            display=display_for_request(self.container, self.context),
        )
        return DiscordMessagePayload(
            content=(
                "Choose the exact card family to customize. Existing "
                "families remain in `/edit`; selecting a new family opens "
                "one-sense-per-line definitions."
            ),
            embeds=preview_payload.embeds,
        )

    @discord.ui.button(
        label="Back to Add Cards",
        style=CardButtonStyle.SECONDARY,
        row=1,
    )
    async def back(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        view = self.preview_view_factory()
        await edit_discord_payload(
            interaction.response.edit_message, view.current_payload(),
            display=display_for_request(self.container, self.context), view=view,
        )


class SelectivePreviewDefinitionModal(
    SelectiveSessionBound,
    discord.ui.Modal,
):
    """Free-text definition input for a preview or exact card family."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        preview_view_factory: Callable[[], SelectivePreviewView],
        default_definition: str = "",
        default_source: str = DEFAULT_CUSTOM_DEFINITION_SOURCE,
        default_part_of_speech: str = "",
        bundle_index: int | None = None,
    ) -> None:
        generated_draft_too_long = (
            len(default_definition) > MAX_CUSTOM_DEFINITION_LENGTH
        )
        title = (
            truncate(
                (
                    f"Replace Long {default_part_of_speech or 'Card'} Definition"
                    if generated_draft_too_long
                    else f"Custom {default_part_of_speech or 'Card'} Definition"
                ),
                45,
                display=display_for_request(container, context),
            )
            if bundle_index is not None
            else (
                "Replace Long Definition"
                if generated_draft_too_long
                else "Custom Definition"
            )
        )
        super().__init__(title=title)
        self._bind_selective_session(session_id, sessions)
        self.container = container
        self.context = context
        self.preview_view_factory = preview_view_factory
        self.bundle_index = bundle_index
        self.locked_part_of_speech = (
            default_part_of_speech if bundle_index is not None else ""
        )
        self.generated_draft_too_long = generated_draft_too_long
        source_session = sessions.get(session_id)
        self.selection_revision = source_session.selection_revision
        self.review_revision = source_session.auto_split_review_revision
        self.definition_input = discord.ui.TextInput(
            label=(
                (
                    "Draft too long - one sense per line"
                    if bundle_index is not None
                    else "Draft too long - enter replacement"
                )
                if generated_draft_too_long
                else (
                    "Definitions - one sense per line"
                    if bundle_index is not None
                    else "Definition"
                )
            ),
            style=discord.TextStyle.paragraph,
            placeholder=(
                (
                    f"Generated draft has {len(default_definition):,} characters; "
                    + (
                        "enter a shorter replacement, one sense per line."
                        if bundle_index is not None
                        else "enter a shorter replacement."
                    )
                )
                if generated_draft_too_long
                else (
                    "Enter one final sense per line..."
                    if bundle_index is not None
                    else "Enter the definition to use on the card..."
                )
            ),
            default=(
                None
                if generated_draft_too_long
                else default_definition or None
            ),
            required=True,
            max_length=MAX_CUSTOM_DEFINITION_LENGTH,
        )
        self.source_input = discord.ui.TextInput(
            label="Definition source (default: custom)",
            placeholder=DEFAULT_CUSTOM_DEFINITION_SOURCE,
            default=default_source[:60] if default_source else None,
            required=False,
            max_length=60,
        )
        self.pos_input = (
            None
            if bundle_index is not None
            else discord.ui.TextInput(
                label="Part of speech (optional)",
                placeholder="unspecified",
                default=(
                    default_part_of_speech[:60]
                    if default_part_of_speech
                    else None
                ),
                required=False,
                max_length=60,
            )
        )
        self.add_item(self.definition_input)
        self.add_item(self.source_input)
        if self.pos_input is not None:
            self.add_item(self.pos_input)

    @owned_write_callback
    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await check_live_session_owner(
            interaction,
            self.session_id,
            self.sessions,
        ):
            return
        part_of_speech = self.locked_part_of_speech
        if self.bundle_index is None:
            assert self.pos_input is not None
            part_of_speech = str(self.pos_input.value or "")
        override = DefinitionOverride(
            definition=str(self.definition_input.value or ""),
            source=str(self.source_input.value or ""),
            part_of_speech=part_of_speech,
        )
        if not normalize_definition_override(override).has_definition:
            await interaction.response.send_message(
                "Definition cannot be empty.",
                ephemeral=False,
            )
            return
        context = context_for_interaction(self.context, interaction)
        try:
            display = display_for_request(self.container, self.context)
        except Exception:
            await interaction.response.send_message(
                "Could not load profile settings. Please try again.", ephemeral=True
            )
            return
        try:
            current, claimed_revision = self.sessions.begin_selection_refresh(
                self.session_id,
                expected_selection_revision=self.selection_revision,
                expected_review_revision=self.review_revision,
            )
        except SelectiveAddRefreshInProgressError:
            await interaction.response.send_message(
                "The target card state is already being refreshed.",
                ephemeral=True,
            )
            return
        except (SelectiveAddSelectionNotCurrentError, EditSessionNotFound):
            await interaction.response.send_message(
                "This definition form is stale or no longer active.",
                ephemeral=True,
            )
            return
        try:
            await edit_discord_payload(
                interaction.response.edit_message,
                DiscordMessagePayload(
                    content="Applying the definition and refreshing card state..."
                ), display=display,
                view=SelectiveAddLoadingView(),
            )
        except Exception:
            self._release_refresh(claimed_revision)
            raise
        try:
            enriched = await self.container.get(LookupExecutor).run(
                context.user_id,
                apply_custom_definition_for_request,
                self.container,
                context,
                current.preview,
                override,
                bundle_index=self.bundle_index,
                bundle_pronunciations=current.bundle_pronunciation_map,
            )
        except Exception as exc:
            if self._release_refresh(claimed_revision):
                await self._restore_preview(interaction)
            await interaction.followup.send(
                f"Custom definition failed: {exc}",
                ephemeral=False,
            )
            return
        try:
            self.sessions.finish_selection_refresh(
                self.session_id,
                claimed_revision=claimed_revision,
                transition=(
                    (
                        lambda selection: (
                            selection.with_restructured_preview(enriched)
                        )
                    )
                    if self.bundle_index is not None
                    else (
                        lambda selection: selection.with_preview(enriched)
                    )
                ),
            )
        except SelectiveAddSelectionNotCurrentError:
            await interaction.followup.send(
                "This preview changed while its custom definition was being "
                "applied. Submit the definition again.",
                ephemeral=True,
            )
            return
        except EditSessionNotFound:
            await interaction.followup.send(
                "This add-card session is no longer active. The custom "
                "definition was discarded.",
                ephemeral=True,
            )
            return
        try:
            view = self.preview_view_factory()
        except EditSessionNotFound:
            await interaction.followup.send(
                "This add-card session is no longer active. The custom "
                "definition was not redrawn.",
                ephemeral=True,
            )
            return
        await edit_discord_payload(
            interaction.message.edit,
            view.current_payload(), display=display,
            view=view,
        )

    def _release_refresh(self, claimed_revision: int) -> int | None:
        try:
            return self.sessions.cancel_selection_refresh(
                self.session_id,
                claimed_revision=claimed_revision,
            )
        except (SelectiveAddSelectionNotCurrentError, EditSessionNotFound):
            return None

    async def _restore_preview(self, interaction: discord.Interaction) -> None:
        try:
            view = self.preview_view_factory()
        except EditSessionNotFound:
            return
        display = display_for_request(self.container, self.context)
        await edit_discord_payload(
            interaction.message.edit,
            view.current_payload(), display=display,
            view=view,
        )
