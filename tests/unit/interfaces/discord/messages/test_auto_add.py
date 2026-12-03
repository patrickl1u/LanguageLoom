"""Tests for auto-add message routing."""

from __future__ import annotations

import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import ANY, AsyncMock, patch

from anki_builder_app.composition import DiscordRequestContext
from anki_builder_app.discord_routing import DiscordServerRouting
from anki_builder_app.interfaces.discord.permissions import AnkiAccessPolicy
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.users import AnkiAccount
from tests.helpers.canonical_users import canonical_user_adapters
from anki_builder_app.interfaces.discord.messages.auto_add import AutoAddCardsMessageHandler
from anki_builder_app.deck_content.mutation_results import (
    PreWriteSyncBlockedError, PreWriteSyncOutcome, PreWriteSyncState,
)


class FakeChannel:
    id = 789

    def __str__(self) -> str:
        return "flashcards"


class FakeMessage:
    def __init__(self, content: str = "\u6e2c\u8a66") -> None:
        self.content = content
        self.author = type("Author", (), {"id": 123, "bot": False})()
        self.guild = type("Guild", (), {"id": 456})()
        self.channel = FakeChannel()
        self.replies: list[tuple[str, dict]] = []

    async def reply(self, content: str, **kwargs) -> None:
        self.replies.append((content, kwargs))


class FakeRouting:
    def __init__(self, *, guild_id: int = 456, channel_ids: frozenset[int] = frozenset({789})) -> None:
        self.guild_id = guild_id
        self.channel_ids = channel_ids

    def routing_for_guild(self, guild_id: int) -> DiscordServerRouting:
        return DiscordServerRouting(
            guild_id,
            self.channel_ids if guild_id == self.guild_id else frozenset(),
            frozenset(),
        )


class AutoAddCardsMessageHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_interrupted_write_reports_recovery_not_an_ambiguous_add_failure(self):
        message = FakeMessage()
        message.id = 8001
        handler = AutoAddCardsMessageHandler(
            routing=FakeRouting(), container=object(), max_terms_per_message=25,
        )
        error = PreWriteSyncBlockedError(PreWriteSyncOutcome(
            PreWriteSyncState.BLOCKED, error_code="mutation_recovery_required",
            error_text="private-card-content",
        ))
        with (
            patch(
                "anki_builder_app.interfaces.discord.messages.auto_add.send_selective_add_previews",
                new=AsyncMock(side_effect=error),
            ),
            self.assertLogs("anki_builder_app.interfaces.discord.messages.auto_add", "WARNING") as logs,
        ):
            await handler.handle(message)
        self.assertIn("Do not retry", message.replies[0][0])
        self.assertIn("Nothing was saved by this request", message.replies[0][0])
        self.assertIn("reason=pre_write_recovery_required", logs.output[0])
        self.assertIn("correlation=sha256:", logs.output[0])
        self.assertNotIn("private-card-content", str(message.replies) + str(logs.output))

    async def test_multiline_handle_sends_one_review_per_term_without_writing(self) -> None:
        container = object()
        message = FakeMessage("\u30d1\u30f3\u30af\n\u30c9\u30ea\u30f3\u30af")
        handler = AutoAddCardsMessageHandler(
            routing=FakeRouting(),
            container=container,
            max_terms_per_message=25,
        )

        with patch(
            "anki_builder_app.interfaces.discord.messages.auto_add.send_selective_add_previews",
            new=AsyncMock(return_value=2),
        ) as previews:
            handled = await handler.handle(message)

        self.assertTrue(handled)
        previews.assert_awaited_once_with(
            message.reply,
            container=container,
            context=DiscordRequestContext(
                user_id=123,
                guild_id=456,
                channel_id=789,
                operation_name="discord_message",
                admission_wait_enabled=True,
                admission_progress=ANY,
            ),
            raw_terms="\u30d1\u30f3\u30af\n\u30c9\u30ea\u30f3\u30af",
            max_terms=25,
        )
        self.assertEqual(message.replies, [])

    async def test_batch_validation_error_is_reported_without_partial_reviews(self) -> None:
        message = FakeMessage("one\ntwo")
        handler = AutoAddCardsMessageHandler(
            routing=FakeRouting(),
            container=object(),
            max_terms_per_message=1,
        )

        with patch(
            "anki_builder_app.interfaces.discord.messages.auto_add.send_selective_add_previews",
            new=AsyncMock(side_effect=ValueError("too many terms; max per command is 1")),
        ):
            handled = await handler.handle(message)

        self.assertTrue(handled)
        self.assertEqual(
            message.replies,
            [("Preview unavailable: The card operation could not finish. "
              "Review the current result before retrying.", {})],
        )

    async def test_dry_run_does_not_enter_container(self) -> None:
        message = FakeMessage()
        handler = AutoAddCardsMessageHandler(
            routing=FakeRouting(),
            container=object(),
            max_terms_per_message=25,
            dry_run=True,
        )

        with patch(
            "anki_builder_app.interfaces.discord.messages.auto_add.send_selective_add_previews",
            new=AsyncMock(),
        ) as previews:
            handled = await handler.handle(message)

        self.assertTrue(handled)
        previews.assert_not_awaited()
        self.assertEqual(message.replies[0][0], "[DRY RUN] Would add to Anki: `\u6e2c\u8a66`")

    async def test_can_handle_rejects_unconfigured_channel_without_profile_route(self) -> None:
        handler = AutoAddCardsMessageHandler(
            routing=FakeRouting(channel_ids=frozenset()),
            container=object(),
            max_terms_per_message=25,
        )

        self.assertFalse(await handler.can_handle(FakeMessage()))

    async def test_same_named_channel_in_another_guild_is_not_authorized(self) -> None:
        handler = AutoAddCardsMessageHandler(
            routing=FakeRouting(guild_id=999),
            container=object(),
            max_terms_per_message=25,
        )

        self.assertFalse(await handler.can_handle(FakeMessage()))


class AutoAddEligibilityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.users = canonical_user_adapters(Path(directory.name) / "profiles.sqlite3")
        self.accounts = {}
        self.profiles = {}
        for user_id in (123, 124):
            user = self.users.identities.ensure_user_for_identity("discord", str(user_id), "Owner")
            self.accounts[user_id] = self.users.accounts.upsert_account(AnkiAccount(
                account_id=str(user_id), app_user_id=user.id, display_label="Owner",
                anki_runtime_id="primary", anki_profile_name=f"Owner{user_id}",
                registration_status="registered", sync_status="succeeded",
                last_sync_at="", last_sync_error="", registration_payload_json="{}",
                created_at="", updated_at="",
            ))
            self.profiles[user_id] = StudyProfile(
                profile_id=str(user_id), display_name="Owner", anki_runtime_id="primary",
                deck_name="Deck", model_name="Model", owner_user_id=user_id,
            )
        self.policy = AnkiAccessPolicy(self.users.identities, self.users.accounts)

    @contextmanager
    def request(self, context):
        # Fail if eligibility tries to acquire a remote runtime/provider.
        profile = self.profiles[context[DiscordRequestContext].user_id]

        class Scope:
            def get(inner, dependency):
                if dependency is AnkiAccessPolicy:
                    return self.policy
                if dependency is StudyProfile:
                    return profile
                raise AssertionError(f"Eligibility resolved remote dependency: {dependency}")

        yield Scope()

    async def test_connected_users_can_preview_in_enabled_guilds_without_writes(self) -> None:
        for guild_id in (456, 457, 458):
            handler = AutoAddCardsMessageHandler(
                routing=FakeRouting(guild_id=guild_id), container=self.request, max_terms_per_message=25,
            )
            for user_id in (123, 124):
                with self.subTest(guild=guild_id, user=user_id):
                    message = FakeMessage()
                    message.author.id = user_id
                    message.guild.id = guild_id
                    self.assertTrue(await handler.can_handle(message))
                    self.assertEqual(message.replies, [])

    async def test_incomplete_or_inaccessible_accounts_are_silently_skipped(self) -> None:
        handler = AutoAddCardsMessageHandler(
            routing=FakeRouting(), container=self.request, max_terms_per_message=25,
        )
        for status in ("unregistered", "syncing"):
            with self.subTest(status=status):
                self.users.accounts.upsert_account(replace(self.accounts[123], registration_status=status))
                message = FakeMessage()
                self.assertFalse(await handler.can_handle(message))
                self.assertEqual(message.replies, [])
        self.users.accounts.upsert_account(self.accounts[123])
        self.profiles[123] = self.profiles[124]
        self.assertFalse(await handler.can_handle(FakeMessage()))
        del self.profiles[123]
        self.assertFalse(await handler.can_handle(FakeMessage()))


if __name__ == "__main__":
    unittest.main()
