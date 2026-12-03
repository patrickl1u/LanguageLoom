"""Test composition for Discord callbacks that reopen request scopes."""

from __future__ import annotations
from tests.helpers.translation import translation_languages
from anki_builder_app.content.translation import TranslationLanguageRegistry

from typing import Self
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.interfaces.discord.workflows.example_translations import ExampleTranslations
from anki_builder_app.interfaces.discord.workflows.selective_add.card_status import SelectivePreviewTasks
from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.discord.edit_sessions.image_uploads import ImageUploadSessions
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)

import asyncio
from types import SimpleNamespace

from anki_builder_app.concurrency.execution import MutationExecutor, ProviderExecutor
from anki_builder_app.concurrency.lookup import LookupExecutor


class CallbackTestContainer:
    """Resolve declared test doubles in both APP and request scopes."""

    def __init__(self, dependencies: dict[type, object]) -> None:
        self.dependencies = {
            ImageUploadSessions: ImageUploadSessions(),
            StudyProfile: StudyProfile("profile-test", "Test", "primary", "Test", "Test"),
            ExampleTranslations: ExampleTranslations(None, InlineWorkExecutor(), source_language="ZH", target_language="en-US"),
            SelectivePreviewTasks: SelectivePreviewTasks(),
            **dependencies,
        }
        self.contexts: list[DiscordRequestContext] = []

    def __call__(
        self,
        context: dict[type, object],
    ) -> CallbackTestContainer:
        request_context = context[DiscordRequestContext]
        if not isinstance(request_context, DiscordRequestContext):
            raise TypeError("DiscordRequestContext is required")
        self.contexts.append(request_context)
        return self

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: object,
        exc: object,
        traceback: object,
    ) -> None:
        return None

    def get(self, dependency: type) -> object:
        if dependency in self.dependencies:
            return self.dependencies[dependency]
        if dependency in {MutationExecutor, ProviderExecutor, LookupExecutor}:
            return InlineWorkExecutor()
        if dependency is TranslationLanguageRegistry:
            return translation_languages()
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        return self.dependencies[dependency]


class InlineWorkExecutor:
    """Exercise a lane boundary while preserving patched ``to_thread`` tests."""

    async def run(self, user_id, function, /, *args, **kwargs):
        del user_id
        return await asyncio.to_thread(function, *args, **kwargs)

    async def aclose(self) -> None:
        return None


def callback_scope(
    dependencies: dict[type, object],
    *,
    user_id: int = 123,
    guild_id: int | None = 456,
    channel_id: int | None = 789,
    profile_id: str = "profile-test",
) -> DiscordEditCallbackScope:
    """Return a callback scope backed by explicit dependency mappings."""

    return DiscordEditCallbackScope(
        container=CallbackTestContainer(dependencies),
        context=DiscordRequestContext(
            user_id=user_id,
            guild_id=guild_id,
            channel_id=channel_id,
            profile_id=profile_id,
        ),
    )


class FakeDiscordResponse:
    """Record response calls made by Discord UI callbacks."""

    def __init__(self) -> None:
        self.sent_messages: list[dict[str, object]] = []
        self.defers: list[dict[str, object]] = []
        self.modals: list[object] = []
        self.edits: list[dict[str, object]] = []

    async def send_message(self, content: str = "", **kwargs) -> None:
        self.sent_messages.append({"content": content, **kwargs})

    async def defer(self, **kwargs) -> None:
        self.defers.append(dict(kwargs))

    async def send_modal(self, modal) -> None:
        self.modals.append(modal)

    async def edit_message(self, *args, **kwargs) -> None:
        if args:
            kwargs["args"] = args
        self.edits.append(dict(kwargs))


class FakeDiscordFollowupMessage:
    """Editable message returned by fake interaction followups."""

    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload
        self.edits: list[dict[str, object]] = []

    async def edit(self, *args, **kwargs) -> None:
        if args:
            kwargs["args"] = args
        self.edits.append(dict(kwargs))
        self.payload.update(kwargs)
        _close_discord_payload_files(kwargs)


def _close_discord_payload_files(payload: dict[str, object]) -> None:
    files = []
    if payload.get("file") is not None:
        files.append(payload["file"])
    files.extend(payload.get("files") or [])
    files.extend(payload.get("attachments") or [])
    for file in files:
        close = getattr(file, "close", None)
        if close:
            close()
        fp = getattr(file, "fp", None)
        if fp is not None and not getattr(fp, "closed", True):
            fp.close()


class FakeDiscordFollowup:
    """Record followup calls made by Discord UI callbacks."""

    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []

    async def send(self, content: str = "", **kwargs):
        payload = {"content": content, **kwargs}
        self.sent.append(payload)
        _close_discord_payload_files(payload)
        return FakeDiscordFollowupMessage(payload)


class FakeDiscordMessage:
    """Minimal editable Discord message fake."""

    def __init__(
        self, *, message_id: int = 10, raise_edit: Exception | None = None
    ) -> None:
        self.id = message_id
        self.raise_edit = raise_edit
        self.edits: list[dict[str, object]] = []

    async def edit(self, *args, **kwargs) -> None:
        if self.raise_edit:
            raise self.raise_edit
        if args:
            kwargs["args"] = args
        self.edits.append(dict(kwargs))
        _close_discord_payload_files(kwargs)


class FakeDiscordClient:
    def __init__(self, message=None, *, exc: Exception | None = None) -> None:
        self.message = message
        self.exc = exc
        self.calls: list[dict[str, object]] = []

    async def wait_for(self, event: str, *, check, timeout: float):
        self.calls.append({"event": event, "timeout": timeout})
        if self.exc:
            raise self.exc
        if self.message is None or not check(self.message):
            raise asyncio.TimeoutError()
        return self.message


class FakeDiscordInteraction:
    """Minimal interaction fake for view and modal callback tests."""

    def __init__(
        self,
        *,
        user_id: int = 123,
        guild_id: int | None = 456,
        message: FakeDiscordMessage | None = None,
        channel_id: int | None = 789,
        client: FakeDiscordClient | None = None,
    ) -> None:
        self.user = SimpleNamespace(id=user_id)
        self.id = 1006
        self.guild_id = guild_id
        self.message = message or FakeDiscordMessage()
        self.response = FakeDiscordResponse()
        self.followup = FakeDiscordFollowup()
        self.channel = (
            SimpleNamespace(id=channel_id) if channel_id is not None else None
        )
        self.client = client or FakeDiscordClient()
        self._original_response = self.message

    async def original_response(self):
        return self._original_response

    async def edit_original_response(self, **kwargs):
        await self.message.edit(**kwargs)
