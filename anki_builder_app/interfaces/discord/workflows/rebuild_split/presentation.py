"""Pure presentation for split-rebuild example selection."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveSenseSelection,
    validated_option_pronunciation,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedFieldSpec,
    DiscordEmbedSpec,
    DiscordMessagePayload,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_presentation import (
    truncate_discord_option,
)


def rebuild_example_selection_payload(
    selection: SelectiveSenseSelection,
    *,
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Render the current split-rebuild sense and its example candidates."""

    option = selection.preview.option_by_id(
        selection.current_option_id
    )
    examples = selection.current_examples(limit=25)
    schedule_suffix = (
        " Keeps existing schedule."
        if option.option_id == selection.preserve_option_id
        else ""
    )
    override = selection.definition_override_map.get(
        selection.current_option_id
    )
    definition = override.definition if override else option.definition
    source_suffix = (
        f" (custom source: {override.source})" if override else ""
    )
    pronunciation = validated_option_pronunciation(
        option,
        selection.pronunciation_selection_map.get(
            selection.current_option_id
        ),
    )
    fields = [
        DiscordEmbedFieldSpec(
            name=(
                f"{index}. "
                f"{truncate_discord_option(example.source_label, 40, display=display)}"
            ),
            value=truncate_discord_option(example.text, 250, display=display),
            inline=False,
        )
        for index, example in enumerate(examples[:5], start=1)
    ]
    if not examples:
        fields.append(
            DiscordEmbedFieldSpec(
                "No Examples",
                "Skip this sense or add a custom example.",
            )
        )
    embed = DiscordEmbedSpec(
        title=(
            f"Choose Example {selection.index + 1}/"
            f"{len(selection.selected_option_ids)}"
        ),
        description=(
            f"{selection.preview.pronunciation_label}: "
            f"`{pronunciation}`\n"
            f"{option.pos_label or 'POS'} sense "
            f"{option.sense_index}: {definition}"
            f"{source_suffix}{schedule_suffix}"
        ),
        fields=tuple(fields),
    )
    return DiscordMessagePayload(
        content="Choose one example for this sense.",
        embeds=(embed,),
    )
