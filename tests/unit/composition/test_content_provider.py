"""Tests for content dependency composition."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from dataclasses import replace
import unittest
from unittest.mock import Mock

from anki_builder_app.composition.content_provider import ContentProvider
from anki_builder_app.composition import create_app_container
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.content.dictionaries.sound_search import MandarinSoundSearch
from anki_builder_app.languages.chinese.pack import ChineseLanguagePack
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.content.examples import ExampleProvider
from anki_builder_app.content.examples.beginner_tatoeba import BeginnerExampleCandidateProvider
from anki_builder_app.deck_content.workflows.selective_add_examples import SelectiveSenseExampleWorkflow
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.users.database import RuntimeDatabase


class ContentProviderTests(unittest.TestCase):
    """Verify content sources receive central application configuration."""

    def setUp(self) -> None:
        self.config = load_app_config(
            values={
                "ANKI_BUILDER_DATA_DIR": "/configured/data",
                "ANKI_BUILDER_RUNTIME_DIR": "/configured/runtime",
                "UNIHAN_DOWNLOAD_TIMEOUT_SECONDS": "17.5",
                "WIKTIONARY_TIMEOUT_SECONDS": "9.5",
                "WIKTIONARY_USER_AGENT": "provider-test/1.0",
                "KAIKKI_VERIFY_SSL": "false",
                "KAIKKI_TIMEOUT_SECONDS": "12.5",
                "CORPUS_SERVICE_URL": "http://shared-corpus:8792/",
                "CORPUS_SERVICE_AUTH_TOKEN": "c" * 32,
                "CORPUS_SERVICE_TIMEOUT_SECONDS": "7.5",
            }
        )
        self.provider = ContentProvider()

    def test_dictionary_sources_receive_explicit_settings(self) -> None:
        http_client = Mock()
        cedict = self.provider.cedict_source(self.config)
        unihan = self.provider.unihan_source(self.config, http_client)
        wiktionary = self.provider.wiktionary_usage_note_source(self.config, http_client)
        kaikki = self.provider.kaikki_settings(self.config)

        self.assertEqual(cedict.path, Path("/configured/data/dictionaries/cedict_ts.u8"))
        self.assertEqual(unihan.settings.zip_path, Path("/configured/data/dictionaries/Unihan.zip"))
        self.assertEqual(unihan.settings.download_timeout_seconds, 17.5)
        self.assertEqual(
            wiktionary.settings.cache_path,
            Path("/configured/runtime/cache/wiktionary_cache.json"),
        )
        self.assertEqual(wiktionary.settings.timeout_seconds, 9.5)
        self.assertEqual(wiktionary.settings.user_agent, "provider-test/1.0")
        self.assertIs(unihan._http_client, http_client)
        self.assertIs(wiktionary._http_client, http_client)
        self.assertFalse(kaikki.verify_ssl)
        self.assertEqual(kaikki.timeout_seconds, 12.5)

    def test_corpus_client_receives_service_configuration(self) -> None:
        http_client = Mock()

        client = self.provider.corpus_service_client(self.config, http_client)

        self.assertEqual(client.base_url, "http://shared-corpus:8792")
        self.assertEqual(client.auth_token, "c" * 32)
        self.assertEqual(client.timeout_seconds, 7.5)
        self.assertIs(client.http_client, http_client)
        self.assertEqual(
            [policy.source_id for policy in client.source_policies()],
            ["general", "literary", "zhwiki", "mnbvc", "wmt"],
        )

    def test_production_graph_shares_kaikki_between_previews_and_suggestions(self) -> None:
        container = create_app_container(self.config)
        self.addCleanup(container.close)
        search = container.get(MandarinSoundSearch)
        language = container.get(ChineseLanguagePack)
        self.assertIs(search.kaikki, language.kaikki_source)
        self.assertIs(container.get(MandarinSoundSearch), search)

    def test_production_graph_injects_separate_beginner_and_standard_providers(self):
        with TemporaryDirectory() as directory:
            config = load_app_config(values={"ANKI_BUILDER_RUNTIME_DIR": directory})
            RuntimeDatabase.initialize(Path(directory) / "profiles.sqlite3")
            container = create_app_container(config)
            try:
                profiles = container.get(StudyProfileRepository)
                initial = StudyProfile(
                    profile_id="beginner", display_name="Chinese", anki_runtime_id="primary",
                    deck_name="Chinese", model_name="Chinese JSON Vocab+++", owner_user_id=123,
                    example_difficulty="beginner",
                )
                for difficulty in ("beginner", "advanced"):
                    profile = replace(initial, profile_id=difficulty, example_difficulty=difficulty)
                    profiles.upsert_profile(profile)
                    with container({DiscordRequestContext: DiscordRequestContext(user_id=123, profile_id=difficulty)}) as request:
                        workflow = request.get(SelectiveSenseExampleWorkflow)
                        standard = request.get(ExampleProvider)
                        beginner = request.get(BeginnerExampleCandidateProvider)
                        self.assertIs(workflow.tatoeba_provider, standard)
                        self.assertIs(workflow.beginner_tatoeba_provider, beginner)
                        self.assertIsNot(standard, beginner)
                        self.assertEqual(workflow.effective_difficulty, difficulty)
                        self.assertEqual(beginner.cache_scope, standard.cache_scope)
                        self.assertIs(beginner.source_adapter, standard.source_adapter)
            finally:
                container.close()


if __name__ == "__main__":
    unittest.main()
