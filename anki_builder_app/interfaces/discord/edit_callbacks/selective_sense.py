"""Discord callback gateway for selective-sense workflows."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.deck_content.models import UpsertSummary
from anki_builder_app.deck_content.workflows.manual_example_lookup import ManualExampleLookup
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.selective_add_examples import (
    SelectiveSenseExampleWorkflow,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    CardScheduleSummary,
    SelectiveAddPreview,
    SelectiveExampleCandidate,
)
from anki_builder_app.deck_content.workflows.selective_add_preview import (
    SelectiveSensePreviewWorkflow,
)
from anki_builder_app.deck_content.workflows.sense_split_cards import (
    SenseSplitCardWorkflow,
)
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitSenseDispositionEntry,
)
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer

from .scope import use_request_service


@dataclass(frozen=True)
class SelectiveSenseCallbackGateway:
    """Resolve reviewed split-card capabilities in fresh request scopes."""

    container: DiscordAppContainer
    context: DiscordRequestContext

    def build_rebuild_split_preview(
        self,
        state: NoteEditState,
    ) -> SelectiveAddPreview:
        return use_request_service(
            self.container,
            self.context,
            SelectiveSensePreviewWorkflow,
            lambda workflow: workflow.build_rebuild_preview(state),
        )

    def schedule_summary_for_state(
        self,
        state: NoteEditState,
    ) -> CardScheduleSummary:
        return use_request_service(
            self.container,
            self.context,
            SelectiveSensePreviewWorkflow,
            lambda workflow: workflow.schedule_summary_for_state(state),
        )

    def refresh_card_states(
        self,
        preview: SelectiveAddPreview,
        *,
        bundle_pronunciations: Mapping[int, str] | None = None,
        sense_pronunciations: Mapping[str, str] | None = None,
    ) -> SelectiveAddPreview:
        """Recapture pronunciation-dependent targets in a fresh request scope."""

        return use_request_service(
            self.container,
            self.context,
            SelectiveSensePreviewWorkflow,
            lambda workflow: workflow.refresh_card_states(
                preview,
                bundle_pronunciations=dict(bundle_pronunciations or {}),
                sense_pronunciations=dict(sense_pronunciations or {}),
            ),
        )

    def fetch_split_examples(
        self,
        preview: SelectiveAddPreview,
        selected_option_ids: tuple[str, ...],
    ) -> dict[str, tuple[SelectiveExampleCandidate, ...]]:
        return use_request_service(
            self.container,
            self.context,
            ManualExampleLookup,
            lambda workflow: workflow.fetch_examples(
                preview,
                selected_option_ids,
            ),
        )

    def generate_split_llm_examples(
        self,
        preview: SelectiveAddPreview,
        option_id: str,
        *,
        pronunciation: str,
    ) -> tuple[SelectiveExampleCandidate, ...]:
        return use_request_service(
            self.container,
            self.context,
            SelectiveSenseExampleWorkflow,
            lambda workflow: workflow.generate_llm_examples(
                preview,
                option_id,
                pronunciation=pronunciation,
            ),
        )

    def migrate_unsplit_rebuild_selection(
        self,
        state: NoteEditState,
        preview: SelectiveAddPreview,
        selected_examples: dict[str, SelectiveExampleCandidate],
        *,
        preserve_option_id: str,
        user_id: int,
        guild_id: int | None,
        definition_overrides: dict[str, DefinitionOverride] | None = None,
        sense_pronunciations: Mapping[str, str] | None = None,
    ) -> UpsertSummary:
        return use_request_service(
            self.container,
            self.context,
            SenseSplitCardWorkflow,
            lambda workflow: workflow.migrate_unsplit_rebuild_selection(
                state,
                preview,
                selected_examples,
                preserve_option_id=preserve_option_id,
                user_id=user_id,
                guild_id=guild_id,
                definition_overrides=definition_overrides,
                sense_pronunciations=sense_pronunciations,
            ),
        )

    def migrate_unsplit_auto_split_selection(
        self,
        state: NoteEditState,
        preview: SelectiveAddPreview,
        selected_examples: dict[str, SelectiveExampleCandidate],
        *,
        dispositions: tuple[AutoSplitSenseDispositionEntry, ...],
        preserve_option_id: str,
        user_id: int,
        guild_id: int | None,
        sense_pronunciations: Mapping[str, str],
    ) -> UpsertSummary:
        """Persist one explicitly confirmed Auto-Split rebuild family."""

        return use_request_service(
            self.container,
            self.context,
            SenseSplitCardWorkflow,
            lambda workflow: workflow.migrate_unsplit_auto_split_selection(
                state,
                preview,
                selected_examples,
                dispositions=dispositions,
                preserve_option_id=preserve_option_id,
                user_id=user_id,
                guild_id=guild_id,
                sense_pronunciations=sense_pronunciations,
            ),
        )
