"""Shared sentence previews with automatic or on-demand English assistance."""

from __future__ import annotations

import asyncio
import io
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace

import discord
from anki_builder_app.content.examples.readability import chinese_beginner_fit
from anki_builder_app.interfaces.discord.workflows.card_controls import CardButtonStyle

from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer
from anki_builder_app.interfaces.discord.edit_sessions.example_translations import (
    ExampleTranslationCache,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedFieldSpec,
    DiscordEmbedSpec,
    DiscordMessagePayload,
    DiscordSend,
    edit_discord_payload,
)
from anki_builder_app.interfaces.discord.presentation.chinese import (
    ChineseDisplayFormatter,
)
from .example_translations import ExampleTranslations
from .selective_add.card_status import SelectivePreviewTasks

PAGE_SIZE = 5
UNAVAILABLE = "English translation unavailable."
LOGGER = logging.getLogger(__name__)


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


@dataclass(frozen=True)
class ExampleChoice:
    value: str
    text: str
    fallback: str
    source: str


def beginner_fallback_guidance(choices: tuple[ExampleChoice, ...], *, beginner: bool) -> str:
    """Describe the existing structural signal without certifying an HSK level."""
    if beginner and choices and not any(chinese_beginner_fit(c.text) for c in choices):
        return "These examples may be harder. Try Generate AI examples."
    return ""


class BilingualExamples:
    """One rendered revision; original candidates remain owned by the workflow."""

    def __init__(
        self,
        *,
        view: discord.ui.View,
        choices: tuple[ExampleChoice, ...],
        cache: ExampleTranslationCache,
        container: DiscordAppContainer,
        user_id: int,
        display: Callable[[], ChineseDisplayFormatter],
        current: Callable[[], bool],
        confirm: Callable[[discord.Interaction, str], Awaitable[None]],
        menu_row: int = 0,
        controls_row: int = 3,
        confirmed: str = "",
        save_button: discord.ui.Button | None = None,
        automatic_english: bool = True,
        english_available: bool = True,
        level_label: str = "",
        empty_message: str = "Choose another source or add a custom example.",
        alternate_label: str = "",
        switch_source: Callable[[discord.Interaction], Awaitable[None]] | None = None,
        guidance: str = "",
        generated_choices: bool = False,
    ) -> None:
        self.automatic_english = automatic_english
        self.english_available = english_available
        self.level_label = level_label
        self.empty_message = empty_message
        self.alternate_label, self.switch_source = alternate_label, switch_source
        self.guidance = guidance
        if generated_choices:
            self.guidance = "AI-generated suggestions. Select Use this example to confirm a sentence."
            if confirmed:
                self.guidance += " Your selected sentence is unchanged."
        self.view, self.choices, self.cache = view, choices, cache
        self.container, self.user_id = container, user_id
        self.display, self.current, self.confirm = display, current, confirm
        self.page = 0
        self.selected = ""
        self.confirmed = confirmed
        self.active = True
        self.save_button = save_button
        self.save_disabled = save_button.disabled if save_button is not None else False
        self.revision = 0
        self.menu_row, self.controls_row = menu_row, controls_row
        self.translations_settled = False
        self.task: asyncio.Task[None] | None = None
        self.lock = asyncio.Lock()
        cache.generation += 1
        self.generation = cache.generation
        self.base = DiscordMessagePayload()
        self.menu: BilingualExampleMenu | None = None
        self.buttons: dict[str, _ChoiceButton] = {}
        self.refresh()

    @property
    def english_visible(self) -> bool:
        return self.english_available and (self.automatic_english or self.cache.show_english)

    def english(self, choice: ExampleChoice) -> str:
        return (
            self.cache.english.get(choice.text, "")
            or choice.fallback.strip()
            or (UNAVAILABLE if choice.text in self.cache.english or self.translations_settled else "Translating English…")
        )

    @property
    def preview(self) -> ExampleChoice | None:
        return next((c for c in self.choices if c.value == self.selected), None)

    def live(self) -> bool:
        try:
            return (
                self.active
                and self.cache.generation == self.generation
                and not self.view.is_finished()
                and self.current()
            )
        except LookupError:
            return False

    async def quiesce(self) -> None:
        # Stop publication, not the shared SDK operation. Await a Discord edit
        # already in progress before letting an interaction replace its message.
        self.active = False
        async with self.lock:
            pass

    def refresh(self) -> None:
        self.revision += 1
        if self.menu is not None:
            self.view.remove_item(self.menu)
        for button in self.buttons.values():
            self.view.remove_item(button)
        self.buttons.clear()
        self.menu = BilingualExampleMenu(self, self.menu_row)
        self.view.add_item(self.menu)
        actions = (
            [("back", "Back to examples"), ("full", "Full text"), ("use", "Use this example")]
            if self.preview is not None else
            [("previous", "Previous examples"), ("next", "Next examples")]
        )
        if self.english_available and not self.automatic_english:
            actions.append(("english", "Hide English" if self.english_visible else "Show English"))
        if self.preview is None and self.alternate_label:
            actions.append(("source", self.alternate_label))
        for action, label in actions:
            button = _ChoiceButton(self, action, label, self.controls_row)
            self.buttons[action] = button
            self.view.add_item(button)
        if self.save_button is not None:
            self.save_button.disabled = self.save_disabled or self.preview is not None
        # Keep newly constructed controls usable before payload projection.
        # Projection refreshes both menu and embed with one fresh formatter.
        self._refresh_menu_options(self.display())
        if self.preview is None:
            self.buttons["previous"].disabled = self.page == 0
            self.buttons["next"].disabled = (self.page + 1) * PAGE_SIZE >= len(self.choices)

    def _refresh_menu_options(self, display: ChineseDisplayFormatter) -> None:
        """Update display text without replacing a client's valid controls."""
        assert self.menu is not None
        start = self.page * PAGE_SIZE
        self.menu.options = [
            discord.SelectOption(
                label=clip(
                    f"{index + 1}. {'✓ ' if c.value == self.confirmed else ''}{display.text(c.text)}",
                    100,
                ),
                value=c.value,
                description=clip(self.english(c), 100) if self.english_visible else None,
                default=c.value == (self.selected or self.confirmed),
            )
            for index, c in enumerate(
                self.choices[start : start + PAGE_SIZE], start=start
            )
        ] or [discord.SelectOption(label="No examples available", value="none")]
        self.menu.disabled = not self.choices

    def payload(self, base: DiscordMessagePayload) -> DiscordMessagePayload:
        self.base = base
        display = self.display()
        self._refresh_menu_options(display)
        fields = []
        if self.preview:
            for label, value, limit in (
                ("Sentence", display.text(self.preview.text), 2200),
                ("English", self.english(self.preview), 1400),
            ):
                if label == "English" and not self.english_visible:
                    continue
                value = clip(value, limit)
                for offset in range(0, len(value), 1000):
                    fields.append(
                        DiscordEmbedFieldSpec(
                            label if offset == 0 else f"{label} (continued)",
                            value[offset : offset + 1000],
                            inline=False,
                        )
                    )
            fields.append(
                DiscordEmbedFieldSpec(
                    "Source",
                    clip(display.text(self.preview.source or "Not provided"), 120),
                    inline=False,
                )
            )
            instructions = (
                "Select Use this example to confirm, or Back to examples to compare."
            )
        else:
            start = self.page * PAGE_SIZE
            for index, choice in enumerate(
                self.choices[start : start + PAGE_SIZE], start=start
            ):
                fields.append(
                    DiscordEmbedFieldSpec(
                        f"{index + 1}. {'Selected · ' if choice.value == self.confirmed else ''}{clip(display.text(choice.source or 'Example'), 50)}",
                        f"{clip(display.text(choice.text), 280)}"
                        + (f"\n**English:** {clip(self.english(choice), 280)}" if self.english_visible else ""),
                        inline=False,
                    )
                )
            if not fields:
                fields.append(
                    DiscordEmbedFieldSpec(
                        "No examples", self.empty_message
                    )
                )
            instructions = f"Examples {start + 1 if self.choices else 0}–{min(start + PAGE_SIZE, len(self.choices))} of {len(self.choices)}. Choose a sentence to preview."
            if self.guidance:
                fields.append(DiscordEmbedFieldSpec("Example choices", self.guidance))
        confirmed_index = next(
            (
                index
                for index, choice in enumerate(self.choices, start=1)
                if choice.value == self.confirmed
            ),
            None,
        )
        if confirmed_index is not None:
            instructions += f" Selected: example {confirmed_index}."
        embed = (
            base.embeds[0]
            if base.embeds
            else DiscordEmbedSpec(title="Choose an example")
        )
        # Keep write guidance while replacing sentence-only summaries.
        guidance = tuple(
            replace(f, value=clip(f.value, 200))
            for f in embed.fields
            if f.name == "Save Plan" or f.name.startswith("Blocked Split Routes")
        )[:2]
        embed = replace(
            embed,
            title=clip(display.text(embed.title), 256),
            description=clip(display.text(embed.description), 500),
            fields=guidance + tuple(fields),
            footer=f"{self.level_label} · {instructions}" if self.level_label else instructions,
        )
        # The workflow owns content, including errors and second-save notices.
        # Keep chooser instructions in the footer so repeated projection and
        # background translations cannot erase or duplicate those notices.
        return replace(base, embeds=(embed,))

    def after_delivery(self, edit: DiscordSend) -> None:
        if self.task is None and self.live() and self.english_visible:
            self.task = self.container.get(SelectivePreviewTasks).start(self.load(edit))

    async def load(self, edit: DiscordSend) -> None:
        try:
            await self.container.get(ExampleTranslations).prepare(
                self.cache, tuple(c.text for c in self.choices), user_id=self.user_id
            )
            # The display deadline does not end the shared provider request.
            # Observe its eventual completion so a visible pending status settles.
            pending = {self.cache.pending[c.text] for c in self.choices if c.text in self.cache.pending}
            if pending:
                await asyncio.gather(*(asyncio.shield(task) for task in pending))
            self.translations_settled = True
            async with self.lock:
                if not self.live():
                    return
                # English completion changes text, not the choice revision.
                # Replacing controls here would drop clicks on the IDs still
                # displayed by clients while this background edit arrives.
                await edit_discord_payload(edit, self.base, view=self.view)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            LOGGER.warning(
                "Example translation display unavailable failure_type=%s",
                type(error).__name__,
            )

    async def act(
        self,
        interaction: discord.Interaction,
        action: str,
        revision: int,
        value: str = "",
    ) -> None:
        # The owning view checks the exact user, profile-bound session and source
        # revision. Direct callback invocation follows the same guard as Discord.
        if not await self.view.interaction_check(interaction):
            return
        if revision != self.revision:
            await interaction.response.send_message(
                "This choice has changed. Use the current panel.", ephemeral=True
            )
            return
        if action == "use":
            if self.preview is not None:
                await self.confirm(interaction, self.preview.value)
            return
        if action == "source" and self.switch_source is not None:
            await self.switch_source(interaction)
            return
        if action == "full":
            if self.preview is not None:
                text = self.display().text(self.preview.text)
                if self.english_visible:
                    text += f"\n\n{self.english(self.preview)}"
                text += f"\n\nSource: {self.preview.source}"
                attachment = discord.File(
                    io.BytesIO(text.encode("utf-8")), filename="example.txt"
                )
                try:
                    await interaction.response.send_message(
                        file=attachment, ephemeral=True
                    )
                finally:
                    attachment.close()
            return
        if action == "select":
            if not any(
                c.value == value
                for c in self.choices[
                    self.page * PAGE_SIZE : (self.page + 1) * PAGE_SIZE
                ]
            ):
                await interaction.response.send_message(
                    "This choice has changed. Use the current panel.", ephemeral=True
                )
                return
            self.selected = value
        elif action == "back":
            self.selected = ""
        elif action == "english":
            self.cache.show_english = not self.cache.show_english
            self.active = True
            self.task = None
        elif action == "previous":
            self.page = max(0, self.page - 1)
        elif action == "next":
            self.page = min(max(0, (len(self.choices) - 1) // PAGE_SIZE), self.page + 1)
        self.refresh()
        await edit_discord_payload(
            interaction.response.edit_message, self.base, view=self.view
        )
        if action == "english" and interaction.message is not None:
            self.after_delivery(interaction.message.edit)


class BilingualExampleMenu(discord.ui.Select):
    def __init__(self, chooser: BilingualExamples, row: int):
        super().__init__(
            placeholder="Preview an example sentence...", row=row, options=[]
        )
        self.chooser = chooser
        self.revision = chooser.revision

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.chooser.act(interaction, "select", self.revision, self.values[0])


class _ChoiceButton(discord.ui.Button):
    def __init__(self, chooser: BilingualExamples, action: str, label: str, row: int):
        super().__init__(
            label=label,
            row=row,
            style=CardButtonStyle.FORWARD
            if action == "use"
            else CardButtonStyle.SECONDARY,
        )
        self.chooser, self.action = chooser, action
        self.revision = chooser.revision

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.chooser.act(interaction, self.action, self.revision)


class BilingualExampleView:
    """Explicit presentation/delivery capability for the three chooser views."""

    bilingual: BilingualExamples | None = None

    def presentation_payload(
        self, payload: DiscordMessagePayload
    ) -> DiscordMessagePayload:
        return (
            self.bilingual.payload(payload) if self.bilingual is not None else payload
        )

    def after_delivery(self, edit: DiscordSend, payload: DiscordMessagePayload) -> None:
        if self.bilingual is not None:
            self.bilingual.after_delivery(edit)
