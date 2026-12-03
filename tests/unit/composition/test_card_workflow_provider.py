"""Tests for card workflow dependency composition."""

from __future__ import annotations

import unittest
from unittest.mock import Mock
from dataclasses import replace
from types import SimpleNamespace

from anki_builder_app.composition.card_workflow_provider import CardWorkflowProvider
from anki_builder_app.composition.context import (
    AnkiRequestOperationIdentity,
    DiscordRequestContext,
)
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.deck_content.mutation_results import MutationIdentity
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.browse_notes import BrowseNotesWorkflow
from anki_builder_app.deck_content.workflows.add_card_undo import AddCardUndoWorkflow
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.examples import (
    ExamplePickerSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import (
    SelectiveAddSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.sentence_audio import (
    SentenceAudioSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.store import EditSessionStore
from anki_builder_app.interfaces.discord.edit_sessions.word_audio import (
    WordAudioSessionService,
)
from anki_builder_app.study_profiles.models import StudyProfile
from tests.helpers.language_packs import chinese_language_pack_with_entries, zhou_rows
from tests.helpers.selective_workflows import _workflow as selective_workflows


class CardWorkflowProviderTests(unittest.TestCase):
    """Verify workflow policies and storage receive explicit request inputs."""

    def test_only_chinese_beginner_selector_receives_beginner_difficulty(self):
        from anki_builder_app.composition.content_provider import ContentProvider
        from anki_builder_app.content.examples.beginner import ChineseBeginnerExampleRanker
        from anki_builder_app.deck_content.positioning import FrequencyLookupResult

        language = chinese_language_pack_with_entries(zhou_rows())
        corpus = Mock()
        corpus.frequencies.return_value = FrequencyLookupResult({}, "unavailable")
        content = ContentProvider()
        ranker = content.chinese_beginner_ranker(corpus, language, content.beginner_example_policy())
        self.assertIsInstance(ranker, ChineseBeginnerExampleRanker)
        self.assertEqual(ranker.normalize_text("學習"), "学习")
        fixture = selective_workflows(language_pack=language)
        for pack, difficulty, expected in (("chinese", "beginner", "beginner"),
                                           ("chinese", "advanced", "advanced"),
                                           ("japanese", "advanced", "advanced")):
            workflow = CardWorkflowProvider().selective_sense_example_workflow(
                replace(fixture.profile, language_pack_id=pack, example_difficulty=difficulty),
                ranker, fixture.examples.beginner_forms, language, corpus, Mock(), Mock(), Mock(), Mock(), load_app_config(values={}),
            )
            self.assertEqual(workflow.difficulty, expected)
            self.assertIs(workflow.beginner_ranker, ranker)

    def test_preview_captures_its_own_profiles_example_difficulty(self) -> None:
        fixture = selective_workflows(
            language_pack=chinese_language_pack_with_entries(zhou_rows()),
        )
        previews = []
        for difficulty in ("beginner", "advanced"):
            with self.subTest(difficulty=difficulty):
                workflow = CardWorkflowProvider().selective_sense_preview_workflow(
                    profile=replace(fixture.profile, example_difficulty=difficulty),
                    repository_sessions=fixture.repository_sessions,
                    card_template=fixture.preview.card_template,
                    language_pack=fixture.preview.language_pack,
                    definition_lookup_provider=fixture.preview.definition_lookup_provider,
                )
                previews.append(workflow.build_preview("粥"))
        self.assertEqual(
            [preview.example_difficulty for preview in previews],
            ["beginner", "advanced"],
        )

    def test_policy_audit_and_frequency_dependencies_use_configured_inputs(self) -> None:
        config = load_app_config(
            values={
                "ANKI_BUILDER_DATA_DIR": "/configured/data",
                "ADD_CARD_REQUIRED_USER_IDS": "12,34",
            }
        )
        profile = StudyProfile(
            profile_id="profile-test",
            display_name="Profile Test",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
            owner_user_id=12,
        )
        context = DiscordRequestContext(
            user_id=12,
            guild_id=56,
            channel_id=78,
        )
        provider = CardWorkflowProvider()

        identities = SimpleNamespace(user_for_identity=lambda *args: SimpleNamespace(id=1))
        accounts = SimpleNamespace(account_for_user=lambda user_id: SimpleNamespace(
            registration_status="registered", sync_status="succeeded"
        ))
        policy = provider.anki_access_policy(config.bot, identities, accounts)
        self.assertIs(policy.identities, identities)
        self.assertIs(policy.accounts, accounts)
        audit_context = provider.audit_context(
            profile,
            context,
            AnkiRequestOperationIdentity("operation-test"),
        )
        corpus_client = object()
        frequency_repository = provider.word_frequency_repository(corpus_client)
        store = provider.edit_session_store()
        edit_sessions = provider.edit_session_service(store)
        selective_sessions = provider.selective_add_session_service(store)
        rebuild_sessions = provider.rebuild_session_service(store)
        example_sessions = provider.example_picker_session_service(store)
        word_sessions = provider.word_audio_session_service(store)
        sentence_sessions = provider.sentence_audio_session_service(store)

        self.assertEqual(policy.required_user_ids, frozenset({12, 34}))
        policy.ensure_can_write(context=context, profile=profile)
        self.assertEqual(audit_context.profile_id, "profile-test")
        self.assertEqual(audit_context.operation_id, "operation-test")
        self.assertEqual(audit_context.actor_user_id, 12)
        self.assertEqual(audit_context.guild_id, 56)
        self.assertEqual(audit_context.channel_id, 78)
        self.assertIs(frequency_repository, corpus_client)
        self.assertIsInstance(store, EditSessionStore)
        self.assertIsInstance(edit_sessions, EditSessionService)
        self.assertIsInstance(selective_sessions, SelectiveAddSessionService)
        self.assertIsInstance(rebuild_sessions, RebuildSessionService)
        self.assertIsInstance(example_sessions, ExamplePickerSessionService)
        self.assertIsInstance(word_sessions, WordAudioSessionService)
        self.assertIsInstance(sentence_sessions, SentenceAudioSessionService)
        for service in (
            edit_sessions,
            selective_sessions,
            rebuild_sessions,
            example_sessions,
            word_sessions,
            sentence_sessions,
        ):
            self.assertIs(service.store, store)

    def test_browse_workflow_receives_profile_repository_and_template(self) -> None:
        profile = StudyProfile(
            profile_id="profile-test",
            display_name="Profile Test",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
        )
        repository = object()
        template = ChineseVocabTemplate()

        workflow = CardWorkflowProvider().browse_notes_workflow(
            profile,
            repository,
            template,
        )

        self.assertIsInstance(workflow, BrowseNotesWorkflow)
        self.assertIs(workflow.repository, repository)
        self.assertIs(workflow.card_template, template)
        self.assertEqual(workflow.profile_id, "profile-test")

    def test_undo_workflow_receives_profile_repository(self) -> None:
        repository = object()
        identity = MutationIdentity("undo-operation")
        coordinator = object()

        workflow = CardWorkflowProvider().add_card_undo_workflow(
            repository,
            identity,
            coordinator,
        )

        self.assertIsInstance(workflow, AddCardUndoWorkflow)
        self.assertIs(workflow.repository, repository)
        self.assertIs(workflow.mutation_identity, identity)
        self.assertIs(workflow.sync_coordinator, coordinator)


if __name__ == "__main__":
    unittest.main()
