"""Visible working states for Discord actions; session owners admit the work."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
import asyncio
import logging

import discord

LOGGER = logging.getLogger(__name__)


class PrivateActionProgress:
    """Serialize one user's status; a late queue notice cannot replace a result."""

    def __init__(self, interaction: discord.Interaction) -> None:
        self.interaction = interaction
        self._lock = asyncio.Lock()
        self._finished = False

    async def update(self, content: str) -> None:
        async with self._lock:
            if not self._finished:
                await self.interaction.edit_original_response(content=content)

    async def finish(self, content: str) -> None:
        async with self._lock:
            self._finished = True
            await self.interaction.edit_original_response(content=content)


class WorkingView(discord.ui.View):
    """Replace conflicting controls while preserving the message's task context."""

    def __init__(self, label: str) -> None:
        super().__init__(timeout=None)
        self.add_item(discord.ui.Button(label=label, disabled=True))


async def show_working(interaction: discord.Interaction, label: str) -> None:
    """Acknowledge a component with visible progress before external work."""
    await interaction.response.edit_message(content=label, view=WorkingView(label))


class ActionFeedback:
    """Per-panel admission for presentation work, alongside domain save claims."""

    def __init__(self) -> None:
        self.label = ""

    async def available(self, interaction: discord.Interaction) -> bool:
        if self.label:
            await interaction.response.send_message(
                f"{self.label} Please wait for this action to finish.", ephemeral=True
            )
            return False
        return True

    @asynccontextmanager
    async def panel(
        self,
        interaction: discord.Interaction,
        view: discord.ui.View,
        label: str,
        *,
        current: Callable[[], bool],
        completed: Callable[[], bool] | None = None,
        stale_message: str = "This panel is no longer current. Use the newest controls.",
    ) -> AsyncIterator[bool]:
        """Keep context visible and restore only the panel that still owns it.

        Callers validate ownership before entering and protect writes through
        complete_write. No provider or persistence operation lives in this helper.
        """
        if not await self.available(interaction):
            yield False
            return
        try:
            live = current()
        except LookupError:
            live = False
        if not live or view.is_finished():
            await interaction.response.send_message(
                stale_message, ephemeral=True
            )
            yield False
            return
        self.label = label
        started = False
        try:
            await interaction.response.edit_message(view=WorkingView(label))
            started = True
            yield True
        except Exception as error:
            LOGGER.warning("Action failed or result unavailable (%s)", type(error).__name__)
            try:
                send = interaction.followup.send if started else interaction.response.send_message
                await send("This action could not finish or display its result. Check the current card or panel before repeating it.", ephemeral=True)
            except Exception:
                LOGGER.warning("Action failure notice could not be delivered")
            if not started:
                yield False
        finally:
            # Keep the guard until the terminal edit finishes too.
            try:
                if started:
                    if view.is_finished():
                        if (completed or current)() or current():
                            await interaction.message.edit(view=None)
                    elif current():
                        await interaction.message.edit(view=view)
            except Exception as error:
                LOGGER.warning("Action controls could not refresh (%s)", type(error).__name__)
            finally:
                self.label = ""
