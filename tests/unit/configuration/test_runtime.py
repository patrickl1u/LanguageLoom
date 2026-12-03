"""Tests for centralized live app configuration."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from anki_builder_app.concurrency.config import (
    BlockingWorkConfig,
    LookupWorkConfig,
    MutationWorkConfig,
    ProviderWorkConfig,
)
from anki_builder_app.configuration.paths import RuntimePathConfig
from anki_builder_app.content.auto_split.config import (
    AutoSplitExposureMode,
    SenseAutoSplitConfig,
)
from anki_builder_app.configuration.runtime import (
    WORKSPACE_ROOT,
    load_app_config,
    load_bot_config,
)
from anki_builder_app.registration.config import (
    RegistrationConfig,
    RegistrationInstanceConfig,
)
from anki_builder_app.interfaces.discord.config import DiscordRuntimeConfig
from anki_builder_app.interfaces.web.config import WebConfig
from anki_builder_app.user_onboarding.config import OnboardingConfig


class ConfigTests(unittest.TestCase):
    def test_workspace_root_survives_package_relocation(self) -> None:
        expected_root = Path(__file__).resolve().parents[3]

        with patch.dict(os.environ, {}, clear=True):
            config = load_app_config()

        self.assertEqual(WORKSPACE_ROOT, expected_root)
        self.assertEqual(config.paths.data_dir, expected_root / "data")

    def test_load_app_config_uses_defaults(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            config = load_app_config()

        self.assertIs(type(config.blocking_work), BlockingWorkConfig)
        self.assertEqual(config.lookup_work, LookupWorkConfig(8, 32, 4, 4))
        self.assertEqual(config.provider_work, ProviderWorkConfig(4, 16, 2, 5))
        self.assertEqual(config.mutation_work, MutationWorkConfig(4, 16, 1, 5))
        self.assertIs(type(config.registration), RegistrationConfig)
        self.assertIs(type(config.discord_runtime), DiscordRuntimeConfig)
        self.assertIs(type(config.web), WebConfig)
        self.assertIs(type(config.onboarding), OnboardingConfig)
        self.assertIs(type(config.paths), RuntimePathConfig)
        self.assertIs(type(config.sense_auto_split), SenseAutoSplitConfig)
        self.assertFalse(config.sense_auto_split.enabled)
        self.assertEqual(config.sense_auto_split.allowed_user_ids, frozenset())
        self.assertEqual(config.sense_auto_split.ollama_base_url, "")
        self.assertIsNone(config.sense_auto_split.hanlp_model_path)
        self.assertEqual(config.sense_auto_split.cache_max_entries, 256)
        self.assertIs(
            config.sense_auto_split.exposure_mode,
            AutoSplitExposureMode.DISABLED,
        )
        self.assertEqual(config.bot.anki_connect_url, "http://127.0.0.1:8765")
        self.assertEqual(config.bot.anki_deck_name, "Chinese")
        self.assertEqual(config.bot.anki_model_name, "Chinese JSON Vocab+++")
        self.assertEqual(config.bot.resolved_anki_lookup_deck_name, "Chinese")
        self.assertTrue(config.bot.anki_sync_after_write)
        self.assertFalse(config.bot.anki_profile_debug_commands)
        self.assertIsNone(config.bot.edit_channel_id)
        self.assertIsNone(config.bot.discord_bot_user_id)
        self.assertEqual(config.web.host, "0.0.0.0")
        self.assertEqual(config.web.port, 8000)
        self.assertEqual(config.web.default_profile_language_pack_id, "japanese")
        self.assertFalse(config.web.cookie_secure)
        self.assertEqual(config.registration.session_ttl_seconds, 300)
        self.assertEqual(config.registration.vnc_connect_timeout_seconds, 10.0)
        self.assertFalse(config.onboarding.enabled)
        self.assertEqual(config.onboarding.host, "0.0.0.0")
        self.assertEqual(config.onboarding.port, 8001)
        self.assertEqual(config.bot.anki_idle_profile_name, "AnkiBuilderIdle")
        self.assertEqual(config.discord_runtime.release_revision, "development")
        self.assertEqual(
            config.discord_runtime.readiness_file,
            Path("/tmp/anki-builder/bot-ready"),
        )
        self.assertEqual(config.corpus.candidate_limit, 100_000)
        self.assertEqual(config.corpus.query_timeout_seconds, 0.0)
        self.assertEqual(config.corpus_service.base_url, "http://127.0.0.1:8792")
        self.assertEqual(config.corpus_service.request_timeout_seconds, 15.0)
        self.assertEqual(config.corpus_service.bind_host, "127.0.0.1")
        self.assertEqual(config.corpus_service.port, 8792)
        self.assertEqual(config.corpus_service.max_active, 4)
        self.assertEqual(config.corpus_service.max_pending, 16)
        self.assertEqual(config.corpus_service.example_candidate_limit, 500)
        self.assertEqual(config.bot.anki_connect_timeout_seconds, 60.0)
        self.assertEqual(config.bot.anki_runtime_id, "primary")
        self.assertEqual(config.bot.anki_gateway_url, "http://127.0.0.1:8790")
        self.assertEqual(config.bot.anki_gateway_bind_host, "127.0.0.1")
        self.assertEqual(config.bot.anki_gateway_queue_timeout_seconds, 30.0)
        self.assertEqual(config.bot.anki_profile_switch_timeout_seconds, 15.0)
        self.assertEqual(config.bot.anki_profile_switch_poll_seconds, 0.1)
        self.assertEqual(config.blocking_work.max_workers, 4)
        self.assertEqual(config.blocking_work.max_pending, 16)
        self.assertEqual(config.corpus.parallelism, 1)
        self.assertFalse(config.corpus.debug)
        self.assertTrue(config.dictionary.kaikki_verify_ssl)
        self.assertEqual(config.dictionary.kaikki_timeout_seconds, 20.0)
        self.assertEqual(config.tatoeba.result_cache_path, config.paths.runtime_root / "cache" / "tatoeba_cache.json")
        self.assertEqual(
            config.tatoeba.sentence_cache_path,
            config.paths.runtime_root / "cache" / "tatoeba_sentence_cache.json",
        )
        self.assertEqual(config.tatoeba.request_timeout_seconds, 15.0)
        self.assertEqual(config.tatoeba.max_sentences, 20)
        self.assertEqual(config.dictionary.cedict_path, config.paths.data_dir / "dictionaries" / "cedict_ts.u8")
        self.assertEqual(config.dictionary.unihan_zip_path, config.paths.data_dir / "dictionaries" / "Unihan.zip")
        self.assertEqual(config.dictionary.unihan_download_timeout_seconds, 60.0)
        self.assertEqual(
            config.dictionary.wiktionary_cache_path,
            config.paths.runtime_root / "cache" / "wiktionary_cache.json",
        )
        self.assertEqual(config.dictionary.wiktionary_timeout_seconds, 15.0)
        self.assertEqual(config.dictionary.wiktionary_user_agent, "ChineseAnkiBuilder/0.2")
        self.assertEqual(config.sense_match.model, "qwen3:14b")
        self.assertEqual(config.sense_match.base_url, "http://localhost:11434")
        self.assertEqual(config.sense_match.timeout_seconds, 120)
        self.assertEqual(config.tts.indextts_enabled, "auto")
        self.assertEqual(
            config.tts.indextts_checkpoint_dir,
            config.tts.indextts_dir / "checkpoints",
        )
        self.assertEqual(config.tts.indextts_model_repo, "IndexTeam/IndexTTS-2")
        self.assertEqual(
            config.tts.indextts_model_revision,
            "740dcaff396282ffb241903d150ac011cd4b1ede",
        )
        self.assertEqual(
            config.tts.indextts_source_revision,
            "5ad340363609b81c16858b8aeff9c3d777886e20",
        )
        self.assertTrue(config.tts.edge_fallback_enabled)
        self.assertFalse(config.tts.chinese_sentence_edge_fallback_enabled)
        self.assertEqual(config.tts.edge_timeout_seconds, 30.0)
        self.assertEqual(config.tts.indextts_worker_url, "http://127.0.0.1:8791")
        self.assertEqual(config.tts.indextts_worker_bind_host, "127.0.0.1")
        self.assertEqual(config.tts.indextts_worker_port, 8791)
        self.assertEqual(config.tts.indextts_worker_timeout_seconds, 180.0)
        self.assertEqual(config.tts.indextts_worker_max_pending, 4)
        self.assertEqual(config.tts.indextts_worker_queue_timeout_seconds, 30.0)
        self.assertEqual(config.tts.chinese_edge_tts_voice, "zh-TW-HsiaoChenNeural")
        self.assertEqual(config.tts.japanese_edge_tts_voice, "ja-JP-NanamiNeural")
        self.assertEqual(
            config.study_target_defaults.for_language("chinese").deck_name,
            "Chinese",
        )
        self.assertEqual(
            config.study_target_defaults.for_language("japanese").deck_name,
            "Japanese",
        )

    def test_load_app_config_reads_environment_mode_settings(self) -> None:
        with patch.dict(
            os.environ,
            {
                "ANKI_BUILDER_ENV": "prod",
                "DISCORD_BOT_TOKEN": "token",
                "ANKI_CONNECT_URL": "http://anki:8765",
                "ANKI_CONNECT_TIMEOUT_SECONDS": "17.5",
                "ANKI_RUNTIME_ID": "runtime-a",
                "ANKI_GATEWAY_URL": "http://gateway:8790",
                "ANKI_GATEWAY_BIND_HOST": "0.0.0.0",
                "ANKI_GATEWAY_QUEUE_TIMEOUT_SECONDS": "4.5",
                "ANKI_PROFILE_SWITCH_TIMEOUT_SECONDS": "8.5",
                "ANKI_PROFILE_SWITCH_POLL_SECONDS": "0.25",
                "ANKI_DECK_NAME": "Deck",
                "ANKI_LOOKUP_DECK_NAME": "Lookup",
                "ANKI_MODEL_NAME": "Model",
                "DISCORD_GUILD_ID": "120000000000000002",
                "DISCORD_BOT_USER_ID": "120000000000000001",
                "MAX_TERMS_PER_COMMAND": "7",
                "IMAGE_MAP_PATH": "images.json",
                "AUTO_ADD_CHANNELS": "one, two",
                "AUTO_TRANSLATE_CHANNELS": "translate-a,translate-b",
                "DEEPL_API_KEY": "deepl",
                "ANKI_DRY_RUN": "true",
                "ANKI_SYNC_AFTER_WRITE": "false",
                "ANKI_PROFILE_DEBUG_COMMANDS": "true",
                "EDIT_CHANNEL_ID": "120000000000000004",
                "ADD_CARD_REQUIRED_USER_IDS": "123,456",
                "ANKI_BUILDER_RELEASE_REVISION": "abc123def456",
                "ANKI_BUILDER_BOT_READY_FILE": "/tmp/status/bot-ready",
                "WEB_HOST": "127.0.0.1",
                "WEB_PORT": "9000",
                "WEB_DEFAULT_PROFILE_LANGUAGE_PACK_ID": "chinese",
                "WEB_COOKIE_SECURE": "true",
                "ANKI_SYNC_QUEUE_ENABLED": "enabled",
                "ANKI_SYNC_QUEUE_MAX_CONCURRENT_RUNTIMES": "2",
                "ANKI_ONBOARDING_HOST": "127.0.0.2",
                "ANKI_ONBOARDING_PORT": "9100",
                "ANKI_ONBOARDING_PUBLIC_BASE_URL": "https://anki-setup/",
                "ANKI_ONBOARDING_CLAIM_TTL_SECONDS": "600",
                "ANKI_ONBOARDING_SESSION_TTL_SECONDS": "1800",
                "ANKI_IDLE_PROFILE_NAME": "Resident",
                "SENSE_FALLBACK_OLLAMA_MODEL": "qwen-test",
                "SENSE_FALLBACK_TIMEOUT_SECONDS": "3",
                "ANKI_BUILDER_RUNTIME_DIR": "/tmp/anki-runtime",
                "WORD_FREQUENCY_DB_PATH": "/tmp/frequency.sqlite3",
                "CORPUS_SEARCH_CANDIDATE_LIMIT": "700",
                "CORPUS_SEARCH_QUERY_TIMEOUT_SECONDS": "2.5",
                "CORPUS_SEARCH_PARALLELISM": "3",
                "CORPUS_SEARCH_DEBUG": "true",
                "CORPUS_SERVICE_URL": "http://corpus:9002/",
                "CORPUS_SERVICE_AUTH_TOKEN": "c" * 32,
                "CORPUS_SERVICE_AUTH_PREVIOUS_TOKEN": "p" * 32,
                "CORPUS_SERVICE_TIMEOUT_SECONDS": "4.5",
                "CORPUS_SERVICE_BIND_HOST": "0.0.0.0",
                "CORPUS_SERVICE_PORT": "9002",
                "CORPUS_SERVICE_MAX_ACTIVE": "6",
                "CORPUS_SERVICE_MAX_PENDING": "20",
                "CORPUS_SERVICE_QUEUE_TIMEOUT_SECONDS": "2.5",
                "CORPUS_SERVICE_EXAMPLE_CANDIDATE_LIMIT": "125",
                "KAIKKI_VERIFY_SSL": "false",
                "KAIKKI_TIMEOUT_SECONDS": "8.5",
                "TATOEBA_CACHE_PATH": "/tmp/tatoeba-results.json",
                "TATOEBA_SENTENCE_CACHE_PATH": "/tmp/tatoeba-sentences.json",
                "TATOEBA_API_URL": "https://example.invalid/api",
                "TATOEBA_REQUEST_DELAY_SECONDS": "0.2",
                "TATOEBA_REQUEST_TIMEOUT_SECONDS": "9.5",
                "TATOEBA_MAX_SENTENCES": "12",
                "TATOEBA_MAX_TAG_ATTEMPTS": "4",
                "TATOEBA_HANLP_MODEL": "TEST_MODEL",
                "CEDICT_PATH": "/tmp/cedict.u8",
                "UNIHAN_ZIP_PATH": "/tmp/Unihan.zip",
                "UNIHAN_DOWNLOAD_TIMEOUT_SECONDS": "12.5",
                "WIKTIONARY_CACHE_PATH": "/tmp/wiktionary.json",
                "WIKTIONARY_TIMEOUT_SECONDS": "8.5",
                "WIKTIONARY_USER_AGENT": "anki-builder-tests/1.0",
                "SENSE_MATCH_LLM_MODEL": "sense-model",
                "SENSE_MATCH_OLLAMA_BASE_URL": "http://sense-model.example:11434",
                "SENSE_MATCH_TIMEOUT_SECONDS": "19",
                "INDEXTTS_ENABLED": "true",
                "INDEXTTS_DIR": "/tmp/index-tts",
                "INDEXTTS_CHECKPOINT_DIR": "/tmp/checkpoints",
                "REFERENCE_WAV": "/tmp/reference.wav",
                "INDEXTTS_MODEL_REPO": "owner/model",
                "INDEXTTS_MODEL_REVISION": "1" * 40,
                "INDEXTTS_SOURCE_REVISION": "2" * 40,
                "INDEXTTS_REQUIRED_FILES": "config.yaml,model.pth",
                "INDEXTTS_USE_FP16": "true",
                "INDEXTTS_USE_CUDA_KERNEL": "true",
                "INDEXTTS_USE_DEEPSPEED": "true",
                "INDEXTTS_DEBUG": "true",
                "INDEXTTS_WORKER_URL": "http://speech-worker.example:9999",
                "INDEXTTS_WORKER_BIND_HOST": "0.0.0.0",
                "INDEXTTS_WORKER_PORT": "9999",
                "INDEXTTS_WORKER_TIMEOUT_SECONDS": "75.5",
                "INDEXTTS_WORKER_MAX_PENDING": "9",
                "INDEXTTS_WORKER_QUEUE_TIMEOUT_SECONDS": "7.5",
                "INDEXTTS_EDGE_FALLBACK": "false",
                "CHINESE_SENTENCE_EDGE_FALLBACK": "true",
                "EDGE_TTS_TIMEOUT_SECONDS": "12.5",
                "CHINESE_EDGE_TTS_VOICE": "zh-CN-XiaoxiaoNeural",
                "JAPANESE_EDGE_TTS_VOICE": "ja-JP-KeitaNeural",
                "FFMPEG_PATH": "/tmp/ffmpeg",
                "BLOCKING_WORK_MAX_WORKERS": "6",
                "BLOCKING_WORK_MAX_PENDING": "12",
                "LOOKUP_WORK_MAX_WORKERS": "7",
                "LOOKUP_WORK_MAX_PENDING": "21",
                "LOOKUP_WORK_MAX_PER_USER": "3",
                "LOOKUP_WORK_MAX_PENDING_PER_USER": "5",
                "PROVIDER_WORK_MAX_WORKERS": "5",
                "PROVIDER_WORK_MAX_PENDING": "15",
                "PROVIDER_WORK_MAX_PER_USER": "2",
                "PROVIDER_WORK_MAX_PENDING_PER_USER": "3",
                "MUTATION_WORK_MAX_WORKERS": "3",
                "MUTATION_WORK_MAX_PENDING": "9",
                "MUTATION_WORK_MAX_PER_USER": "1",
                "MUTATION_WORK_MAX_PENDING_PER_USER": "1",
            },
            clear=True,
        ):
            config = load_app_config()

        self.assertEqual(config.environment.name, "prod")
        self.assertEqual(config.bot.discord_bot_token, "token")
        self.assertEqual(config.bot.anki_connect_url, "http://anki:8765")
        self.assertEqual(config.bot.anki_connect_timeout_seconds, 17.5)
        self.assertEqual(config.bot.anki_runtime_id, "runtime-a")
        self.assertEqual(config.bot.anki_gateway_url, "http://gateway:8790")
        self.assertEqual(config.bot.anki_gateway_bind_host, "0.0.0.0")
        self.assertEqual(config.bot.anki_gateway_queue_timeout_seconds, 4.5)
        self.assertEqual(config.bot.anki_profile_switch_timeout_seconds, 8.5)
        self.assertEqual(config.bot.anki_profile_switch_poll_seconds, 0.25)
        self.assertEqual(config.bot.anki_deck_name, "Deck")
        self.assertEqual(config.bot.resolved_anki_lookup_deck_name, "Lookup")
        self.assertEqual(config.bot.anki_model_name, "Model")
        self.assertEqual(config.bot.discord_guild_id, "120000000000000002")
        self.assertEqual(config.bot.discord_command_scope, "auto")
        self.assertEqual(config.bot.discord_bot_user_id, 120000000000000001)
        self.assertEqual(config.bot.max_terms_per_command, 7)
        self.assertEqual(config.bot.image_map_path, "images.json")
        self.assertEqual(config.bot.auto_add_channels, {"one", "two"})
        self.assertEqual(config.bot.auto_translate_channels, {"translate-a", "translate-b"})
        self.assertEqual(config.bot.deepl_api_key, "deepl")
        self.assertTrue(config.bot.anki_dry_run)
        self.assertFalse(config.bot.anki_sync_after_write)
        self.assertTrue(config.bot.anki_profile_debug_commands)
        self.assertEqual(config.bot.edit_channel_id, 120000000000000004)
        self.assertEqual(config.bot.add_card_required_user_ids, frozenset({123, 456}))
        self.assertEqual(
            config.discord_runtime.release_revision,
            "abc123def456",
        )
        self.assertEqual(
            config.discord_runtime.readiness_file,
            Path("/tmp/status/bot-ready"),
        )
        self.assertEqual(config.web.host, "127.0.0.1")
        self.assertEqual(config.web.port, 9000)
        self.assertEqual(config.web.default_profile_language_pack_id, "chinese")
        self.assertTrue(config.web.cookie_secure)
        self.assertTrue(config.web.sync_queue_enabled)
        self.assertEqual(config.web.sync_queue_max_concurrent_runtimes, 2)
        self.assertEqual(config.onboarding.host, "127.0.0.2")
        self.assertEqual(config.onboarding.port, 9100)
        self.assertEqual(
            config.onboarding.public_base_url,
            "https://anki-setup",
        )
        self.assertEqual(config.onboarding.claim_ttl_seconds, 600)
        self.assertEqual(config.onboarding.browser_session_ttl_seconds, 1800)
        self.assertFalse(config.onboarding.self_service_enabled)
        self.assertEqual(config.bot.anki_idle_profile_name, "Resident")
        self.assertEqual(config.sense_fallback.model, "qwen-test")
        self.assertEqual(config.sense_fallback.timeout_seconds, 3)
        self.assertEqual(config.paths.runtime_root, Path("/tmp/anki-runtime"))
        self.assertEqual(config.corpus.word_frequency_db_path, Path("/tmp/frequency.sqlite3"))
        self.assertEqual(config.corpus.candidate_limit, 700)
        self.assertEqual(config.corpus.query_timeout_seconds, 2.5)
        self.assertEqual(config.corpus.parallelism, 3)
        self.assertTrue(config.corpus.debug)
        self.assertEqual(config.corpus_service.base_url, "http://corpus:9002")
        self.assertEqual(config.corpus_service.auth_token, "c" * 32)
        self.assertEqual(config.corpus_service.previous_auth_token, "p" * 32)
        self.assertEqual(config.corpus_service.request_timeout_seconds, 4.5)
        self.assertEqual(config.corpus_service.bind_host, "0.0.0.0")
        self.assertEqual(config.corpus_service.port, 9002)
        self.assertEqual(config.corpus_service.max_active, 6)
        self.assertEqual(config.corpus_service.max_pending, 20)
        self.assertEqual(config.corpus_service.queue_timeout_seconds, 2.5)
        self.assertEqual(config.corpus_service.example_candidate_limit, 125)
        self.assertFalse(config.dictionary.kaikki_verify_ssl)
        self.assertEqual(config.dictionary.kaikki_timeout_seconds, 8.5)
        self.assertEqual(config.tatoeba.result_cache_path, Path("/tmp/tatoeba-results.json"))
        self.assertEqual(config.tatoeba.sentence_cache_path, Path("/tmp/tatoeba-sentences.json"))
        self.assertEqual(config.tatoeba.api_url, "https://example.invalid/api")
        self.assertEqual(config.tatoeba.request_delay_seconds, 0.2)
        self.assertEqual(config.tatoeba.request_timeout_seconds, 9.5)
        self.assertEqual(config.tatoeba.max_sentences, 12)
        self.assertEqual(config.tatoeba.max_tag_attempts, 4)
        self.assertEqual(config.tatoeba.hanlp_model, "TEST_MODEL")
        self.assertEqual(config.dictionary.cedict_path, Path("/tmp/cedict.u8"))
        self.assertEqual(config.dictionary.unihan_zip_path, Path("/tmp/Unihan.zip"))
        self.assertEqual(config.dictionary.unihan_download_timeout_seconds, 12.5)
        self.assertEqual(config.dictionary.wiktionary_cache_path, Path("/tmp/wiktionary.json"))
        self.assertEqual(config.dictionary.wiktionary_timeout_seconds, 8.5)
        self.assertEqual(config.dictionary.wiktionary_user_agent, "anki-builder-tests/1.0")
        self.assertEqual(config.sense_match.model, "sense-model")
        self.assertEqual(config.sense_match.base_url, "http://sense-model.example:11434")
        self.assertEqual(config.sense_match.timeout_seconds, 19)
        self.assertEqual(config.tts.indextts_enabled, "true")
        self.assertEqual(config.tts.indextts_dir, Path("/tmp/index-tts"))
        self.assertEqual(config.tts.indextts_checkpoint_dir, Path("/tmp/checkpoints"))
        self.assertEqual(config.tts.reference_wav, Path("/tmp/reference.wav"))
        self.assertEqual(config.tts.indextts_model_repo, "owner/model")
        self.assertEqual(config.tts.indextts_model_revision, "1" * 40)
        self.assertEqual(config.tts.indextts_source_revision, "2" * 40)
        self.assertEqual(config.tts.indextts_required_files, ("config.yaml", "model.pth"))
        self.assertTrue(config.tts.indextts_use_fp16)
        self.assertTrue(config.tts.indextts_use_cuda_kernel)
        self.assertTrue(config.tts.indextts_use_deepspeed)
        self.assertTrue(config.tts.indextts_debug)
        self.assertEqual(config.tts.indextts_worker_url, "http://speech-worker.example:9999")
        self.assertEqual(config.tts.indextts_worker_bind_host, "0.0.0.0")
        self.assertEqual(config.tts.indextts_worker_port, 9999)
        self.assertEqual(config.tts.indextts_worker_timeout_seconds, 75.5)
        self.assertEqual(config.tts.indextts_worker_max_pending, 9)
        self.assertEqual(config.tts.indextts_worker_queue_timeout_seconds, 7.5)
        self.assertFalse(config.tts.edge_fallback_enabled)
        self.assertTrue(config.tts.chinese_sentence_edge_fallback_enabled)
        self.assertEqual(config.tts.edge_timeout_seconds, 12.5)
        self.assertEqual(config.tts.chinese_edge_tts_voice, "zh-CN-XiaoxiaoNeural")
        self.assertEqual(config.tts.japanese_edge_tts_voice, "ja-JP-KeitaNeural")
        self.assertEqual(config.tts.ffmpeg_path, "/tmp/ffmpeg")
        self.assertEqual(config.blocking_work.max_workers, 6)
        self.assertEqual(config.blocking_work.max_pending, 12)
        self.assertEqual(config.lookup_work, LookupWorkConfig(7, 21, 3, 5))
        self.assertEqual(config.provider_work, ProviderWorkConfig(5, 15, 2, 3))
        self.assertEqual(config.mutation_work, MutationWorkConfig(3, 9, 1, 1))

    def test_load_app_config_allows_disabling_corpus_query_timeout(self) -> None:
        with patch.dict(
            os.environ,
            {"CORPUS_SEARCH_QUERY_TIMEOUT_SECONDS": "0"},
            clear=True,
        ):
            config = load_app_config()

        self.assertEqual(config.corpus.query_timeout_seconds, 0.0)

    def test_auto_split_runtime_values_are_parsed_without_policy_tunables(self) -> None:
        config = load_app_config(
            values={
                "SENSE_AUTO_SPLIT_ENABLED": "true",
                "SENSE_AUTO_SPLIT_ALLOWED_USER_IDS": "123,456",
                "SENSE_AUTO_SPLIT_OLLAMA_BASE_URL": "http://review-model.example:11434",
                "SENSE_AUTO_SPLIT_HANLP_MODEL_PATH": "/models/hanlp",
                "SENSE_AUTO_SPLIT_CACHE_MAX_ENTRIES": "17",
            }
        )

        self.assertIs(type(config.sense_auto_split), SenseAutoSplitConfig)
        self.assertTrue(config.sense_auto_split.enabled)
        self.assertEqual(config.sense_auto_split.allowed_user_ids, frozenset({123, 456}))
        self.assertEqual(
            config.sense_auto_split.ollama_base_url,
            "http://review-model.example:11434",
        )
        self.assertEqual(
            config.sense_auto_split.hanlp_model_path,
            Path("/models/hanlp"),
        )
        self.assertEqual(config.sense_auto_split.cache_max_entries, 17)
        self.assertIs(
            config.sense_auto_split.exposure_mode,
            AutoSplitExposureMode.ALLOWLIST,
        )

        with self.assertRaisesRegex(ValueError, "OLLAMA_BASE_URL"):
            load_app_config(
                values={
                    "SENSE_AUTO_SPLIT_ENABLED": "true",
                    "SENSE_AUTO_SPLIT_HANLP_MODEL_PATH": "/models/hanlp",
                }
            )

    def test_additional_anki_runtime_is_typed_without_replacing_primary(self) -> None:
        config = load_app_config(
            values={
                "ANKI_RUNTIME_ID": "primary",
                "ANKI_CONNECT_URL": "http://study-anki.example:8765",
                "ANKI_ADDITIONAL_RUNTIMES_JSON": json.dumps(
                    [
                        {
                            "runtime_id": "recovery-destination",
                            "display_name": "Large Deck Anki Runtime",
                            "anki_connect_url": (
                                "http://recovery-anki.example:8765"
                            ),
                            "enabled": True,
                        }
                    ]
                ),
            }
        )

        self.assertEqual(config.bot.anki_runtime_id, "primary")
        self.assertEqual(config.bot.anki_connect_url, "http://study-anki.example:8765")
        self.assertEqual(len(config.bot.additional_anki_runtimes), 1)
        additional = config.bot.additional_anki_runtimes[0]
        self.assertEqual(additional.runtime_id, "recovery-destination")
        self.assertEqual(additional.display_name, "Large Deck Anki Runtime")
        self.assertEqual(
            additional.anki_connect_url,
            "http://recovery-anki.example:8765",
        )
        self.assertTrue(additional.enabled)

    def test_additional_anki_runtime_cannot_alias_primary_authority(self) -> None:
        common = {
            "ANKI_RUNTIME_ID": "primary",
            "ANKI_CONNECT_URL": "http://study-anki.example:8765",
        }
        invalid = (
            (
                {
                    "runtime_id": "primary",
                    "display_name": "Alias",
                    "anki_connect_url": "http://other-anki:8765",
                },
                "ID conflicts with primary",
            ),
            (
                {
                    "runtime_id": "recovery-destination",
                    "display_name": "Alias",
                    "anki_connect_url": "http://study-anki.example:8765/",
                },
                "endpoint conflicts with primary",
            ),
            (
                {
                    "runtime_id": "recovery-destination",
                    "display_name": "Alias",
                    "anki_connect_url": "http://user:secret@other-anki:8765",
                },
                "HTTP\\(S\\) origin",
            ),
        )
        for runtime, message in invalid:
            with (
                self.subTest(runtime=runtime),
                self.assertRaisesRegex(ValueError, message),
            ):
                load_app_config(
                    values={
                        **common,
                        "ANKI_ADDITIONAL_RUNTIMES_JSON": json.dumps([runtime]),
                    }
                )

    def test_shared_corpus_configuration_requires_an_origin_and_token(self) -> None:
        for value in (
            "ftp://corpus",
            "http://user:secret@corpus",
            "http://corpus/v1",
            "http://corpus?token=value",
            "http://corpus#fragment",
        ):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(ValueError, "HTTP\\(S\\) origin"),
            ):
                load_app_config(
                    values={
                        "CORPUS_SERVICE_URL": value,
                        "CORPUS_SERVICE_AUTH_TOKEN": "c" * 32,
                    }
                )

        with self.assertRaisesRegex(ValueError, "at least 32 characters"):
            load_app_config(
                values={
                    "CORPUS_SERVICE_URL": "http://corpus:8792",
                    "CORPUS_SERVICE_AUTH_TOKEN": "too-short",
                }
            )

        with self.assertRaisesRegex(ValueError, "PREVIOUS_TOKEN must be at least"):
            load_app_config(
                values={
                    "CORPUS_SERVICE_AUTH_TOKEN": "c" * 32,
                    "CORPUS_SERVICE_AUTH_PREVIOUS_TOKEN": "too-short",
                }
            )

        with self.assertRaisesRegex(ValueError, "must differ"):
            load_app_config(
                values={
                    "CORPUS_SERVICE_AUTH_TOKEN": "c" * 32,
                    "CORPUS_SERVICE_AUTH_PREVIOUS_TOKEN": "c" * 32,
                }
            )

        for key in (
            "CORPUS_SERVICE_AUTH_TOKEN",
            "CORPUS_SERVICE_AUTH_PREVIOUS_TOKEN",
        ):
            for value in (f" {'c' * 32}", f"{'c' * 32} ", "\u2603" * 32):
                with (
                    self.subTest(key=key, value=value),
                    self.assertRaisesRegex(
                        ValueError,
                        "printable non-whitespace ASCII",
                    ),
                ):
                    load_app_config(values={key: value})

    def test_indextts_revisions_must_be_lowercase_full_commit_shas(self) -> None:
        for key in ("INDEXTTS_MODEL_REVISION", "INDEXTTS_SOURCE_REVISION"):
            for value in (
                "",
                "main",
                "abc123",
                "A" * 40,
                "g" * 40,
                f" {'1' * 40}",
                f"{'1' * 40} ",
                None,
            ):
                with (
                    self.subTest(key=key, value=value),
                    self.assertRaisesRegex(
                        ValueError,
                        "lowercase full 40-character",
                    ),
                ):
                    load_app_config(values={key: value})  # type: ignore[dict-item]

    def test_load_bot_config_returns_bot_section(self) -> None:
        with patch.dict(os.environ, {"ANKI_DECK_NAME": "Section Deck"}, clear=True):
            bot_config = load_bot_config()

        self.assertEqual(bot_config.anki_deck_name, "Section Deck")

    def test_load_app_config_rejects_invalid_required_add_card_user_id(self) -> None:
        with patch.dict(os.environ, {"ADD_CARD_REQUIRED_USER_IDS": "123,not-a-user"}, clear=True):
            with self.assertRaises(ValueError):
                load_app_config()

    def test_registration_and_recovery_have_no_deployment_defaults(self) -> None:
        defaults = load_app_config(values={})
        configured = load_app_config(values={
            "ANKI_PROFILE_RECOVERY_DESTINATION_RUNTIME_ID": "recovery-example",
            "ANKI_REGISTRATION_ANKI_CONNECT_URL": "http://registration.example:8765",
            "ANKI_REGISTRATION_VNC_HOST": "registration.example",
        })

        self.assertEqual(defaults.registration.instances, ())
        self.assertEqual(defaults.profile_recovery_destination_runtime_id, "")
        self.assertEqual(configured.profile_recovery_destination_runtime_id, "recovery-example")
        instance, = configured.registration.instances
        self.assertEqual(instance.anki_connect_url, "http://registration.example:8765")
        self.assertEqual(instance.vnc_host, "registration.example")

    def test_registration_instances_json_is_loaded_centrally(self) -> None:
        with patch.dict(
            os.environ,
            {
                "ANKI_REGISTRATION_INSTANCES_JSON": (
                    '[{"id":"one","anki_connect_url":"http://anki:8765",'
                    '"vnc_host":"vnc","vnc_port":"5901","deployment_name":"desktop-one"}]'
                ),
                "ANKI_REGISTRATION_RESET_NAMESPACE": "onboarding",
            },
            clear=True,
        ):
            config = load_app_config()

        self.assertEqual(len(config.registration.instances), 1)
        self.assertIs(
            type(config.registration.instances[0]),
            RegistrationInstanceConfig,
        )
        self.assertEqual(config.registration.instances[0].id, "one")
        self.assertEqual(config.registration.instances[0].anki_connect_url, "http://anki:8765")
        self.assertEqual(config.registration.instances[0].vnc_host, "vnc")
        self.assertEqual(config.registration.instances[0].vnc_port, 5901)
        self.assertEqual(config.registration.instances[0].deployment_name, "desktop-one")
        self.assertEqual(config.registration.reset_namespace, "onboarding")

    def test_registration_vnc_connect_timeout_is_bounded(self) -> None:
        with patch.dict(
            os.environ,
            {"ANKI_REGISTRATION_VNC_CONNECT_TIMEOUT_SECONDS": "0"},
            clear=True,
        ):
            config = load_app_config()

        self.assertEqual(config.registration.vnc_connect_timeout_seconds, 0.1)

    def test_registration_instances_json_rejects_non_scalar_vnc_port(self) -> None:
        with patch.dict(
            os.environ,
            {
                "ANKI_REGISTRATION_INSTANCES_JSON": (
                    '[{"id":"one","anki_connect_url":"http://anki:8765",'
                    '"vnc_host":"vnc","vnc_port":{"nested":5901}}]'
                )
            },
            clear=True,
        ):
            with self.assertRaisesRegex(ValueError, "vnc_port must be an integer"):
                load_app_config()

    def test_onboarding_security_configuration_is_validated(self) -> None:
        invalid_urls = (
            "ftp://setup",
            "https://user:secret@setup",
            "https://setup/path",
            "https://setup?token=value",
            "https://setup#fragment",
        )
        for value in invalid_urls:
            with (
                self.subTest(value=value),
                patch.dict(
                    os.environ,
                    {"ANKI_ONBOARDING_PUBLIC_BASE_URL": value},
                    clear=True,
                ),
                self.assertRaisesRegex(ValueError, "HTTP\\(S\\) origin"),
            ):
                load_app_config()

        with (
            patch.dict(
                os.environ,
                {"DISCORD_COMMAND_SCOPE": "somewhere"},
                clear=True,
            ),
            self.assertRaisesRegex(ValueError, "DISCORD_COMMAND_SCOPE"),
        ):
            load_app_config()

        for value in ("", "http://setup.example"):
            with (
                self.subTest(self_service_origin=value),
                patch.dict(
                    os.environ,
                    {
                        "ANKI_ONBOARDING_PUBLIC_BASE_URL": value,
                        "ANKI_ONBOARDING_SELF_SERVICE_ENABLED": "true",
                    },
                    clear=True,
                ),
                self.assertRaisesRegex(ValueError, "requires an HTTPS"),
            ):
                load_app_config()

        for name, value in (
            ("DISCORD_GUILD_ID", "123"),
            ("EDIT_CHANNEL_ID", "not-a-snowflake"),
            ("DISCORD_BOT_USER_ID", "not-a-snowflake"),
        ):
            with (
                self.subTest(name=name),
                patch.dict(os.environ, {name: value}, clear=True),
                self.assertRaisesRegex(ValueError, "Discord snowflake"),
            ):
                load_app_config()

    def test_removed_environment_aliases_do_not_configure_runtime(self) -> None:
        config = load_app_config(
            values={
                "deepl_key": "legacy-key",
                "ANKI_BUILDER_INDEXTTS_ENABLED": "false",
            }
        )

        self.assertEqual(config.bot.deepl_api_key, "")
        self.assertEqual(config.tts.indextts_enabled, "auto")

if __name__ == "__main__":
    unittest.main()
