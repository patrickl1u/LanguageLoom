"""Bounded batch translation for display-only example glosses."""

from __future__ import annotations

import asyncio
import json
import logging

from anki_builder_app.concurrency.execution import ProviderExecutor
from anki_builder_app.interfaces.discord.edit_sessions.example_translations import (
    ExampleTranslationCache,
)
from anki_builder_app.content.translation.workflow import BatchTranslationProvider

LOGGER = logging.getLogger(__name__)


class ExampleTranslations:
    """Share pending work within a session, without changing corpus candidates."""

    def __init__(
        self,
        translator: BatchTranslationProvider | None,
        executor: ProviderExecutor,
        *,
        source_language: str,
        target_language: str,
        wait_seconds: float = 10,
    ) -> None:
        self.translator = translator
        self.executor = executor
        self.source_language = source_language
        self.target_language = target_language
        self.wait_seconds = wait_seconds
        self.tasks: set[asyncio.Task[None]] = set()

    async def prepare(
        self, cache: ExampleTranslationCache, texts: tuple[str, ...], *, user_id: int
    ) -> None:
        unique = tuple(dict.fromkeys(texts))
        missing = [
            text
            for text in unique
            if text not in cache.english and text not in cache.pending
        ]
        # A view has at most twelve choices. Keep pathological custom text out of
        # the provider request and bound retained state even in a very long session.
        missing = missing[: max(0, 256 - len(cache.english) - len(cache.pending))]
        batches: list[list[str]] = []
        batch_bytes = 0
        for text in missing:
            size = len(json.dumps(text, ensure_ascii=False).encode("utf-8"))
            if self.translator is None or size > 100_000:
                cache.english[text] = ""
                continue
            if (
                not batches
                or len(batches[-1]) >= 50
                or batch_bytes + size > 100_000
            ):
                batches.append([])
                batch_bytes = 0
            batches[-1].append(text)
            batch_bytes += size
        for batch in batches:
            task = asyncio.create_task(self._load(cache, tuple(batch), user_id))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
            for text in batch:
                cache.pending[text] = task
        pending = {cache.pending[text] for text in unique if text in cache.pending}
        if pending:
            # Do not cancel executor work at the UI deadline: sync SDK calls retain
            # their executor permits until completion and later views reuse them.
            await asyncio.wait(pending, timeout=self.wait_seconds)

    async def _load(
        self, cache: ExampleTranslationCache, texts: tuple[str, ...], user_id: int
    ) -> None:
        try:
            assert self.translator is not None
            results = await self.executor.run(
                user_id,
                self.translator.translate_many,
                texts,
                self.target_language,
                source_lang=self.source_language,
            )
            if (
                not isinstance(results, (tuple, list))
                or len(results) != len(texts)
                or any(not isinstance(t, str) for t in results)
            ):
                raise ValueError("Invalid translation batch")
            cache.english.update(zip(texts, (t.strip() for t in results), strict=True))
        except Exception as error:
            LOGGER.warning(
                "Example translations unavailable failure_type=%s", type(error).__name__
            )
            cache.english.update((text, "") for text in texts)
        finally:
            for text in texts:
                cache.pending.pop(text, None)

    async def aclose(self) -> None:
        await asyncio.gather(*tuple(self.tasks), return_exceptions=True)
