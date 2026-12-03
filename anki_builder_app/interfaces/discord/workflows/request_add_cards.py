"""Request-scope helpers for Discord-triggered add-card flows."""

from __future__ import annotations

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.models import UpsertSummary
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer
from anki_builder_app.interfaces.discord.permissions import AnkiAccessPolicy
from anki_builder_app.deck_content.workflows.add_cards import AddCardsWorkflow
from anki_builder_app.study_profiles.models import StudyProfile


def upsert_cards_for_request(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    terms: str,
) -> UpsertSummary:
    """Run the active profile's add-card workflow for one Discord request."""

    if context.user_id is None:
        raise ValueError("Cannot add cards without a Discord user id.")

    with container({DiscordRequestContext: context}) as request_container:
        policy = request_container.get(AnkiAccessPolicy)
        profile = request_container.get(StudyProfile)
        policy.ensure_can_write(context=context, profile=profile)
        workflow = request_container.get(AddCardsWorkflow)
        return workflow.upsert(
            terms,
            user_id=context.user_id,
            guild_id=context.guild_id,
        )
