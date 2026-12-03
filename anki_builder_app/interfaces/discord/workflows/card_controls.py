"""Shared meanings for card-workflow buttons and final review controls."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import discord

from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveSenseSelection,
)
from anki_builder_app.interfaces.discord.edit_sessions.example_translations import (
    ExampleTranslationCache,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedFieldSpec,
    DiscordEmbedSpec,
    DiscordMessagePayload,
    edit_discord_payload,
)
from anki_builder_app.interfaces.discord.presentation.chinese import (
    ChineseDisplayFormatter,
)

REVIEW_PAGE_SIZE = 5


class CardButtonStyle:
    FORWARD = discord.ButtonStyle.primary
    SAVE = discord.ButtonStyle.success
    SECONDARY = discord.ButtonStyle.secondary
    DANGER = discord.ButtonStyle.danger


def split_save_review(
    selection: SelectiveSenseSelection,
    display: ChineseDisplayFormatter,
    cache: ExampleTranslationCache,
    page: int = 0,
) -> DiscordMessagePayload:
    fields = []
    count = len(selection.selected_option_ids)
    start = page * REVIEW_PAGE_SIZE
    for index, option_id in enumerate(
        selection.selected_option_ids[start : start + REVIEW_PAGE_SIZE], start=start
    ):
        option = selection.preview.option_by_id(option_id)
        definition = selection.definition_override_map.get(option_id)
        meaning = definition.definition if definition is not None else option.definition
        example = selection.selected_examples.get(option_id)
        text = (
            display.text(example.text)
            if example
            else "Choose an example before saving."
        )
        english = ""
        if (
            example is not None
            and selection.preview.language_pack_id == "chinese"
            and (
                selection.preview.example_difficulty == "beginner" or cache.show_english
            )
        ):
            english = (
                cache.english.get(example.text)
                or example.translation
                or "English translation unavailable."
            )
        value = f"{display.text(meaning)[:300]}\n{text[:300]}"
        if english:
            value += f"\n**English:** {english[:300]}"
        fields.append(
            DiscordEmbedFieldSpec(
                f"Card {index + 1} · {display.text(option.pos_label)}",
                value,
                inline=False,
            )
        )
    return DiscordMessagePayload(
        content="Review the meanings and confirmed sentences. Saving creates or updates separate cards.",
        embeds=(
            DiscordEmbedSpec(
                title=f"Review {count} card{'s' if count != 1 else ''}",
                fields=tuple(fields),
                footer=f"{selection.preview.language_pack_id.title()} · {selection.preview.example_difficulty.title()} · Cards {start + 1}–{min(start + REVIEW_PAGE_SIZE, count)} of {count}",
            ),
        ),
    )


class CardSaveReview(discord.ui.View):
    """A green commit only after a blue review action, retaining the owner's guards."""

    def __init__(
        self,
        *,
        check: Callable[[discord.Interaction], Awaitable[bool]],
        save: Callable[[discord.Interaction], Awaitable[None]],
        back: Callable[[discord.Interaction], Awaitable[None]],
        cancel: Callable[[discord.Interaction], Awaitable[None]],
        count: int,
        render: Callable[[int], DiscordMessagePayload],
    ) -> None:
        super().__init__(timeout=600)
        self.check, self.save_callback, self.back_callback, self.cancel_callback = (
            check,
            save,
            back,
            cancel,
        )
        self.active = True
        self.page, self.count, self.render = 0, count, render
        if count <= REVIEW_PAGE_SIZE:
            self.remove_item(self.previous)
            self.remove_item(self.next)
        self.previous.disabled = True
        self.save.label = "Save card" if count == 1 else f"Save {count} cards"

    async def show_page(self, interaction: discord.Interaction, offset: int) -> None:
        if not await self.interaction_check(interaction):
            return
        self.page = min(
            max(0, self.page + offset), (self.count - 1) // REVIEW_PAGE_SIZE
        )
        self.previous.disabled = self.page == 0
        self.next.disabled = (self.page + 1) * REVIEW_PAGE_SIZE >= self.count
        await edit_discord_payload(
            interaction.response.edit_message, self.render(self.page), view=self
        )

    @discord.ui.button(label="Previous cards", style=CardButtonStyle.SECONDARY, row=1)
    async def previous(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self.show_page(interaction, -1)

    @discord.ui.button(label="Next cards", style=CardButtonStyle.SECONDARY, row=1)
    async def next(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self.show_page(interaction, 1)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not self.active:
            await interaction.response.send_message(
                "This review is no longer current. Use the current controls.",
                ephemeral=True,
            )
            return False
        return await self.check(interaction)

    @discord.ui.button(label="Save cards", style=CardButtonStyle.SAVE)
    async def save(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if await self.interaction_check(interaction):
            await self.save_callback(interaction)

    @discord.ui.button(label="Back to examples", style=CardButtonStyle.SECONDARY)
    async def back(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if await self.interaction_check(interaction):
            self.active = False
            await self.back_callback(interaction)
            self.stop()

    @discord.ui.button(label="Cancel", style=CardButtonStyle.DANGER)
    async def cancel(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if await self.interaction_check(interaction):
            self.active = False
            await self.cancel_callback(interaction)
            self.stop()


async def show_card_save_review(
    interaction: discord.Interaction,
    *,
    selection: SelectiveSenseSelection,
    display: ChineseDisplayFormatter,
    owner: discord.ui.View,
    cache: ExampleTranslationCache,
    save: Callable[[discord.Interaction], Awaitable[None]],
    back: Callable[[discord.Interaction], Awaitable[None]],
    cancel: Callable[[discord.Interaction], Awaitable[None]],
) -> None:
    view = CardSaveReview(
        check=owner.interaction_check,
        save=save,
        back=back,
        cancel=cancel,
        count=len(selection.selected_option_ids),
        render=lambda page: split_save_review(selection, display, cache, page),
    )
    await edit_discord_payload(
        interaction.response.edit_message,
        split_save_review(selection, display, cache),
        view=view,
    )
