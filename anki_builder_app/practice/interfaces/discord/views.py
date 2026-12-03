"""Discord views and modals for interactive practice exercises."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace

import discord
import logging
from anki_builder_app.interfaces.discord.workflows.anki_write import owned_write_callback

from anki_builder_app.interfaces.discord.container_access import (
    interaction_matches_owner_scope,
)
from anki_builder_app.practice.interfaces.discord.text import (
    CHINESE_PRACTICE_TEXT,
    PracticeTextPack,
)


@dataclass(frozen=True)
class PracticeRunRequest:
    """One practice exercise request plus user options to preserve across repeats."""

    exercise: str
    count: int = 0
    days: int = 1


PracticeNextStepRunner = Callable[[discord.Interaction, PracticeRunRequest], Awaitable[None]]
PracticeChoiceCallback = Callable[[discord.Interaction], Awaitable[None]]


@dataclass
class PracticeAnswerSubmission:
    """Answer state collected by a practice view."""

    answer: str = ""
    answers: tuple[str, ...] = ()
    cancelled: bool = False
    skipped: bool = False
    manual_requested: bool = False


class OwnerLockedPracticeView(discord.ui.View):
    """Base view that only accepts interactions from the session owner."""

    def __init__(
        self,
        user_id: int,
        *,
        guild_id: int | None,
        text: PracticeTextPack | None = None,
        timeout: float = 600,
    ) -> None:
        super().__init__(timeout=timeout)
        self.user_id = user_id
        self.guild_id = guild_id
        self.text = text or CHINESE_PRACTICE_TEXT

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction_matches_owner_scope(
            interaction,
            user_id=self.user_id,
            guild_id=self.guild_id,
        ):
            return True
        await interaction.response.send_message(self.text.s("owner_locked"), ephemeral=True)
        return False

    def disable_all_items(self) -> None:
        for child in self.children:
            child.disabled = True

    def mark_submitted(self) -> None:
        """Disable controls and mark answer-entry controls as submitted."""
        for child in self.children:
            if getattr(child, "label", "") == self.text.s("button_manual_input"):
                child.label = self.text.s("button_submitted")
                child.style = discord.ButtonStyle.success
            child.disabled = True

    def _localize_decorated_buttons(self, labels: dict[str, str]) -> None:
        for child in self.children:
            label = getattr(child, "label", None)
            if label in labels:
                child.label = labels[label]


class ChatAnswerView(OwnerLockedPracticeView):
    """Keep the prompt visible while the user types an answer in the channel."""

    def __init__(
        self,
        user_id: int,
        *,
        guild_id: int | None,
        text: PracticeTextPack | None = None,
        timeout: float = 600,
    ) -> None:
        super().__init__(user_id, guild_id=guild_id, text=text, timeout=timeout)
        self.submission: PracticeAnswerSubmission | None = None
        self._localize_decorated_buttons({"取消": self.text.s("button_cancel")})

    @discord.ui.button(label="取消", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        del button
        self.submission = PracticeAnswerSubmission(cancelled=True)
        self.disable_all_items()
        self.stop()
        await interaction.response.edit_message(view=self)


class QuizChoiceView(OwnerLockedPracticeView):
    """Collect one quiz answer from buttons, with manual-answer fallback."""

    def __init__(
        self,
        user_id: int,
        choices: tuple[str, ...],
        *,
        guild_id: int | None,
        text: PracticeTextPack | None = None,
        timeout: float = 120,
        display: ChineseDisplayFormatter | None = None,
    ) -> None:
        super().__init__(user_id, guild_id=guild_id, text=text, timeout=timeout)
        self.submission: PracticeAnswerSubmission | None = None
        visible_choices = choices[:16]
        for index, choice in enumerate(visible_choices, start=1):
            button = discord.ui.Button(
                label=_choice_label(index, display.text(choice) if display is not None else choice),
                style=discord.ButtonStyle.secondary,
                row=(index - 1) // 4,
            )
            button.callback = self._choice_callback(choice)
            self.add_item(button)
        row = min((len(visible_choices) + 3) // 4, 4)
        manual = discord.ui.Button(label=self.text.s("button_manual_input"), style=discord.ButtonStyle.primary, row=row)
        manual.callback = self._manual_callback
        skip = discord.ui.Button(label=self.text.s("button_skip"), style=discord.ButtonStyle.secondary, row=row)
        skip.callback = self._skip_callback
        cancel = discord.ui.Button(label=self.text.s("button_cancel"), style=discord.ButtonStyle.danger, row=row)
        cancel.callback = self._cancel_callback
        self.add_item(manual)
        self.add_item(skip)
        self.add_item(cancel)

    def _choice_callback(self, choice: str) -> PracticeChoiceCallback:
        async def callback(interaction: discord.Interaction) -> None:
            self.submission = PracticeAnswerSubmission(answer=choice)
            self.disable_all_items()
            self.stop()
            await interaction.response.edit_message(view=self)

        return callback

    async def _manual_callback(self, interaction: discord.Interaction) -> None:
        self.submission = PracticeAnswerSubmission(manual_requested=True)
        self.mark_submitted()
        self.stop()
        await interaction.response.edit_message(view=self)

    async def _skip_callback(self, interaction: discord.Interaction) -> None:
        self.submission = PracticeAnswerSubmission(skipped=True)
        self.disable_all_items()
        self.stop()
        await interaction.response.edit_message(view=self)

    async def _cancel_callback(self, interaction: discord.Interaction) -> None:
        self.submission = PracticeAnswerSubmission(cancelled=True)
        self.disable_all_items()
        self.stop()
        await interaction.response.edit_message(view=self)

    async def submit_answer(self, interaction: discord.Interaction, answer: str) -> None:
        self.submission = PracticeAnswerSubmission(answer=answer, answers=(answer,))
        self.mark_submitted()
        self.stop()
        await interaction.response.edit_message(view=self)


class PracticeExerciseSelect(discord.ui.Select):
    """Select menu exposing every practice exercise."""

    def __init__(
        self,
        *,
        base_request: PracticeRunRequest,
        runner: PracticeNextStepRunner,
        text: PracticeTextPack | None = None,
    ) -> None:
        self._starting = False
        self.base_request = base_request
        self.runner = runner
        self.text = text or CHINESE_PRACTICE_TEXT
        options = [
            discord.SelectOption(label=option.label, value=option.value, description=option.description)
            for option in self.text.exercise_options
        ]
        super().__init__(
            placeholder=self.text.s("select_placeholder"),
            min_values=1,
            max_values=1,
            options=options,
        )

    @owned_write_callback
    async def callback(self, interaction: discord.Interaction) -> None:
        if self._starting:
            await interaction.response.send_message(self.text.s("next_already_requested"), ephemeral=True)
            return
        self._starting = True
        request = replace(self.base_request, exercise=self.values[0])
        try:
            self.disabled = True
            await interaction.response.edit_message(content=self.text.s("next_preparing"), view=self.view)
            await self.runner(interaction, request)
        except Exception as error:
            logging.getLogger(__name__).warning("Practice request failed (%s)", type(error).__name__)
            self.disabled = False
            try:
                await interaction.message.edit(content=self.text.s("next_failed"), view=self.view)
            finally:
                self._starting = False
        else:
            if self.view is not None:
                self.view.stop()
            await interaction.message.edit(content=self.text.s("next_finished"), view=None)


class PracticeNextStepsView(OwnerLockedPracticeView):
    """Result controls for continuing or ending a practice session."""

    def __init__(
        self,
        user_id: int,
        *,
        guild_id: int | None,
        repeat_request: PracticeRunRequest | None,
        runner: PracticeNextStepRunner,
        text: PracticeTextPack | None = None,
    ) -> None:
        super().__init__(user_id, guild_id=guild_id, text=text, timeout=300)
        self._starting = False
        self.repeat_request = repeat_request
        self.runner = runner
        self._localize_decorated_buttons(
            {
                "再来一次": self.text.s("button_repeat"),
                "查看统计": self.text.s("button_stats"),
                "结束": self.text.s("button_finish"),
            }
        )
        if repeat_request is None:
            self.repeat.disabled = True

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await super().interaction_check(interaction):
            return False
        if self._starting:
            await interaction.response.send_message(self.text.s("next_already_requested"), ephemeral=True)
            return False
        return True

    async def _start(self, interaction: discord.Interaction, request: PracticeRunRequest) -> None:
        if not await self.interaction_check(interaction):
            return
        if self._starting or self.is_finished():
            await interaction.response.send_message(self.text.s("next_already_requested"), ephemeral=True)
            return
        self._starting = True
        disabled = [item.disabled for item in self.children]
        try:
            self.disable_all_items()
            await interaction.response.edit_message(content=self.text.s("next_preparing"), view=self)
            await self.runner(interaction, request)
        except Exception as error:
            logging.getLogger(__name__).warning("Practice request failed (%s)", type(error).__name__)
            for item, was_disabled in zip(self.children, disabled, strict=True):
                item.disabled = was_disabled
            await interaction.message.edit(content=self.text.s("next_failed"), view=self)
        else:
            self.stop()
            await interaction.message.edit(content=self.text.s("next_finished"), view=None)
        finally:
            self._starting = False

    @discord.ui.button(label="再来一次", style=discord.ButtonStyle.primary)
    @owned_write_callback
    async def repeat(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        del button
        if self.repeat_request is None:
            await interaction.response.send_message(self.text.s("next_cannot_repeat"), ephemeral=True)
            return
        await self._start(interaction, self.repeat_request)

    @discord.ui.button(label="查看统计", style=discord.ButtonStyle.secondary)
    @owned_write_callback
    async def stats(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        del button
        await self._start(interaction, PracticeRunRequest("stats"))

    @discord.ui.button(label="结束", style=discord.ButtonStyle.danger)
    async def finish(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        del button
        self.disable_all_items()
        self.stop()
        await interaction.response.edit_message(view=self)


def _choice_label(index: int, choice: str) -> str:
    cleaned = " ".join(choice.split())
    label = f"{index}. {cleaned}"
    if len(label) <= 80:
        return label
    return label[:77].rstrip() + "..."
