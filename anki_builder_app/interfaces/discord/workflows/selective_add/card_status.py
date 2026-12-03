"""Owned asynchronous local-card reads and revision-safe preview publication."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import display_for_request

import asyncio
from collections.abc import Coroutine, Iterable
from dataclasses import replace
import logging
from time import monotonic
from typing import Any

from anki_builder_app.concurrency.lookup import LookupExecutor
from anki_builder_app.deck_content.workflows.selective_add_models import SelectiveAddPreview, SelectiveCardStatus
from anki_builder_app.deck_content.workflows.selective_add_preview import PreparedSelectiveCardState
from anki_builder_app.interfaces.discord.edit_sessions.models import EditSessionNotFound, SelectiveAddSelectionNotCurrentError
from anki_builder_app.interfaces.discord.presentation import DiscordSend, edit_discord_payload
from anki_builder_app.interfaces.discord.workflows.anki_write import complete_write
from .requests import capture_card_states_for_request, prepare_card_state_capture_for_request

from .view_ports import SelectivePreviewView

LOGGER = logging.getLogger(__name__)


class SelectivePreviewTasks:
    """Application ownership of status and suggestion tasks until work settles."""

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[None]] = set()
        self._closed = False

    def start(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        if self._closed:
            work.close()
            raise RuntimeError("Preview status service is closed")
        task = asyncio.create_task(work, name="selective-preview-card-status")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def aclose(self) -> None:
        self._closed = True
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class PreviewCardStatus:
    """One view's publication ownership; it never claims the selection lock."""

    def __init__(self, view: SelectivePreviewView, *, automatic: bool) -> None:
        self.view = view
        self.automatic = automatic
        self.edit: DiscordSend | None = None
        self.task: asyncio.Task[None] | None = None
        self.shared = False
        self.accept_updates = True

    def current(self) -> bool:
        try:
            session = self.view.sessions.get(self.view.session_id)
        except EditSessionNotFound:
            return False
        return (
            self.accept_updates and not self.view.is_finished()
            and session.selection_revision == self.view.source_selection_revision
            and session.auto_split_review_revision == self.view.source_review_revision
            and not session.saving and not session.refreshing
            and session.auto_split_review is None
        )

    def after_delivery(self, edit: DiscordSend) -> None:
        self.edit = edit
        if (
            self.automatic and self.task is None and self.current()
            and self.view.preview.card_state_snapshot.status is SelectiveCardStatus.PENDING
        ):
            self.start()

    def start(self) -> None:
        self.task = self.view.container.get(SelectivePreviewTasks).start(
            read_card_statuses((self,))
        )

    def stop(self) -> None:
        if not self.accept_updates:
            return
        self.accept_updates = False
        if self.task and not self.shared and self.task is not asyncio.current_task():
            self.task.cancel()

    async def quiesce(self) -> None:
        self.stop()
        # The application owner drains cancelled work independently. Waiting
        # for an HTTP/Anki worker here would block dictionary-only interactions.
        # Only a message publication must settle before replacing this view.
        async with self.view.publication_lock:
            pass

    async def publish(self, preview: SelectiveAddPreview, revision: int) -> None:
        view = self.view
        display = display_for_request(view.container, view.context)
        async with view.publication_lock:
            if not self.current() or self.edit is None:
                return
            if not view.sessions.publish_card_state_read(
                view.session_id, expected_selection_revision=view.source_selection_revision,
                card_state_revision=revision, preview=preview,
            ):
                return
            replacement = view.status_view_factory()
            replacement.publication_lock = view.publication_lock
            sounds = view.sound_suggestions
            if replacement.sound_suggestions is not None:
                replacement.sound_suggestions.stop()
            replacement.sound_suggestions = sounds
            if sounds and sounds.menu:
                view.remove_item(sounds.menu)
                replacement.add_item(sounds.menu)
            payload = replacement.current_payload()
            if sounds:
                payload = sounds.decorate_payload(payload)
            try:
                await complete_write(edit_discord_payload(self.edit, payload, view=replacement, display=display))
            except BaseException:
                if sounds and sounds.menu:
                    replacement.remove_item(sounds.menu)
                    view.add_item(sounds.menu)
                replacement.sound_suggestions = None
                replacement.stop()
                raise
            if sounds:
                sounds.view = replacement
            view.sound_suggestions = None
            # Preparation failures publish from a child of the batch task.
            # Retire this view without cancelling the parent that still owns
            # the other preparations and their cleanup.
            self.accept_updates = False
            view.stop()


def start_card_status_batch(statuses: Iterable[PreviewCardStatus]) -> None:
    groups: dict[tuple[int | None, str | None, str], list[PreviewCardStatus]] = {}
    for status in statuses:
        if status.edit and status.current():
            view = status.view
            key = (view.context.user_id, view.context.profile_id, view.preview.anki_account_binding)
            groups.setdefault(key, []).append(status)
    for group in groups.values():
        task = group[0].view.container.get(SelectivePreviewTasks).start(
            read_card_statuses(tuple(group))
        )
        for status in group:
            status.shared = True
            status.task = task


async def read_card_statuses(statuses: tuple[PreviewCardStatus, ...]) -> None:
    started = monotonic()
    claimed: list[tuple[PreviewCardStatus, int, SelectiveAddPreview]] = []
    captures: list[PreparedSelectiveCardState] = []
    owners: list[tuple[PreviewCardStatus, int, SelectiveAddPreview]] = []

    async def prepare(status: PreviewCardStatus) -> tuple[
        tuple[PreviewCardStatus, int, SelectiveAddPreview], PreparedSelectiveCardState,
    ] | None:
        view = status.view
        if not status.current():
            return None
        try:
            selection, revision = view.sessions.begin_card_state_read(
                view.session_id, expected_selection_revision=view.source_selection_revision,
            )
        except (EditSessionNotFound, SelectiveAddSelectionNotCurrentError):
            return None
        owner = (status, revision, selection.preview)
        claimed.append(owner)
        try:
            capture = await view.container.get(LookupExecutor).run(
                view.context.user_id, prepare_card_state_capture_for_request,
                view.container, view.context, selection,
            )
            return owner, capture
        except Exception as error:
            await unavailable(owner, error)
            return None

    async def deliver(
        owner: tuple[PreviewCardStatus, int, SelectiveAddPreview], preview: SelectiveAddPreview,
    ) -> None:
        status, revision, _ = owner
        try:
            await status.publish(preview, revision)
        except Exception as error:
            LOGGER.warning("Preview card status delivery failed failure_type=%s", type(error).__name__)

    async def unavailable(
        owner: tuple[PreviewCardStatus, int, SelectiveAddPreview], error: Exception,
    ) -> None:
        _, _, preview = owner
        LOGGER.info("Preview card status unavailable failure_type=%s", type(error).__name__)
        await deliver(owner, replace(preview, card_state_snapshot=replace(
            preview.card_state_snapshot, status=SelectiveCardStatus.UNAVAILABLE,
        )))

    try:
        prepared = await complete_write(asyncio.gather(*(prepare(status) for status in statuses)))
        for item in prepared:
            if item is not None:
                owner, capture = item
                if owner[0].current():
                    owners.append(owner)
                    captures.append(capture)
        if not owners:
            return
        first = owners[0][0].view
        context = replace(first.context, admission_wait_enabled=False, admission_progress=None)
        try:
            results = await complete_write(asyncio.to_thread(
                capture_card_states_for_request, first.container, context, tuple(captures),
            ))
        except Exception as error:
            results = tuple(error for _ in captures)
        for owner, result in zip(owners, results, strict=True):
            if isinstance(result, Exception):
                await unavailable(owner, result)
            else:
                await deliver(owner, result)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        LOGGER.warning("Preview card status delivery failed failure_type=%s", type(error).__name__)
    finally:
        for status, revision, _ in claimed:
            try:
                status.view.sessions.cancel_card_state_read(status.view.session_id, card_state_revision=revision)
            except EditSessionNotFound:
                pass
        LOGGER.info("Preview card status finished count=%d elapsed_seconds=%.3f", len(claimed), monotonic() - started)
