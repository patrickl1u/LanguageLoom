"""Deterministic translator and provider-executor ports for chooser tests."""

import asyncio
from anki_builder_app.interfaces.discord.workflows.example_translations import (
    ExampleTranslations,
)


class Translator:
    def __init__(self, result=None):
        self.calls = []
        self.result = result

    def translate_many(self, texts, target_lang, *, source_lang):
        self.calls.append((texts, source_lang, target_lang))
        if isinstance(self.result, Exception):
            raise self.result
        return (
            self.result
            if self.result is not None
            else tuple(f"English {t}" for t in texts)
        )


class Executor:
    def __init__(self):
        self.users = []

    async def run(self, user, operation, *args, **kwargs):
        self.users.append(user)
        return operation(*args, **kwargs)


class ResultExecutor(Executor):
    """Deterministic provider result without starting a model or application."""

    def __init__(self, result):
        super().__init__()
        self.result = result

    async def run(self, user, operation, *args, **kwargs):
        self.users.append(user)
        return self.result


class HeldExecutor(Executor):
    def __init__(self):
        super().__init__()
        self.started, self.release = asyncio.Event(), asyncio.Event()
        self.cancelled = False

    async def run(self, user, operation, *args, **kwargs):
        self.users.append(user)
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return operation(*args, **kwargs)


def service(translator, executor=None, **kwargs):
    return ExampleTranslations(
        translator,
        executor or Executor(),
        source_language="ZH",
        target_language="en-US",
        **kwargs,
    )
