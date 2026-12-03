"""Navigation contract shared by independent split-rebuild stages."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

from collections.abc import Callable
from typing import Protocol, runtime_checkable

import discord

from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitExposureDecision,
    AutoSplitReviewEntryPoint,
    AutoSplitReviewProvenance,
    AutoSplitReviewResult,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveExampleCandidate,
)


@runtime_checkable
class RebuildSplitSenseSelectionContent(Protocol):
    """Content capability required from the rebuild sense-selection view."""

    def current_content(self, content: str) -> str: ...


def rebuild_split_sense_selection_content(
    view: discord.ui.View,
    content: str,
) -> str:
    """Render one returned sense-selection view through its typed capability."""

    if not isinstance(view, RebuildSplitSenseSelectionContent):
        raise TypeError("rebuild sense-selection view cannot render its content")
    return view.current_content(content)


class RebuildSplitNavigator(Protocol):
    """Create and transition between views for one rebuild session."""

    def display(self) -> ChineseDisplayFormatter: ...

    def sense_selection_view(self) -> discord.ui.View: ...

    def schedule_selection_view(self) -> discord.ui.View: ...

    def example_selection_view(self) -> discord.ui.View: ...

    def auto_split_disposition_review_view(
        self,
        *,
        index: int | None = None,
    ) -> discord.ui.View: ...

    def auto_split_confirmation_view(self, *, index: int = 0) -> discord.ui.View: ...

    def auto_split_example_replacement_view(
        self,
        *,
        option_id: str,
        index: int,
        return_to_confirmation: bool,
    ) -> discord.ui.View: ...

    def pronunciation_menu(self) -> discord.ui.Select: ...

    def custom_example_modal(self) -> discord.ui.Modal: ...

    def custom_definition_modal(
        self,
        *,
        default_definition: str,
        default_source: str,
    ) -> discord.ui.Modal: ...

    def auto_split_decision(
        self,
        preview: SelectiveAddPreview,
    ) -> AutoSplitExposureDecision: ...

    async def propose_auto_split(
        self,
        preview: SelectiveAddPreview,
        *,
        progress: Callable[[object], None] | None = None,
    ) -> AutoSplitReviewResult: ...

    async def fetch_examples(
        self,
        preview: SelectiveAddPreview,
        option_ids: tuple[str, ...],
    ) -> dict[str, tuple[SelectiveExampleCandidate, ...]]: ...

    def record_auto_split_confirmed(
        self,
        provenance: AutoSplitReviewProvenance,
        *,
        entrypoint: AutoSplitReviewEntryPoint,
        active_sense_count: int,
        suspended_sense_count: int,
        omitted_sense_count: int,
    ) -> None: ...

    async def load_examples(
        self,
        interaction: discord.Interaction,
        *,
        preserve_option_id: str,
    ) -> None: ...

    async def select_schedule_owner(
        self,
        interaction: discord.Interaction,
        *,
        preserve_option_id: str,
        expected_selection_revision: int,
        expected_review_revision: int,
    ) -> None: ...
