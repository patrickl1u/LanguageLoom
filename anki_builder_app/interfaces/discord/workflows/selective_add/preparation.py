"""Initial selective-add request preparation and delivery."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import display_for_request

import asyncio
import logging
import discord

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.candidate_helpers import parse_term_batch, parse_terms
from anki_builder_app.concurrency.lookup import LookupExecutor
from anki_builder_app.interfaces.anki_write_errors import write_failure_message
from anki_builder_app.interfaces.discord.workflows.anki_write import complete_write
from anki_builder_app.deck_content.workflows.selective_add_models import (
    DictionaryMatchConfirmation,
    SelectiveAddPreview as _SelectiveAddPreview,
)
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordSend,
    send_discord_payload,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.preview import (
    dictionary_match_confirmation_payload,
)
from .requests import (
    prepare_selective_add_preview_for_request,
)

from .confirmation import DictionaryMatchConfirmationView
from .preview import SelectiveAddPreviewView
from .session import create_selective_add_session
from .card_status import start_card_status_batch
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionNotFound, SelectiveAddRefreshInProgressError, SelectiveAddSaveInProgressError,
)

LOGGER = logging.getLogger(__name__)


async def send_selective_add_preview(
    send: DiscordSend,
    *,
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    raw_terms: str,
) -> bool:
    """Send a selective-add preview when the input is a single term."""

    if len(parse_terms(raw_terms)) != 1:
        return False
    preparation = await container.get(LookupExecutor).run(
        context.user_id,
        prepare_selective_add_preview_for_request,
        container,
        context,
        raw_terms,
    )
    await send_selective_add_preparation(
        send,
        container=container,
        context=context,
        preparation=preparation,
    )
    return True


async def send_selective_add_previews(
    send: DiscordSend,
    *,
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    raw_terms: str,
    max_terms: int,
) -> int:
    """Send one owner-scoped preview per validated input line."""

    terms = parse_term_batch(raw_terms, max_terms)
    executor = container.get(LookupExecutor)

    async def prepare(term: str) -> tuple[str, _SelectiveAddPreview | DictionaryMatchConfirmation | Exception]:
        try:
            result = await executor.run(
                context.user_id, prepare_selective_add_preview_for_request,
                container, context, term,
            )
            return term, result
        except Exception as error:
            return term, error

    jobs = [asyncio.create_task(prepare(term)) for term in terms]
    views: list[SelectiveAddPreviewView] = []
    delivered = 0
    try:
        for finished in asyncio.as_completed(jobs):
            term, preparation = await finished
            try:
                if isinstance(preparation, Exception):
                    LOGGER.info("Dictionary preview unavailable failure_type=%s", type(preparation).__name__)
                    await send(
                        "Preview unavailable for " + discord.utils.escape_mentions(term)
                        + ": " + write_failure_message(preparation)
                    )
                    continue
                view = await send_selective_add_preparation(
                    send, container=container, context=context, preparation=preparation,
                    automatic_card_status=False,
                )
            except Exception as error:
                LOGGER.warning("Dictionary preview delivery failed failure_type=%s", type(error).__name__)
                continue
            if view is not None:
                views.append(view)
            delivered += 1
        start_card_status_batch(view.card_status for view in views)
        return delivered
    finally:
        for job in jobs:
            if not job.done():
                job.cancel()
        await complete_write(asyncio.gather(*jobs, return_exceptions=True))


async def send_selective_add_preparation(
    send: DiscordSend,
    *,
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    preparation: _SelectiveAddPreview | DictionaryMatchConfirmation,
    automatic_card_status: bool = True,
) -> SelectiveAddPreviewView | None:
    """Render the appropriate first interaction for one preparation."""

    display = display_for_request(container, context)
    if isinstance(preparation, DictionaryMatchConfirmation):
        await send_discord_payload(
            send,
            dictionary_match_confirmation_payload(preparation), display=display,
            view=DictionaryMatchConfirmationView(
                container,
                context,
                preparation,
            ),
        )
        return None
    session_id, sessions = create_selective_add_session(
        container,
        context,
        preparation,
    )
    view = SelectiveAddPreviewView(
        session_id, sessions=sessions, container=container, context=context,
        automatic_card_status=automatic_card_status,
    )
    try:
        await send_discord_payload(send, view.current_payload(), display=display, view=view)
    except BaseException:
        view.stop()
        try:
            sessions.discard(session_id)
        except (EditSessionNotFound, SelectiveAddRefreshInProgressError, SelectiveAddSaveInProgressError):
            # A lost delivery response must not discard a user operation that
            # already claimed the delivered message, or mask the source error.
            pass
        raise
    return view
