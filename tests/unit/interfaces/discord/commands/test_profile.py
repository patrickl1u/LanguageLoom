"""Tests for study profile command workflows."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.helpers.audit_events import read_persisted_audit_events

from anki_builder_app.configuration.runtime import BotConfig, load_app_config
from anki_builder_app.composition import DiscordRequestContext, create_app_container
from anki_builder_app.interfaces.discord.commands.profile import (
    _diagnose_profile,
    _list_profiles,
    _profile_choices,
    _select_profile,
    _settings_panel,
    _show_profile,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.deck_content.workflows.selective_add_examples import SelectiveSenseExampleWorkflow
from anki_builder_app.users import AnkiAccount


class StudyProfileCommandTests(unittest.TestCase):
    """Verify the /profile command helper behavior."""

    def test_example_difficulty_changes_only_active_owned_chinese_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            ).profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="mine", display_name="Mine", anki_runtime_id="primary",
                    deck_name="Chinese::Mine", model_name="Chinese JSON Vocab+++",
                    owner_user_id=123, example_difficulty="beginner",
                )
            )
            with patch.dict("os.environ", {"ANKI_BUILDER_RUNTIME_DIR": temp_dir}, clear=False):
                container = create_app_container(load_app_config(bot_config=_config()))
                try:
                    context = DiscordRequestContext(user_id=123, profile_id="mine")
                    with container({DiscordRequestContext: context}) as request:
                        opened_workflow = request.get(SelectiveSenseExampleWorkflow)
                    opened = _settings_panel(container, context)
                    opened["preferences"].save(opened["context"], expected=opened["saved"],
                        voice_id=opened["saved"].voice_id, example_difficulty="advanced", chinese_display="both")
                    shown = _show_profile(
                        container, DiscordRequestContext(user_id=123, profile_id="mine")
                    )
                    with container({DiscordRequestContext: context}) as request:
                        next_workflow = request.get(SelectiveSenseExampleWorkflow)
                    self.assertEqual(opened_workflow.difficulty, "beginner")
                    self.assertEqual(next_workflow.difficulty, "advanced")
                finally:
                    container.close()
            self.assertIn("Example difficulty: Advanced", shown)
            self.assertIn("Chinese display: Both", shown)
            self.assertIn("Example selection and the text saved to Anki stay unchanged.", shown)
            self.assertEqual(repository.profile_by_id("mine").example_difficulty, "advanced")

    def test_show_profile_uses_configured_default_when_no_profile_is_stored(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict("os.environ", {"ANKI_BUILDER_RUNTIME_DIR": temp_dir}, clear=False):
                canonical_user_adapters(
                    Path(temp_dir) / "profiles.sqlite3"
                )
                container = create_app_container(
                    load_app_config(bot_config=_config(deck_name="Chinese::Default"))
                )
                try:
                    message = _show_profile(container, DiscordRequestContext(user_id=123))
                finally:
                    container.close()

        self.assertIn("Active study profile:", message)
        self.assertIn("ID: `default-chinese`", message)
        self.assertIn("Write deck: Chinese::Default", message)
        self.assertIn("Lookup deck: Chinese::Default", message)

    def test_list_profiles_includes_default_and_marks_active(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="extra",
                    display_name="Extra",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Extra",
                    model_name="Chinese JSON Vocab+++",
                )
            )
            with patch.dict("os.environ", {"ANKI_BUILDER_RUNTIME_DIR": temp_dir}, clear=False):
                container = create_app_container(
                    load_app_config(bot_config=_config(deck_name="Chinese::Default"))
                )
                try:
                    message = _list_profiles(container, DiscordRequestContext(user_id=123))
                finally:
                    container.close()

        self.assertIn("Study profiles:", message)
        self.assertIn("Your personal targets:", message)
        self.assertIn("Anki is not connected. Run `/setup`", message)
        self.assertIn("Shared defaults:", message)
        self.assertIn("* `default-chinese`", message)
        self.assertIn("- `extra`", message)

    def test_list_profiles_hides_profiles_outside_user_scope(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="mine",
                    display_name="Mine",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Mine",
                    model_name="Chinese JSON Vocab+++",
                    owner_user_id=123,
                )
            )
            repository.upsert_profile(
                StudyProfile(
                    profile_id="other-user",
                    display_name="Other User",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Other",
                    model_name="Chinese JSON Vocab+++",
                    owner_user_id=999,
                )
            )
            with patch.dict("os.environ", {"ANKI_BUILDER_RUNTIME_DIR": temp_dir}, clear=False):
                container = create_app_container(
                    load_app_config(bot_config=_config(deck_name="Chinese::Default"))
                )
                try:
                    message = _list_profiles(container, DiscordRequestContext(user_id=123))
                finally:
                    container.close()

        self.assertIn("* `mine`", message)
        self.assertLess(message.index("* `mine`"), message.index("Shared defaults:"))
        self.assertNotIn("other-user", message)

    def test_list_profiles_explains_personal_account_without_target(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            adapters = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            )
            app_user = adapters.identities.ensure_user_for_identity(
                "discord",
                "123",
                "Actor",
            )
            adapters.accounts.upsert_account(_account(app_user.id))
            with patch.dict(
                "os.environ",
                {"ANKI_BUILDER_RUNTIME_DIR": temp_dir},
                clear=False,
            ):
                container = create_app_container(
                    load_app_config(bot_config=_config())
                )
                try:
                    message = _list_profiles(
                        container,
                        DiscordRequestContext(user_id=123),
                    )
                finally:
                    container.close()

        self.assertIn("Anki is connected", message)
        self.assertIn("no personal study target", message)
        self.assertIn("`/setup`", message)

    def test_list_profiles_explains_identity_without_personal_account(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            adapters = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            )
            adapters.identities.ensure_user_for_identity(
                "discord",
                "123",
                "Actor",
            )
            with patch.dict(
                "os.environ",
                {"ANKI_BUILDER_RUNTIME_DIR": temp_dir},
                clear=False,
            ):
                container = create_app_container(
                    load_app_config(bot_config=_config())
                )
                try:
                    message = _list_profiles(
                        container,
                        DiscordRequestContext(user_id=123),
                    )
                finally:
                    container.close()

        self.assertIn("No personal Anki account exists", message)
        self.assertIn("`/setup`", message)

    def test_list_profiles_explains_incomplete_personal_account_states(self) -> None:
        cases = (
            (
                "unregistered",
                "idle",
                "Your Anki setup is incomplete",
            ),
            (
                "syncing",
                "pending",
                "Your Anki collection is still syncing",
            ),
            (
                "syncing",
                "failed",
                "Your Anki setup did not finish syncing",
            ),
            (
                "maintenance",
                "maintenance:recovery",
                "Your Anki account is under maintenance",
            ),
        )
        for registration_status, sync_status, expected in cases:
            with self.subTest(
                registration_status=registration_status,
                sync_status=sync_status,
            ), tempfile.TemporaryDirectory() as temp_dir:
                adapters = canonical_user_adapters(
                    Path(temp_dir) / "profiles.sqlite3"
                )
                app_user = adapters.identities.ensure_user_for_identity(
                    "discord",
                    "123",
                    "Actor",
                )
                adapters.accounts.upsert_account(
                    _account(
                        app_user.id,
                        registration_status=registration_status,
                        sync_status=sync_status,
                    )
                )
                with patch.dict(
                    "os.environ",
                    {"ANKI_BUILDER_RUNTIME_DIR": temp_dir},
                    clear=False,
                ):
                    container = create_app_container(
                        load_app_config(bot_config=_config())
                    )
                    try:
                        message = _list_profiles(
                            container,
                            DiscordRequestContext(user_id=123),
                        )
                    finally:
                        container.close()

            self.assertIn(expected, message)

    def test_select_profile_persists_user_choice_for_later_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="target",
                    display_name="Target",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Target",
                    model_name="Chinese JSON Vocab+++",
                )
            )
            with patch.dict("os.environ", {"ANKI_BUILDER_RUNTIME_DIR": temp_dir}, clear=False):
                container = create_app_container(load_app_config(bot_config=_config()))
                try:
                    selected = _select_profile(
                        container,
                        DiscordRequestContext(user_id=123),
                        "target",
                    )
                    active = _show_profile(container, DiscordRequestContext(user_id=123))
                finally:
                    container.close()
            events = read_persisted_audit_events(
                Path(temp_dir) / "profiles.sqlite3",
                event_type="study_profile.selected",
            )

        self.assertIn("Selected study profile:", selected)
        self.assertIn("ID: `target`", selected)
        self.assertIn("ID: `target`", active)
        self.assertIn("Write deck: Chinese::Target", active)
        self.assertIn("Lookup deck: Chinese::Target", active)
        self.assertEqual(events[-1].event_type, "study_profile.selected")
        self.assertEqual(events[-1].profile_id, "target")
        self.assertEqual(events[-1].actor_user_id, 123)
        self.assertEqual(
            events[-1].details["previous_profile_id"],
            "default-chinese",
        )
        self.assertFalse(events[-1].details["profile_materialized"])

    def test_profile_choices_autocomplete_available_profiles_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="user-ja",
                    display_name="Japanese",
                    anki_runtime_id="primary",
                    deck_name="Japanese",
                    model_name="Japanese JSON Vocab",
                    source_language="en",
                    target_language="ja",
                    language_pack_id="japanese",
                    card_template_id="japanese-vocab-v1",
                    owner_user_id=123,
                )
            )
            repository.upsert_profile(
                StudyProfile(
                    profile_id="other-user",
                    display_name="Other User",
                    anki_runtime_id="primary",
                    deck_name="Other",
                    model_name="Japanese JSON Vocab",
                    owner_user_id=999,
                )
            )
            with patch.dict("os.environ", {"ANKI_BUILDER_RUNTIME_DIR": temp_dir}, clear=False):
                container = create_app_container(load_app_config(bot_config=_config()))
                try:
                    choices = _profile_choices(container, DiscordRequestContext(user_id=123), "japanese")
                finally:
                    container.close()

        values = {choice.value for choice in choices}
        self.assertIn("user-ja", values)
        self.assertNotIn("other-user", values)
        self.assertTrue(any("Japanese" in choice.name for choice in choices))

    def test_diagnose_reports_active_and_language_profile_routes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="user-ja",
                    display_name="Japanese",
                    anki_runtime_id="primary",
                    deck_name="Japanese",
                    model_name="Japanese JSON Vocab",
                    source_language="en",
                    target_language="ja",
                    language_pack_id="japanese",
                    card_template_id="japanese-vocab-v1",
                    owner_user_id=123,
                )
            )
            repository.select_profile_for_user(123, "user-ja")
            with patch.dict("os.environ", {"ANKI_BUILDER_RUNTIME_DIR": temp_dir}, clear=False):
                container = create_app_container(
                    load_app_config(bot_config=_config(deck_name="Chinese::Default"))
                )
                try:
                    ja_message = _diagnose_profile(
                        container,
                        DiscordRequestContext(user_id=123, guild_id=456, channel_id=789),
                        "ja",
                    )
                    with self.assertRaisesRegex(
                        LookupError, "No Chinese study profile.* /setup",
                    ):
                        _diagnose_profile(
                            container,
                            DiscordRequestContext(user_id=123, guild_id=456, channel_id=789),
                            "zh",
                        )
                finally:
                    container.close()

        self.assertIn("Route: ja translation Add-to-Anki profile", ja_message)
        self.assertIn("Request user: 123", ja_message)
        self.assertIn("Dry run: true", ja_message)
        self.assertIn("Selected profile: `user-ja`", ja_message)
        self.assertIn("ID: `user-ja`", ja_message)
        self.assertIn("Anki runtime: primary", ja_message)

    def test_select_profile_rejects_profile_owned_by_another_user(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="other-user",
                    display_name="Other User",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Other",
                    model_name="Chinese JSON Vocab+++",
                    owner_user_id=999,
                )
            )
            with patch.dict("os.environ", {"ANKI_BUILDER_RUNTIME_DIR": temp_dir}, clear=False):
                container = create_app_container(load_app_config(bot_config=_config()))
                try:
                    with self.assertRaisesRegex(PermissionError, "not available"):
                        _select_profile(
                            container,
                            DiscordRequestContext(user_id=123),
                            "other-user",
                        )
                    selected = repository.selected_profile_for_user(123)
                finally:
                    container.close()

        self.assertIsNone(selected)

    def test_select_default_profile_requires_explicit_target_creation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="user-ja",
                    display_name="Japanese",
                    anki_runtime_id="primary",
                    deck_name="Japanese",
                    model_name="Japanese JSON Vocab",
                    source_language="en",
                    target_language="ja",
                    language_pack_id="japanese",
                    card_template_id="japanese-vocab-v1",
                    owner_user_id=123,
                )
            )
            repository.select_profile_for_user(123, "user-ja")
            with patch.dict("os.environ", {"ANKI_BUILDER_RUNTIME_DIR": temp_dir}, clear=False):
                container = create_app_container(
                    load_app_config(bot_config=_config(deck_name="Chinese::Default"))
                )
                try:
                    with self.assertRaisesRegex(
                        LookupError,
                        "Create the configured Chinese study target",
                    ):
                        _select_profile(
                            container,
                            DiscordRequestContext(user_id=123),
                            "default-chinese",
                        )
                    repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
                    stored = repository.profile_by_id("default-chinese")
                    selected = repository.selected_profile_for_user(123)
                    active = _show_profile(container, DiscordRequestContext(user_id=123))
                finally:
                    container.close()
            events = read_persisted_audit_events(
                Path(temp_dir) / "profiles.sqlite3",
                event_type="study_profile.selected",
            )

        self.assertIn("ID: `user-ja`", active)
        self.assertIsNone(stored)
        self.assertIsNotNone(selected)
        self.assertEqual(selected.profile_id, "user-ja")
        self.assertEqual(events, ())

    def test_show_profile_includes_separate_lookup_deck(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict("os.environ", {"ANKI_BUILDER_RUNTIME_DIR": temp_dir}, clear=False):
                canonical_user_adapters(
                    Path(temp_dir) / "profiles.sqlite3"
                )
                container = create_app_container(
                    load_app_config(
                        bot_config=_config(
                            deck_name="Chinese::Custom",
                            lookup_deck_name="Chinese",
                        )
                    )
                )
                try:
                    message = _show_profile(container, DiscordRequestContext(user_id=123))
                finally:
                    container.close()

        self.assertIn("Write deck: Chinese::Custom", message)
        self.assertIn("Lookup deck: Chinese", message)

def _config(
    deck_name: str = "Chinese",
    lookup_deck_name: str = "",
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
        anki_lookup_deck_name=lookup_deck_name,
    )


def _account(
    app_user_id: int,
    *,
    registration_status: str = "registered",
    sync_status: str = "succeeded",
) -> AnkiAccount:
    return AnkiAccount(
        account_id=f"account-{app_user_id}",
        app_user_id=app_user_id,
        display_label="Personal Anki",
        anki_runtime_id="primary",
        anki_profile_name=f"AnkiBuilderUser-{app_user_id}",
        registration_status=registration_status,
        sync_status=sync_status,
        last_sync_at="",
        last_sync_error="",
        registration_payload_json="{}",
        created_at="",
        updated_at="",
    )


if __name__ == "__main__":
    unittest.main()
