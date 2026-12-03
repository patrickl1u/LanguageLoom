"""Content-free Discord presentation for Auto-Split admission progress."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from concurrent.futures import Future

from anki_builder_app.content.auto_split.execution import (
    AutoSplitWorkProgress,
    AutoSplitWorkState,
)


AUTO_SPLIT_UI_TIMEOUT_SECONDS = 220.0


def auto_split_progress_content(progress: object) -> str | None:
    """Map only typed, content-free admission state to user feedback."""

    if not isinstance(progress, AutoSplitWorkProgress):
        return None
    if progress.state is AutoSplitWorkState.QUEUED:
        return (
            f"Auto-Split is queued (position {progress.position}; "
            f"about {progress.estimated_wait_seconds} seconds). Nothing has "
            "been saved yet."
        )
    if progress.state is AutoSplitWorkState.RUNNING:
        return "Generating reviewed split recommendations... Nothing has been saved yet."
    return None


def thread_progress_callback(
    loop: asyncio.AbstractEventLoop,
    edit: Callable[[str], Awaitable[None]],
) -> Callable[[object], None]:
    """Bridge a blocking provider lane to its originating Discord loop."""

    def emit(progress: object) -> None:
        content = auto_split_progress_content(progress)
        if content is None or loop.is_closed():
            return
        async def apply_edit() -> None:
            await edit(content)

        future: Future[None] = asyncio.run_coroutine_threadsafe(
            apply_edit(),
            loop,
        )
        future.add_done_callback(_consume_progress_result)

    return emit


def _consume_progress_result(future: Future[None]) -> None:
    try:
        future.result()
    except Exception:
        # Progress is advisory; the owning interaction still reports its final
        # success or failure through the normal callback path.
        return
