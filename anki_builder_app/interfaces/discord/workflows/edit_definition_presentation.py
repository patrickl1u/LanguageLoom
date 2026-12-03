"""Discord presentation projections for reviewed definition updates."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

from anki_builder_app.content.definition_lookup import (
    DefinitionOverride,
    normalize_definition_override,
)
from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedFieldSpec,
    DiscordEmbedSpec,
    DiscordMessagePayload,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_presentation import (
    state_display_term,
    strip_html,
    template_field_value,
    truncate_discord_option,
)


def definition_update_preview_payload(
    state: NoteEditState,
    template: CardTemplate,
    override: DefinitionOverride,
    *,
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Return a review payload for one proposed existing-note definition."""

    normalized = normalize_definition_override(override)
    current_definition = strip_html(
        template_field_value(
            template,
            state.fields,
            template.definition_field,
        )
    ) or "missing"
    current_source = (
        template_field_value(
            template,
            state.fields,
            template.definition_source_field,
        )
        or "missing"
    )
    fields = (
        DiscordEmbedFieldSpec(
            "Current Definition",
            truncate_discord_option(current_definition, 500, display=display),
            inline=False,
        ),
        DiscordEmbedFieldSpec(
            "Current Source",
            truncate_discord_option(current_source, 120, display=display),
            inline=True,
        ),
        DiscordEmbedFieldSpec(
            "New Definition",
            truncate_discord_option(normalized.definition, 500, display=display),
            inline=False,
        ),
        DiscordEmbedFieldSpec(
            "New Source",
            truncate_discord_option(normalized.source, 120, display=display),
            inline=True,
        ),
    )
    embed = DiscordEmbedSpec(
        title=f"Definition Update: {state_display_term(state, template, display=display)}",
        description="Review the proposed definition before saving.",
        fields=fields,
    )
    return DiscordMessagePayload(
        content="Review definition update.",
        embeds=(embed,),
    )
