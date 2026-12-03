"""Tests for Discord /addcards command helpers."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

import asyncio
from dataclasses import replace
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from anki_builder_app.configuration.runtime import BotConfig, load_app_config
from anki_builder_app.concurrency.execution import MutationExecutor
from anki_builder_app.deck_content.models import GeneratedNoteCandidate, UpsertSummary
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    PreWriteSyncOutcome,
    PreWriteSyncState,
    pending_mutation,
)
from anki_builder_app.composition import DiscordRequestContext, create_app_container
from anki_builder_app.interfaces.discord.commands.addcards import (
    _add_cards,
    _try_send_selective_add_preview,
    register_addcards_command,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER
from anki_builder_app.interfaces.anki_write_errors import AnkiConnectionNotReadyError
from tests.helpers.discord_callbacks import InlineWorkExecutor


class AddCardsCommandTests(unittest.TestCase):
    """Verify /addcards helpers use request-scoped profile services."""

    def test_incomplete_registration_gives_setup_guidance_without_adding(self):
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
        register_addcards_command(bot)
        command = bot.tree.get_command("addcards")
        interaction = SimpleNamespace(
            id=8001, user=SimpleNamespace(id=123), guild_id=456, channel_id=789,
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with (
            patch(
                "anki_builder_app.interfaces.discord.commands.addcards.app_container_for_bot",
                return_value=object(),
            ),
            patch(
                "anki_builder_app.interfaces.discord.commands.addcards._try_send_selective_add_preview",
                new=AsyncMock(side_effect=AnkiConnectionNotReadyError("private")),
            ),
            patch("anki_builder_app.interfaces.discord.commands.addcards._add_cards") as add,
        ):
            asyncio.run(command.callback(interaction, "term"))
        self.assertIn("Check /setup", interaction.followup.send.await_args.args[0])
        add.assert_not_called()

    def test_register_addcards_describes_line_delimited_input(self) -> None:
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())

        register_addcards_command(bot)

        addcards = next(
            command for command in bot.tree.get_commands() if command.name == "addcards"
        )
        self.assertEqual(
            str(addcards._params["terms"].description),
            "One term or phrase per line.",
        )

    def test_add_cards_helper_resolves_selected_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            )
            repository = users.profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="profile-c",
                    display_name="Profile C",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Profile C",
                    model_name="Chinese JSON Vocab+++",
                    owner_user_id=123,
                )
            )
            repository.select_profile_for_user(123, "profile-c")
            user = users.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                "123",
            )
            if user is None:
                raise AssertionError("test profile owner was not persisted")
            account = users.accounts.account_for_user(user.id)
            if account is None:
                raise AssertionError("test profile account was not persisted")
            users.accounts.upsert_account(
                replace(
                    account,
                    registration_status="registered",
                    registration_payload_json='{"syncKey":"test-key"}',
                )
            )
            with patch.dict(
                "os.environ", {"ANKI_BUILDER_RUNTIME_DIR": temp_dir}, clear=False
            ):
                container = create_app_container(
                    load_app_config(
                        bot_config=_config(add_card_required_user_ids=frozenset({123}))
                    )
                )
                try:
                    with patch(
                        "anki_builder_app.deck_content.workflows.add_cards."
                        "build_candidates",
                        return_value=(["測試"], [_candidate()]),
                    ):
                        summary = _add_cards(
                            container, DiscordRequestContext(user_id=123), "測試"
                        )
                finally:
                    container.close()

        self.assertEqual(summary.added, 1)

    def test_add_cards_helper_rejects_user_outside_required_write_users(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="profile-c",
                    display_name="Profile C",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Profile C",
                    model_name="Chinese JSON Vocab+++",
                    owner_user_id=123,
                )
            )
            repository.select_profile_for_user(123, "profile-c")
            with patch.dict(
                "os.environ", {"ANKI_BUILDER_RUNTIME_DIR": temp_dir}, clear=False
            ):
                container = create_app_container(
                    load_app_config(
                        bot_config=_config(add_card_required_user_ids=frozenset({999}))
                    )
                )
                try:
                    with patch(
                        "anki_builder_app.deck_content.workflows.add_cards."
                        "build_candidates",
                        return_value=(["測試"], [_candidate()]),
                    ) as build_candidates:
                        with self.assertRaisesRegex(
                            PermissionError, "not allowed to access Anki"
                        ):
                            _add_cards(
                                container, DiscordRequestContext(user_id=123), "測試"
                            )
                finally:
                    container.close()

        build_candidates.assert_not_called()

    def test_add_cards_helper_requires_user_id(self) -> None:
        with self.assertRaisesRegex(ValueError, "without a Discord user id"):
            _add_cards(object(), DiscordRequestContext(), "測試")

    def test_selective_preview_helper_delegates_to_workflow_entrypoint(self) -> None:
        send = object()
        container = object()
        context = DiscordRequestContext(user_id=123)
        with patch(
            "anki_builder_app.interfaces.discord.commands.addcards.send_selective_add_preview",
            new=AsyncMock(return_value=True),
        ) as selective:
            result = asyncio.run(
                _try_send_selective_add_preview(send, container, context, "測試")
            )

        self.assertTrue(result)
        selective.assert_awaited_once_with(
            send,
            container=container,
            context=context,
            raw_terms="測試",
        )

    def test_committed_add_reports_pending_sync_instead_of_add_failure(self) -> None:
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
        register_addcards_command(bot)
        command = next(
            item for item in bot.tree.get_commands() if item.name == "addcards"
        )
        interaction = SimpleNamespace(
            id=8001,
            user=SimpleNamespace(id=123),
            guild_id=456,
            channel_id=789,
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock(return_value=None)),
        )
        summary = UpsertSummary(
            parsed_terms=["term"],
            total_candidates=1,
            added=1,
            updated=0,
            rejected=0,
            candidates=[],
            messages=["added term"],
            positioning_results=[],
            mutation=pending_mutation(
                MutationIdentity("addcards-8001"),
                pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
            ),
        )
        from tests.helpers.discord_display import DisplayRequest

        class DisplayContainer(SimpleNamespace):
            def __call__(self, context):
                return DisplayRequest()

        container = DisplayContainer(
            get=lambda dependency: (
                InlineWorkExecutor()
                if dependency is MutationExecutor
                else DiscordMessagePresenter()
            )
        )

        with (
            patch(
                "anki_builder_app.interfaces.discord.commands.addcards."
                "app_container_for_bot",
                return_value=container,
            ),
            patch(
                "anki_builder_app.interfaces.discord.commands.addcards."
                "_try_send_selective_add_preview",
                new=AsyncMock(return_value=False),
            ),
            patch(
                "anki_builder_app.interfaces.discord.commands.addcards._add_cards",
                return_value=summary,
            ),
        ):
            asyncio.run(command.callback(interaction, "term"))

        content = interaction.followup.send.await_args.args[0]
        self.assertIn("Saved locally", content)
        self.assertNotIn("Add failed", content)


def _config(
    deck_name: str = "Chinese::Discord Additions",
    *,
    add_card_required_user_ids: frozenset[int] = frozenset(),
) -> BotConfig:
    return BotConfig(
        discord_bot_token="",
        anki_connect_url="http://127.0.0.1:8765",
        anki_connect_timeout_seconds=60.0,
        anki_deck_name=deck_name,
        anki_model_name="Chinese JSON Vocab+++",
        discord_guild_id="",
        max_terms_per_command=25,
        image_map_path="data/images/image_map.json",
        auto_add_channels={"flashcard-adder"},
        auto_translate_channels={"translate"},
        deepl_api_key="",
        anki_dry_run=True,
        add_card_required_user_ids=add_card_required_user_ids,
    )


def _candidate() -> GeneratedNoteCandidate:
    return GeneratedNoteCandidate(
        term="測試",
        note_key="note-key",
        fields={"NoteKey": "note-key", "Traditional": "測試", "AltForms": ""},
        tags=["anki_builder"],
        media=[],
        display_label="測試",
        detail_label="Verb",
    )


if __name__ == "__main__":
    unittest.main()
