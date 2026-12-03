"""Request-scope helpers for Discord edit and rebuild lookup flows."""

from __future__ import annotations

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.deck_content.workflows.note_lookup import EditLookupWorkflow


def find_edit_notes_and_callback_scope(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    term: str,
) -> tuple[list[NoteEditState], DiscordEditCallbackScope]:
    """Find editable notes and retain their profile-scoped callback context."""

    with container({DiscordRequestContext: context}) as request_container:
        workflow = request_container.get(EditLookupWorkflow)
        profile = request_container.get(StudyProfile)
        callback_context = DiscordRequestContext(
            user_id=context.user_id,
            guild_id=context.guild_id,
            channel_id=context.channel_id,
            profile_id=profile.profile_id,
            request_id=context.request_id,
            operation_name=context.operation_name,
        )
        callback_scope = DiscordEditCallbackScope(
            container=container,
            context=callback_context,
        )
        return workflow.find_notes_by_lookup_term(term), callback_scope


def find_edit_notes_by_ids_and_callback_scope(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    note_ids: tuple[int, ...],
) -> tuple[list[NoteEditState], DiscordEditCallbackScope]:
    """Load exact receipt notes and bind callbacks to the resolved profile."""

    with container({DiscordRequestContext: context}) as request_container:
        workflow = request_container.get(EditLookupWorkflow)
        profile = request_container.get(StudyProfile)
        callback_context = DiscordRequestContext(
            user_id=context.user_id,
            guild_id=context.guild_id,
            channel_id=context.channel_id,
            profile_id=profile.profile_id,
            request_id=context.request_id,
            operation_name=context.operation_name,
        )
        callback_scope = DiscordEditCallbackScope(
            container=container,
            context=callback_context,
        )
        return workflow.find_notes_by_ids(note_ids), callback_scope
