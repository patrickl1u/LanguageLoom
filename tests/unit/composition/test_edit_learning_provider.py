"""Production wiring confines learning sources to the Chinese manual editor."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from dishka import Provider, Scope, provide
from anki_builder_app.libs.anki_connect import AnkiClientProtocol

from anki_builder_app.composition import create_app_container
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.content.auto_split.ports import AutoSplitCorpusLookup
from anki_builder_app.content.learning_corpora.selection import LearningExampleSelection
from anki_builder_app.corpus_runtime.client import CorpusServiceClient
from anki_builder_app.deck_content.workflows.edit_examples import DefaultEditExampleProvider, EditExampleProvider
from anki_builder_app.deck_content.workflows.edit_learning_examples import LearningEditExampleProvider
from anki_builder_app.deck_content.workflows.editing.examples import EditExampleService
from anki_builder_app.deck_content.workflows.editing.learning_examples import LearningEditExampleService
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.ports import AnkiAccountRepository, UserIdentityRepository
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER


class _NoAnkiCalls(Provider):
    @provide(scope=Scope.REQUEST, override=True)
    def anki_client(self) -> AnkiClientProtocol:
        return Mock(spec=AnkiClientProtocol)


class EditLearningProviderTests(unittest.TestCase):
    def test_profile_editor_and_cache_policy_resolve_through_production_graph(self):
        with TemporaryDirectory() as directory:
            config = load_app_config(values={"ANKI_BUILDER_RUNTIME_DIR": directory})
            RuntimeDatabase.initialize(Path(directory) / "profiles.sqlite3")
            container = create_app_container(config, providers=(_NoAnkiCalls(),))
            self.addCleanup(container.close)
            profiles = container.get(StudyProfileRepository)
            for language, difficulty in (("chinese", "beginner"), ("chinese", "advanced"), ("japanese", "advanced")):
                with self.subTest(language=language, difficulty=difficulty):
                    profile_id = f"{language}-{difficulty}"
                    profiles.upsert_profile(StudyProfile(
                        profile_id=profile_id, display_name=language, anki_runtime_id="primary",
                        deck_name=language, model_name=language, owner_user_id=123,
                        language_pack_id=language, card_template_id=f"{language}-vocab-v1",
                        example_difficulty=difficulty,
                    ))
                    identities = container.get(UserIdentityRepository)
                    accounts = container.get(AnkiAccountRepository)
                    user = identities.user_for_identity(DISCORD_IDENTITY_PROVIDER, "123")
                    account = accounts.account_for_user(user.id)
                    accounts.upsert_account(replace(
                        account, registration_status="registered",
                        registration_payload_json='{"syncKey":"editor-test-key"}',
                    ))
                    with container({DiscordRequestContext: DiscordRequestContext(user_id=123, profile_id=profile_id)}) as request:
                        provider = request.get(EditExampleProvider)
                        service = request.get(EditExampleService)
                        self.assertIs(service.example_provider, provider)
                        ids = {option.source_id for option in provider.source_options()}
                        learning_ids = {"hsk19", "hsk-annotated", "cft", "c3"}
                        if language == "chinese":
                            self.assertIsInstance(provider, LearningEditExampleProvider)
                            self.assertIsInstance(service, LearningEditExampleService)
                            self.assertIs(provider.learning, request.get(LearningExampleSelection))
                            self.assertTrue(learning_ids.isdisjoint(ids))
                            self.assertEqual(provider.difficulty, difficulty)
                        else:
                            self.assertIs(type(provider), DefaultEditExampleProvider)
                            self.assertIs(type(service), EditExampleService)
                            self.assertFalse(learning_ids & ids)
                        self.assertIs(container.get(AutoSplitCorpusLookup), container.get(CorpusServiceClient))
