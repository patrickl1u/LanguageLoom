"""Request-scoped selective-add application operations for Discord."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

import discord

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.content.dictionaries.sound_search import SoundWord
from anki_builder_app.languages.chinese.phonetics import parse_pinyin
from anki_builder_app.deck_content.models import UpsertSummary
from anki_builder_app.deck_content.workflows.selective_add_examples import (
    SelectiveSenseExampleWorkflow,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveExampleCandidate,
    SelectiveSenseSelection,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    DictionaryMatchConfirmation,
)
from anki_builder_app.deck_content.workflows.selective_add_preview import (
    PreparedSelectiveCardState,
    SelectiveSensePreviewWorkflow,
)
from anki_builder_app.deck_content.repository_sessions import ReadOnlyAnkiNoteRepositorySessionFactory
from anki_builder_app.deck_content.workflows.selective_add_unsplit import (
    SelectiveUnsplitAddWorkflow,
)
from anki_builder_app.deck_content.workflows.sense_split_cards import (
    SenseSplitCardWorkflow,
)
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitSenseDispositionEntry,
)
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer, DiscordRequestContainer
from anki_builder_app.interfaces.discord.permissions import AnkiAccessPolicy
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.deck_content.workflows.reviewed_unsplit_add import ReviewedUnsplitAddWorkflow
from anki_builder_app.deck_content.workflows.unsplit_example_lookup import UnsplitExampleLookup
from anki_builder_app.deck_content.workflows.manual_example_lookup import ManualExampleLookup
from anki_builder_app.deck_content.workflows.unsplit_examples import UnsplitExampleTarget


def prepare_selective_add_preview_for_request(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    raw_terms: str,
) -> SelectiveAddPreview | DictionaryMatchConfirmation:
    """Authorize and prepare one selective-add term."""

    with container({DiscordRequestContext: context}) as request_container:
        policy = request_container.get(AnkiAccessPolicy)
        profile = request_container.get(StudyProfile)
        policy.ensure_can_write(context=context, profile=profile)
        workflow = request_container.get(SelectiveSensePreviewWorkflow)
        preparation = workflow.prepare_add_preview(raw_terms)
        if isinstance(preparation, SelectiveAddPreview):
            return replace(preparation, profile_id=profile.profile_id,
                anki_account_binding=policy.preview_binding(context=context, profile=profile))
        return preparation


def prepare_sound_word_for_request(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    original: SelectiveAddPreview,
    word: SoundWord,
) -> SelectiveSenseSelection:
    """Prepare an explicitly chosen word, retaining only supported reading choices."""

    _require_pinned_preview(context, original)
    preview = prepare_selective_add_preview_for_request(container, context, word.traditional)
    if not isinstance(preview, SelectiveAddPreview):
        raise ValueError("the selected word needs a separate dictionary identity decision")
    if (
        preview.profile_id != original.profile_id
        or preview.language_pack_id != original.language_pack_id
        or preview.card_template_id != original.card_template_id
        or preview.anki_account_binding != original.anki_account_binding
    ):
        raise ValueError("the study profile changed while preparing the word")
    selection = SelectiveSenseSelection(preview)
    reading = parse_pinyin(word.pinyin, omitted_tone=5)
    for index, bundle in enumerate(preview.bundles):
        for option in bundle.pronunciation_options:
            try:
                matches = parse_pinyin(option.value, omitted_tone=5) == reading
            except ValueError:
                continue
            if matches:
                selection = selection.with_bundle_pronunciation(index, option.value)
                break
    if selection.bundle_pronunciations:
        refreshed = prepare_card_state_targets_for_request(
            container, context, preview,
            bundle_pronunciations=selection.bundle_pronunciation_map,
        )
        selection = selection.with_preview(refreshed)
    return selection


def confirm_dictionary_match_for_request(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    confirmation: DictionaryMatchConfirmation,
    *,
    use_suggested: bool,
) -> SelectiveAddPreview:
    """Authorize and resolve an explicit dictionary identity decision."""

    with container({DiscordRequestContext: context}) as request_container:
        policy = request_container.get(AnkiAccessPolicy)
        profile = request_container.get(StudyProfile)
        policy.ensure_can_write(context=context, profile=profile)
        workflow = request_container.get(SelectiveSensePreviewWorkflow)
        preview = workflow.confirm_dictionary_match(
            confirmation,
            use_suggested=use_suggested,
        )
        return replace(preview, profile_id=profile.profile_id,
            anki_account_binding=policy.preview_binding(context=context, profile=profile))


def fetch_examples_for_request(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    preview: SelectiveAddPreview,
    selected_option_ids: tuple[str, ...],
) -> dict[str, tuple[SelectiveExampleCandidate, ...]]:
    _require_pinned_preview(context, preview)
    with container({DiscordRequestContext: context}) as request_container:
        profile = request_container.get(StudyProfile)
        _require_current_preview_profile(preview, profile)
        _require_preview_binding(request_container, context, preview)
        workflow = request_container.get(ManualExampleLookup)
        return workflow.fetch_examples(preview, selected_option_ids)


def fetch_unsplit_examples_for_request(
    container: DiscordAppContainer, context: DiscordRequestContext, preview: SelectiveAddPreview,
) -> dict[str, tuple[SelectiveExampleCandidate, ...]]:
    _require_pinned_preview(context, preview)
    with container({DiscordRequestContext: context}) as request_container:
        _require_current_preview_profile(preview, request_container.get(StudyProfile))
        _require_preview_binding(request_container, context, preview)
        return request_container.get(ManualExampleLookup).fetch_unsplit(preview)


def generate_unsplit_examples_for_request(
    container: DiscordAppContainer, context: DiscordRequestContext, preview: SelectiveAddPreview,
    target: UnsplitExampleTarget, pronunciation: str,
) -> tuple[SelectiveExampleCandidate, ...]:
    _require_pinned_preview(context, preview)
    with container({DiscordRequestContext: context}) as request_container:
        _require_current_preview_profile(preview, request_container.get(StudyProfile))
        _require_preview_binding(request_container, context, preview)
        return request_container.get(UnsplitExampleLookup).generate(preview, target, pronunciation)


def save_reviewed_unsplit_for_request(
    container: DiscordAppContainer, context: DiscordRequestContext, preview: SelectiveAddPreview,
    bundle_pronunciations: Mapping[int, str], selected_examples: Mapping[str, SelectiveExampleCandidate],
    *, recreate_missing_cards: bool = False,
) -> UpsertSummary:
    if context.user_id is None:
        raise ValueError("Cannot add cards without a Discord user id.")
    _require_pinned_preview(context, preview)
    with container({DiscordRequestContext: context}) as request_container:
        profile = request_container.get(StudyProfile)
        request_container.get(AnkiAccessPolicy).ensure_can_write(context=context, profile=profile)
        _require_current_preview_profile(preview, profile)
        _require_preview_binding(request_container, context, preview)
        return request_container.get(ReviewedUnsplitAddWorkflow).save(
            preview, selected_examples=selected_examples, bundle_pronunciations=bundle_pronunciations,
            user_id=context.user_id, guild_id=context.guild_id, recreate_missing_cards=recreate_missing_cards,
        )


def generate_llm_examples_for_request(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    preview: SelectiveAddPreview,
    option_id: str,
    pronunciation: str,
) -> tuple[SelectiveExampleCandidate, ...]:
    _require_pinned_preview(context, preview)
    with container({DiscordRequestContext: context}) as request_container:
        profile = request_container.get(StudyProfile)
        _require_current_preview_profile(preview, profile)
        _require_preview_binding(request_container, context, preview)
        workflow = request_container.get(SelectiveSenseExampleWorkflow)
        return workflow.generate_llm_examples(
            preview,
            option_id,
            pronunciation=pronunciation,
        )


def lookup_definition_for_request(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    preview: SelectiveAddPreview,
    *,
    bundle_pronunciations: Mapping[int, str],
) -> SelectiveAddPreview:
    _require_pinned_preview(context, preview)
    with container({DiscordRequestContext: context}) as request_container:
        profile = request_container.get(StudyProfile)
        _require_current_preview_profile(preview, profile)
        _require_preview_binding(request_container, context, preview)
        workflow = request_container.get(SelectiveSensePreviewWorkflow)
        return workflow.lookup_definition(
            preview,
            bundle_pronunciations=bundle_pronunciations,
        )


def apply_custom_definition_for_request(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    preview: SelectiveAddPreview,
    override: DefinitionOverride,
    *,
    bundle_index: int | None,
    bundle_pronunciations: Mapping[int, str],
) -> SelectiveAddPreview:
    _require_pinned_preview(context, preview)
    with container({DiscordRequestContext: context}) as request_container:
        profile = request_container.get(StudyProfile)
        _require_current_preview_profile(preview, profile)
        _require_preview_binding(request_container, context, preview)
        workflow = request_container.get(SelectiveSensePreviewWorkflow)
        return workflow.apply_custom_definition(
            preview,
            override,
            bundle_index=bundle_index,
            bundle_pronunciations=bundle_pronunciations,
        )


def refresh_card_states_for_request(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    preview: SelectiveAddPreview,
    *,
    bundle_pronunciations: Mapping[int, str] | None = None,
    sense_pronunciations: Mapping[str, str] | None = None,
) -> SelectiveAddPreview:
    """Authorize and recapture exact targets after pronunciation changes."""

    _require_pinned_preview(context, preview)
    with container({DiscordRequestContext: context}) as request_container:
        policy = request_container.get(AnkiAccessPolicy)
        profile = request_container.get(StudyProfile)
        policy.ensure_can_write(context=context, profile=profile)
        _require_current_preview_profile(preview, profile)
        _require_preview_binding(request_container, context, preview)
        workflow = request_container.get(SelectiveSensePreviewWorkflow)
        return workflow.refresh_card_states(
            preview,
            bundle_pronunciations=dict(bundle_pronunciations or {}),
            sense_pronunciations=dict(sense_pronunciations or {}),
        )


def prepare_card_state_targets_for_request(
    container: DiscordAppContainer, context: DiscordRequestContext,
    preview: SelectiveAddPreview, *,
    bundle_pronunciations: Mapping[int, str] | None = None,
    sense_pronunciations: Mapping[str, str] | None = None,
) -> SelectiveAddPreview:
    """Change draft identities without waiting for an Anki connection."""
    _require_pinned_preview(context, preview)
    with container({DiscordRequestContext: context}) as request_container:
        policy = request_container.get(AnkiAccessPolicy)
        profile = request_container.get(StudyProfile)
        policy.ensure_can_write(context=context, profile=profile)
        _require_current_preview_profile(preview, profile)
        _require_preview_binding(request_container, context, preview)
        workflow = request_container.get(SelectiveSensePreviewWorkflow)
        return workflow.prepare_card_state_targets(
            preview, bundle_pronunciations=dict(bundle_pronunciations or {}),
            sense_pronunciations=dict(sense_pronunciations or {}),
        )


def prepare_card_state_capture_for_request(
    container: DiscordAppContainer, context: DiscordRequestContext,
    selection: SelectiveSenseSelection,
) -> PreparedSelectiveCardState:
    """Prepare redirect fallbacks and selected identities on the lookup pool."""
    preview = selection.preview
    _require_pinned_preview(context, preview)
    with container({DiscordRequestContext: context}) as request_container:
        profile = request_container.get(StudyProfile)
        _require_current_preview_profile(preview, profile)
        _require_preview_binding(request_container, context, preview)
        workflow = request_container.get(SelectiveSensePreviewWorkflow)
        return workflow.prepare_card_state_capture(
            preview, bundle_pronunciations=selection.bundle_pronunciation_map,
            sense_pronunciations=selection.pronunciation_selection_map,
        )


def capture_card_states_for_request(
    container: DiscordAppContainer, context: DiscordRequestContext,
    captures: tuple[PreparedSelectiveCardState, ...],
) -> tuple[SelectiveAddPreview | Exception, ...]:
    """Read one prepared account/profile batch in a single read-only session."""
    if not captures:
        return ()
    with container({DiscordRequestContext: context}) as request_container:
        profile = request_container.get(StudyProfile)
        for capture in captures:
            _require_pinned_preview(context, capture.preview)
            _require_current_preview_profile(capture.preview, profile)
            _require_preview_binding(request_container, context, capture.preview)
        workflow = request_container.get(SelectiveSensePreviewWorkflow)
        sessions = request_container.get(ReadOnlyAnkiNoteRepositorySessionFactory)
        results: list[SelectiveAddPreview | Exception] = []
        with sessions.open() as repository:
            for capture in captures:
                try:
                    result = workflow.capture_card_states(repository, capture)
                    _require_preview_binding(request_container, context, capture.preview)
                    results.append(result)
                except Exception as exc:
                    results.append(exc)
        return tuple(results)


def upsert_unsplit_for_request(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    preview: SelectiveAddPreview,
    bundle_pronunciations: Mapping[int, str],
    *,
    recreate_missing_cards: bool = False,
) -> UpsertSummary:
    if context.user_id is None:
        raise ValueError("Cannot add cards without a Discord user id.")
    _require_pinned_preview(context, preview)
    with container({DiscordRequestContext: context}) as request_container:
        policy = request_container.get(AnkiAccessPolicy)
        profile = request_container.get(StudyProfile)
        policy.ensure_can_write(context=context, profile=profile)
        _require_current_preview_profile(preview, profile)
        _require_preview_binding(request_container, context, preview)
        workflow = request_container.get(SelectiveUnsplitAddWorkflow)
        return workflow.upsert_unsplit(
            preview,
            bundle_pronunciations=bundle_pronunciations,
            user_id=context.user_id,
            guild_id=context.guild_id,
            recreate_missing_cards=recreate_missing_cards,
        )


def upsert_definition_override_for_request(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    preview: SelectiveAddPreview,
    bundle_pronunciations: Mapping[int, str],
    *,
    recreate_missing_cards: bool = False,
) -> UpsertSummary:
    if context.user_id is None:
        raise ValueError("Cannot add cards without a Discord user id.")
    _require_pinned_preview(context, preview)
    with container({DiscordRequestContext: context}) as request_container:
        policy = request_container.get(AnkiAccessPolicy)
        profile = request_container.get(StudyProfile)
        policy.ensure_can_write(context=context, profile=profile)
        _require_current_preview_profile(preview, profile)
        _require_preview_binding(request_container, context, preview)
        workflow = request_container.get(SenseSplitCardWorkflow)
        return workflow.upsert_definition_override(
            preview,
            bundle_pronunciations=bundle_pronunciations,
            user_id=context.user_id,
            guild_id=context.guild_id,
            recreate_missing_cards=recreate_missing_cards,
        )


def upsert_definition_lookup_for_request(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    preview: SelectiveAddPreview,
    *,
    bundle_pronunciations: Mapping[int, str],
    recreate_missing_cards: bool = False,
) -> UpsertSummary:
    if context.user_id is None:
        raise ValueError("Cannot add cards without a Discord user id.")
    _require_pinned_preview(context, preview)
    with container({DiscordRequestContext: context}) as request_container:
        policy = request_container.get(AnkiAccessPolicy)
        profile = request_container.get(StudyProfile)
        policy.ensure_can_write(context=context, profile=profile)
        _require_current_preview_profile(preview, profile)
        _require_preview_binding(request_container, context, preview)
        workflow = request_container.get(SenseSplitCardWorkflow)
        return workflow.upsert_definition_lookup(
            preview,
            bundle_pronunciations=bundle_pronunciations,
            user_id=context.user_id,
            guild_id=context.guild_id,
            recreate_missing_cards=recreate_missing_cards,
        )


def upsert_split_for_request(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    preview: SelectiveAddPreview,
    selected_examples: dict[str, SelectiveExampleCandidate],
    definition_overrides: dict[str, DefinitionOverride] | None = None,
    sense_pronunciations: Mapping[str, str] | None = None,
    recreate_missing_cards: bool = False,
) -> UpsertSummary:
    if context.user_id is None:
        raise ValueError("Cannot add cards without a Discord user id.")
    _require_pinned_preview(context, preview)
    with container({DiscordRequestContext: context}) as request_container:
        policy = request_container.get(AnkiAccessPolicy)
        profile = request_container.get(StudyProfile)
        policy.ensure_can_write(context=context, profile=profile)
        _require_current_preview_profile(preview, profile)
        _require_preview_binding(request_container, context, preview)
        workflow = request_container.get(SenseSplitCardWorkflow)
        return workflow.upsert_split_selection(
            preview,
            selected_examples,
            user_id=context.user_id,
            guild_id=context.guild_id,
            definition_overrides=definition_overrides,
            sense_pronunciations=sense_pronunciations,
            recreate_missing_cards=recreate_missing_cards,
        )


def upsert_auto_split_for_request(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    preview: SelectiveAddPreview,
    selected_examples: dict[str, SelectiveExampleCandidate],
    dispositions: tuple[AutoSplitSenseDispositionEntry, ...],
    sense_pronunciations: Mapping[str, str],
) -> UpsertSummary:
    """Authorize one explicitly confirmed Auto-Split family mutation."""

    if context.user_id is None:
        raise ValueError("Cannot add cards without a Discord user id.")
    _require_pinned_preview(context, preview)
    with container({DiscordRequestContext: context}) as request_container:
        policy = request_container.get(AnkiAccessPolicy)
        profile = request_container.get(StudyProfile)
        policy.ensure_can_write(context=context, profile=profile)
        _require_current_preview_profile(preview, profile)
        _require_preview_binding(request_container, context, preview)
        workflow = request_container.get(SenseSplitCardWorkflow)
        return workflow.upsert_auto_split_selection(
            preview,
            selected_examples,
            dispositions=dispositions,
            user_id=context.user_id,
            guild_id=context.guild_id,
            sense_pronunciations=sense_pronunciations,
        )


def context_for_interaction(
    context: DiscordRequestContext,
    interaction: discord.Interaction,
) -> DiscordRequestContext:
    user_id = getattr(getattr(interaction, "user", None), "id", None)
    return DiscordRequestContext(
        user_id=int(user_id) if user_id is not None else context.user_id,
        guild_id=context.guild_id,
        channel_id=context.channel_id,
        profile_id=context.profile_id,
        request_id=str(getattr(interaction, "id", "") or "") or context.request_id,
        operation_name="selective_add_interaction",
        admission_progress=context.admission_progress,
        admission_wait_enabled=context.admission_wait_enabled,
    )


def _require_pinned_preview(
    context: DiscordRequestContext,
    preview: SelectiveAddPreview,
) -> None:
    """Reject callbacks that drift from the profile that owned the preview."""

    profile_id = preview.profile_id.strip()
    if not profile_id:
        raise ValueError("selective-add preview is missing its study profile")
    if context.profile_id != profile_id:
        raise PermissionError(
            "selective-add preview belongs to another study profile; start a new preview"
        )


def _require_preview_binding(
    request_container: DiscordRequestContainer, context: DiscordRequestContext,
    preview: SelectiveAddPreview,
) -> None:
    policy = request_container.get(AnkiAccessPolicy)
    profile = request_container.get(StudyProfile)
    if preview.anki_account_binding != policy.preview_binding(context=context, profile=profile):
        raise PermissionError("The Anki account changed after this preview; start a new preview")


def _require_current_preview_profile(
    preview: SelectiveAddPreview,
    profile: StudyProfile,
) -> None:
    """Reject a pinned target whose template or language changed mid-session."""

    if (
        preview.profile_id != profile.profile_id
        or preview.language_pack_id != profile.language_pack_id
        or preview.card_template_id != profile.card_template_id
    ):
        raise PermissionError(
            "the study profile changed after this preview; start a new preview"
        )
