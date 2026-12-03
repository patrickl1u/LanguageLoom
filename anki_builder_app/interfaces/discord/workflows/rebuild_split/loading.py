"""Transient split-rebuild loading state."""

from __future__ import annotations

import discord


class RebuildSplitLoadingView(discord.ui.View):
    """Empty replacement view while split-rebuild work is running."""

    def __init__(self) -> None:
        super().__init__(timeout=60)
