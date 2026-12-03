"""Centralized typed configuration for Anki Builder live app surfaces."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence
from urllib.parse import urlsplit, urlunsplit

from dotenv import load_dotenv

from anki_builder_app.content.corpora.index import (
    DEFAULT_CANDIDATE_LIMIT,
    DEFAULT_QUERY_TIMEOUT_SECONDS,
    DEFAULT_SEARCH_PARALLELISM,
)
from anki_builder_app.content.corpora.opus_cwb_examples import (
    DEFAULT_OPUS_CWB_CORPORA,
    OPUS_CQP_URL,
)
from anki_builder_app.content.auto_split.config import (
    AutoSplitExposureMode,
    SenseAutoSplitConfig as _SenseAutoSplitConfig,
)
from anki_builder_app.content.llm.sense_fallback.models import (
    DEFAULT_SENSE_FALLBACK_MODEL,
    DEFAULT_SENSE_FALLBACK_NUM_CTX,
    DEFAULT_SENSE_FALLBACK_NUM_PREDICT,
    DEFAULT_SENSE_FALLBACK_SEED,
    DEFAULT_SENSE_FALLBACK_TEMPERATURE,
    DEFAULT_SENSE_FALLBACK_TIMEOUT_SECONDS,
    DEFAULT_SENSE_FALLBACK_TOP_K,
    DEFAULT_SENSE_FALLBACK_TOP_P,
)
from anki_builder_app.content.examples.hanlp_tatoeba import (
    DEFAULT_HANLP_MODEL,
    DEFAULT_TATOEBA_URL,
)
from anki_builder_app.content.examples.sense_matcher import (
    DEFAULT_MODEL as DEFAULT_SENSE_MATCH_MODEL,
    DEFAULT_TIMEOUT_SECONDS as DEFAULT_SENSE_MATCH_TIMEOUT_SECONDS,
)
from anki_builder_app.concurrency.config import (
    BlockingWorkConfig as _BlockingWorkConfig,
    LookupWorkConfig as _LookupWorkConfig,
    MutationWorkConfig as _MutationWorkConfig,
    ProviderWorkConfig as _ProviderWorkConfig,
)
from anki_builder_app.configuration.paths import (
    RuntimePathConfig as _RuntimePathConfig,
)
from anki_builder_app.interfaces.discord.config import (
    DiscordRuntimeConfig as _DiscordRuntimeConfig,
)
from anki_builder_app.interfaces.web.config import WebConfig as _WebConfig
from anki_builder_app.libs.tts.edge_tts import (
    DEFAULT_CHINESE_VOICE,
    DEFAULT_JAPANESE_VOICE,
)
from anki_builder_app.libs.tts.service import TtsServiceSettings, validate_engine_identity
from anki_builder_app.libs.tts.indextts import (
    DEFAULT_INDEXTTS_MODEL_REPO,
    DEFAULT_INDEXTTS_MODEL_REVISION,
    DEFAULT_INDEXTTS_SOURCE_REVISION,
    DEFAULT_REQUIRED_CHECKPOINT_FILES,
    validate_immutable_revision,
)
from anki_builder_app.practice.bootstrap.config import (
    PracticeAccessConfig,
    PracticeConfig,
    PracticeIdlePrefetchConfig,
    PracticeLLMConfig,
    PracticeReadingContextConfig,
    PracticeRuntimePaths,
    PracticeSyncConfig,
    PracticeTTSConfig,
    PracticeUIConfig,
    PracticeWritingConfig,
)
from anki_builder_app.registration.config import (
    RegistrationConfig as _RegistrationConfig,
    RegistrationInstanceConfig as _RegistrationInstanceConfig,
)
from anki_builder_app.study_targets.defaults import (
    StudyTargetDefaults as _StudyTargetDefaults,
    default_study_target_defaults as _default_study_target_defaults,
)
from anki_builder_app.user_onboarding.config import (
    OnboardingConfig as _OnboardingConfig,
)

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
_TRUE_VALUES = {"1", "true", "yes", "on", "enabled"}
_FALSE_VALUES = {"0", "false", "no", "off", "disabled"}


@dataclass(frozen=True)
class RuntimeEnvironmentConfig:
    """Dotenv/runtime environment selection."""

    name: str
    env_file: Path


@dataclass(frozen=True)
class AdditionalAnkiRuntimeConfig:
    """One explicitly configured non-primary physical Anki runtime."""

    runtime_id: str
    display_name: str
    anki_connect_url: str
    enabled: bool = True


@dataclass(frozen=True)
class BotConfig:
    """Discord and Anki integration settings."""

    discord_bot_token: str
    anki_connect_url: str
    anki_connect_timeout_seconds: float
    anki_deck_name: str
    anki_model_name: str
    discord_guild_id: str
    max_terms_per_command: int
    image_map_path: str
    auto_add_channels: set[str]
    auto_translate_channels: set[str]
    deepl_api_key: str
    anki_dry_run: bool
    anki_sync_after_write: bool = True
    anki_runtime_id: str = "primary"
    anki_idle_profile_name: str = "AnkiBuilderIdle"
    anki_gateway_url: str = "http://127.0.0.1:8790"
    anki_gateway_bind_host: str = "127.0.0.1"
    anki_gateway_queue_timeout_seconds: float = 30.0
    anki_profile_switch_timeout_seconds: float = 15.0
    anki_profile_switch_poll_seconds: float = 0.1
    anki_lookup_deck_name: str = ""
    add_card_required_user_ids: frozenset[int] = frozenset()
    anki_profile_debug_commands: bool = False
    edit_channel_id: int | None = None
    discord_bot_user_id: int | None = None
    additional_anki_runtimes: tuple[AdditionalAnkiRuntimeConfig, ...] = ()
    discord_command_scope: str = "auto"

    @property
    def resolved_anki_lookup_deck_name(self) -> str:
        """Return the configured lookup deck, falling back to the write deck."""
        return self.anki_lookup_deck_name or self.anki_deck_name


@dataclass(frozen=True)
class SenseFallbackProviderConfig:
    """Ollama-backed sense fallback provider settings."""

    enabled: bool
    model: str
    base_url: str
    timeout_seconds: int
    temperature: float
    top_p: float
    top_k: int
    seed: int
    num_ctx: int
    num_predict: int
    thinking: bool
    definition_model: str
    example_generation_model: str
    example_judge_model: str
    definition_thinking: bool
    example_generation_thinking: bool
    example_judge_thinking: bool


@dataclass(frozen=True)
class CorpusConfig:
    """Corpus search and indexed corpus source settings."""

    data_dir: Path
    general_index_path: Path
    literary_index_path: Path
    zhwiki_index_path: Path
    mnbvc_index_path: Path
    opus_local_index_path: Path
    wmt_index_path: Path
    word_frequency_db_path: Path
    candidate_limit: int
    query_timeout_seconds: float
    parallelism: int
    debug: bool
    add_card_lookup_timeout_seconds: float
    edit_lookup_timeout_seconds: float
    opus_cwb_enabled: bool
    opus_cwb_corpora: tuple[str, ...]
    opus_cwb_cache_dir: Path
    opus_cwb_base_url: str
    opus_cwb_showmax: int
    opus_cwb_timeout_seconds: float
    opus_cwb_delay_seconds: float
    opus_cwb_user_agent: str
    learning_corpus_bundle_dir: Path | None = None


@dataclass(frozen=True)
class CorpusServiceConfig:
    """Internal shared-corpus client and server settings."""

    base_url: str
    auth_token: str
    previous_auth_token: str
    request_timeout_seconds: float
    bind_host: str
    port: int
    max_active: int
    max_pending: int
    queue_timeout_seconds: float
    example_candidate_limit: int


@dataclass(frozen=True)
class DefinitionLookupConfig:
    """Evidence-backed definition lookup settings."""

    enabled: bool
    model: str
    base_url: str
    timeout_seconds: int
    max_examples: int
    candidate_limit: int
    temperature: float
    top_p: float
    top_k: int
    seed: int
    num_predict: int
    thinking: bool


@dataclass(frozen=True)
class DictionaryConfig:
    """Dictionary data and external provider settings."""

    cedict_path: Path
    unihan_zip_path: Path
    unihan_download_timeout_seconds: float
    wiktionary_cache_path: Path
    wiktionary_timeout_seconds: float
    wiktionary_user_agent: str
    kaikki_verify_ssl: bool
    kaikki_timeout_seconds: float


@dataclass(frozen=True)
class TatoebaConfig:
    """Tatoeba transport, cache, and HanLP settings."""

    result_cache_path: Path
    sentence_cache_path: Path
    api_url: str
    request_delay_seconds: float
    request_timeout_seconds: float
    max_sentences: int
    max_tag_attempts: int
    hanlp_model: str


@dataclass(frozen=True)
class SenseMatchConfig:
    """Ollama settings for audit and maintenance sense matching."""

    model: str
    base_url: str
    timeout_seconds: int


@dataclass(frozen=True)
class TtsConfig:
    """TTS and audio provider settings used by live app paths."""

    indextts_enabled: str
    indextts_dir: Path
    indextts_checkpoint_dir: Path
    reference_wav: Path
    indextts_model_repo: str
    indextts_model_revision: str
    indextts_source_revision: str
    indextts_required_files: tuple[str, ...]
    indextts_use_fp16: bool
    indextts_use_cuda_kernel: bool
    indextts_use_deepspeed: bool
    indextts_debug: bool
    indextts_worker_url: str
    indextts_worker_bind_host: str
    indextts_worker_port: int
    indextts_worker_timeout_seconds: float
    indextts_worker_max_pending: int
    indextts_worker_queue_timeout_seconds: float
    edge_fallback_enabled: bool
    chinese_sentence_edge_fallback_enabled: bool
    edge_timeout_seconds: float
    chinese_edge_tts_voice: str
    japanese_edge_tts_voice: str
    ffmpeg_path: str | None
    indextts_backend: str
    service: TtsServiceSettings | None
    service_engine_identity: str


@dataclass(frozen=True)
class AppConfig:
    """Single typed configuration object for live app composition."""

    environment: RuntimeEnvironmentConfig
    paths: _RuntimePathConfig
    bot: BotConfig
    discord_runtime: _DiscordRuntimeConfig
    web: _WebConfig
    registration: _RegistrationConfig
    profile_recovery_destination_runtime_id: str
    onboarding: _OnboardingConfig
    study_target_defaults: _StudyTargetDefaults
    sense_fallback: SenseFallbackProviderConfig
    sense_auto_split: _SenseAutoSplitConfig
    corpus: CorpusConfig
    corpus_service: CorpusServiceConfig
    definition_lookup: DefinitionLookupConfig
    dictionary: DictionaryConfig
    tatoeba: TatoebaConfig
    sense_match: SenseMatchConfig
    tts: TtsConfig
    blocking_work: _BlockingWorkConfig
    lookup_work: _LookupWorkConfig
    provider_work: _ProviderWorkConfig
    mutation_work: _MutationWorkConfig
    practice: PracticeConfig


class _EnvReader:
    def __init__(self, values: Mapping[str, str]) -> None:
        self._values = values

    def text(self, name: str, default: str = "") -> str:
        value = self._values.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
        return default

    def exact(self, name: str, default: str = "") -> object:
        """Return an unnormalized value for exact configuration contracts."""

        return self._values.get(name, default)

    def lowered(self, name: str, default: str = "") -> str:
        return self.text(name, default).casefold()

    def bool(self, name: str, default: bool) -> bool:
        value = self.text(name)
        if not value:
            return default
        normalized = value.casefold()
        if normalized in _TRUE_VALUES:
            return True
        if normalized in _FALSE_VALUES:
            return False
        return default

    def integer(self, name: str, default: int, *, minimum: int | None = None) -> int:
        value = self.text(name)
        if not value:
            return default
        try:
            parsed = int(value)
        except ValueError:
            return default
        if minimum is not None:
            return max(minimum, parsed)
        return parsed

    def strict_int_set(self, name: str) -> frozenset[int]:
        raw_value = self.text(name)
        if not raw_value:
            return frozenset()
        values: set[int] = set()
        for raw_part in raw_value.split(","):
            part = raw_part.strip()
            if not part:
                continue
            try:
                values.add(int(part))
            except ValueError as exc:
                raise ValueError(f"{name} must contain comma-separated Discord user ids: {part!r}") from exc
        return frozenset(values)

    def int_set(self, name: str) -> frozenset[int]:
        """Return valid comma-separated integers, ignoring malformed entries."""
        values: set[int] = set()
        for raw_part in self.text(name).split(","):
            part = raw_part.strip()
            if part:
                try:
                    values.add(int(part))
                except ValueError:
                    continue
        return frozenset(values)

    def float(self, name: str, default: float, *, minimum: float | None = None) -> float:
        value = self.text(name)
        if not value:
            return default
        try:
            parsed = float(value)
        except ValueError:
            return default
        if minimum is not None:
            return max(minimum, parsed)
        return parsed

    def csv_set(self, name: str, default: str = "") -> set[str]:
        return {part.strip() for part in self.text(name, default).split(",") if part.strip()}

    def csv_tuple(self, name: str, default: Sequence[str] = ()) -> tuple[str, ...]:
        default_text = ",".join(default)
        return tuple(part.strip() for part in self.text(name, default_text).split(",") if part.strip())

    def path(self, name: str, default: Path) -> Path:
        return Path(self.text(name, str(default)))


def load_runtime_environment(values: Mapping[str, str] | None = None) -> RuntimeEnvironmentConfig:
    """Load dotenv files for the selected runtime environment and return it."""

    reader = _EnvReader(os.environ if values is None else values)
    env_name = reader.lowered("ANKI_BUILDER_ENV", "test") or "test"
    env_file = reader.path("ANKI_BUILDER_ENV_FILE", WORKSPACE_ROOT / f".env.{env_name}")
    load_dotenv(dotenv_path=env_file, override=True)
    load_dotenv(dotenv_path=WORKSPACE_ROOT / ".env", override=False)
    return RuntimeEnvironmentConfig(name=env_name, env_file=env_file)


def load_release_revision(values: Mapping[str, str] | None = None) -> str:
    """Read source identity before validation of the complete runtime config."""
    return _release_revision(_EnvReader(os.environ if values is None else values))


def _release_revision(reader: _EnvReader) -> str:
    return reader.text("ANKI_BUILDER_RELEASE_REVISION", "development") or "development"


def load_app_config(
    default_image_map_path: str | None = None,
    *,
    values: Mapping[str, str] | None = None,
    bot_config: BotConfig | None = None,
) -> AppConfig:
    """Return all live app configuration from one canonical source."""

    reader = _EnvReader(os.environ if values is None else values)
    environment = RuntimeEnvironmentConfig(
        name=reader.lowered("ANKI_BUILDER_ENV", "test") or "test",
        env_file=reader.path("ANKI_BUILDER_ENV_FILE", WORKSPACE_ROOT / f".env.{reader.lowered('ANKI_BUILDER_ENV', 'test') or 'test'}"),
    )
    paths = _load_runtime_paths(reader, environment)
    bot = bot_config or _load_bot_config(reader, paths, default_image_map_path)
    sense_fallback = _load_sense_fallback_config(reader)
    return AppConfig(
        environment=environment,
        paths=paths,
        bot=bot,
        discord_runtime=_load_discord_runtime_config(reader),
        web=_load_web_config(reader),
        registration=_load_registration_config(reader),
        profile_recovery_destination_runtime_id=reader.text(
            "ANKI_PROFILE_RECOVERY_DESTINATION_RUNTIME_ID"
        ),
        onboarding=_load_onboarding_config(reader),
        study_target_defaults=_default_study_target_defaults(),
        sense_fallback=sense_fallback,
        sense_auto_split=_load_sense_auto_split_config(reader),
        corpus=_load_corpus_config(reader, paths),
        corpus_service=_load_corpus_service_config(reader),
        definition_lookup=_load_definition_lookup_config(reader, sense_fallback),
        dictionary=_load_dictionary_config(reader, paths),
        tatoeba=_load_tatoeba_config(reader, paths),
        sense_match=_load_sense_match_config(reader),
        tts=_load_tts_config(reader, paths),
        blocking_work=_BlockingWorkConfig(
            max_workers=reader.integer(
                "BLOCKING_WORK_MAX_WORKERS",
                4,
                minimum=1,
            ),
            max_pending=reader.integer(
                "BLOCKING_WORK_MAX_PENDING",
                16,
                minimum=0,
            ),
        ),
        lookup_work=_LookupWorkConfig(
            max_workers=reader.integer("LOOKUP_WORK_MAX_WORKERS", 8, minimum=1),
            max_pending=reader.integer("LOOKUP_WORK_MAX_PENDING", 32, minimum=0),
            max_per_user=reader.integer("LOOKUP_WORK_MAX_PER_USER", 4, minimum=1),
            max_pending_per_user=reader.integer(
                "LOOKUP_WORK_MAX_PENDING_PER_USER", 4, minimum=0,
            ),
        ),
        provider_work=_ProviderWorkConfig(
            max_workers=reader.integer("PROVIDER_WORK_MAX_WORKERS", 4, minimum=1),
            max_pending=reader.integer("PROVIDER_WORK_MAX_PENDING", 16, minimum=0),
            max_per_user=reader.integer("PROVIDER_WORK_MAX_PER_USER", 2, minimum=1),
            max_pending_per_user=reader.integer(
                "PROVIDER_WORK_MAX_PENDING_PER_USER", 5, minimum=0,
            ),
        ),
        mutation_work=_MutationWorkConfig(
            max_workers=reader.integer("MUTATION_WORK_MAX_WORKERS", 4, minimum=1),
            max_pending=reader.integer("MUTATION_WORK_MAX_PENDING", 16, minimum=0),
            max_per_user=reader.integer("MUTATION_WORK_MAX_PER_USER", 1, minimum=1),
            max_pending_per_user=reader.integer(
                "MUTATION_WORK_MAX_PENDING_PER_USER", 5, minimum=0,
            ),
        ),
        practice=_load_practice_config(reader, paths),
    )


def load_bot_config(default_image_map_path: str | None = None) -> BotConfig:
    """Return bot configuration loaded through the central app config."""

    return load_app_config(default_image_map_path).bot


def _load_runtime_paths(reader: _EnvReader, environment: RuntimeEnvironmentConfig) -> _RuntimePathConfig:
    data_dir = reader.path("ANKI_BUILDER_DATA_DIR", WORKSPACE_ROOT / "data")
    runtime_root = reader.path("ANKI_BUILDER_RUNTIME_DIR", WORKSPACE_ROOT / "runtime" / environment.name)
    media_dir = reader.path("MEDIA_DIR", runtime_root / "media")
    return _RuntimePathConfig(
        workspace_root=WORKSPACE_ROOT,
        data_dir=data_dir,
        runtime_root=runtime_root,
        media_dir=media_dir,
        default_image_map_json=reader.path("IMAGE_MAP_PATH", data_dir / "image_map.json"),
    )


def _load_bot_config(reader: _EnvReader, paths: _RuntimePathConfig, default_image_map_path: str | None) -> BotConfig:
    image_map_default = str(default_image_map_path or paths.default_image_map_json).replace("\\", "/")
    anki_connect_url = reader.text(
        "ANKI_CONNECT_URL",
        "http://127.0.0.1:8765",
    )
    anki_runtime_id = reader.text("ANKI_RUNTIME_ID", "primary") or "primary"
    command_scope = reader.text("DISCORD_COMMAND_SCOPE", "auto").lower()
    if command_scope not in {"auto", "global", "guild"}:
        raise ValueError(
            "DISCORD_COMMAND_SCOPE must be one of: auto, global, guild"
        )
    return BotConfig(
        discord_bot_token=reader.text("DISCORD_BOT_TOKEN"),
        anki_connect_url=anki_connect_url,
        anki_connect_timeout_seconds=reader.float(
            "ANKI_CONNECT_TIMEOUT_SECONDS",
            60.0,
            minimum=0.1,
        ),
        anki_deck_name=reader.text("ANKI_DECK_NAME", "Chinese"),
        anki_model_name=reader.text("ANKI_MODEL_NAME", "Chinese JSON Vocab+++"),
        discord_guild_id=str(
            _optional_discord_id(
                reader.text("DISCORD_GUILD_ID"),
                "DISCORD_GUILD_ID",
            )
            or ""
        ),
        discord_command_scope=command_scope,
        max_terms_per_command=reader.integer("MAX_TERMS_PER_COMMAND", 25, minimum=1),
        image_map_path=reader.text("IMAGE_MAP_PATH", image_map_default),
        auto_add_channels=reader.csv_set("AUTO_ADD_CHANNELS", "flashcard-adder"),
        auto_translate_channels=reader.csv_set("AUTO_TRANSLATE_CHANNELS", "translate"),
        deepl_api_key=reader.text("DEEPL_API_KEY"),
        anki_dry_run=reader.bool("ANKI_DRY_RUN", False),
        anki_sync_after_write=reader.bool("ANKI_SYNC_AFTER_WRITE", True),
        anki_runtime_id=anki_runtime_id,
        anki_idle_profile_name=(
            reader.text("ANKI_IDLE_PROFILE_NAME", "AnkiBuilderIdle")
            or "AnkiBuilderIdle"
        ),
        anki_gateway_url=reader.text(
            "ANKI_GATEWAY_URL",
            "http://127.0.0.1:8790",
        )
        or "http://127.0.0.1:8790",
        anki_gateway_bind_host=reader.text(
            "ANKI_GATEWAY_BIND_HOST",
            "127.0.0.1",
        )
        or "127.0.0.1",
        anki_gateway_queue_timeout_seconds=reader.float(
            "ANKI_GATEWAY_QUEUE_TIMEOUT_SECONDS",
            30.0,
            minimum=0.1,
        ),
        anki_profile_switch_timeout_seconds=reader.float(
            "ANKI_PROFILE_SWITCH_TIMEOUT_SECONDS",
            15.0,
            minimum=0.1,
        ),
        anki_profile_switch_poll_seconds=reader.float(
            "ANKI_PROFILE_SWITCH_POLL_SECONDS",
            0.1,
            minimum=0.01,
        ),
        anki_lookup_deck_name=reader.text("ANKI_LOOKUP_DECK_NAME"),
        add_card_required_user_ids=reader.strict_int_set("ADD_CARD_REQUIRED_USER_IDS"),
        anki_profile_debug_commands=reader.bool("ANKI_PROFILE_DEBUG_COMMANDS", False),
        edit_channel_id=_optional_discord_id(
            reader.text("EDIT_CHANNEL_ID"),
            "EDIT_CHANNEL_ID",
        ),
        discord_bot_user_id=_optional_discord_id(
            reader.text("DISCORD_BOT_USER_ID"),
            "DISCORD_BOT_USER_ID",
        ),
        additional_anki_runtimes=_additional_anki_runtimes(
            reader,
            primary_runtime_id=anki_runtime_id,
            primary_anki_connect_url=anki_connect_url,
        ),
    )


def _additional_anki_runtimes(
    reader: _EnvReader,
    *,
    primary_runtime_id: str,
    primary_anki_connect_url: str,
) -> tuple[AdditionalAnkiRuntimeConfig, ...]:
    raw_json = reader.text("ANKI_ADDITIONAL_RUNTIMES_JSON")
    if not raw_json:
        return ()
    loaded = json.loads(raw_json)
    if not isinstance(loaded, list) or len(loaded) > 8:
        raise ValueError("ANKI_ADDITIONAL_RUNTIMES_JSON must be a bounded JSON list")
    result: list[AdditionalAnkiRuntimeConfig] = []
    expected_keys = {
        "runtime_id",
        "display_name",
        "anki_connect_url",
        "enabled",
    }
    required_keys = expected_keys - {"enabled"}
    for item in loaded:
        if (
            not isinstance(item, dict)
            or not required_keys <= set(item) <= expected_keys
        ):
            raise ValueError("additional Anki runtime fields must be exact")
        enabled = item.get("enabled", True)
        if type(enabled) is not bool:
            raise ValueError("additional Anki runtime enabled must be boolean")
        values: dict[str, str] = {}
        for key in required_keys:
            value = item[key]
            if (
                not isinstance(value, str)
                or not value
                or value != value.strip()
                or len(value) > 512
            ):
                raise ValueError("additional Anki runtime values are invalid")
            values[key] = value
        if values["runtime_id"] == primary_runtime_id:
            raise ValueError("additional Anki runtime ID conflicts with primary")
        values["anki_connect_url"] = _additional_anki_runtime_url(
            values["anki_connect_url"]
        )
        if values["anki_connect_url"] == _additional_anki_runtime_url(
            primary_anki_connect_url
        ):
            raise ValueError(
                "additional Anki runtime endpoint conflicts with primary"
            )
        if any(len(value) > 512 for value in values.values()):
            raise ValueError("additional Anki runtime values are invalid")
        result.append(
            AdditionalAnkiRuntimeConfig(
                runtime_id=values["runtime_id"],
                display_name=values["display_name"],
                anki_connect_url=values["anki_connect_url"],
                enabled=enabled,
            )
        )
    runtime_ids = [runtime.runtime_id for runtime in result]
    endpoints = [runtime.anki_connect_url for runtime in result]
    if len(set(runtime_ids)) != len(runtime_ids):
        raise ValueError("additional Anki runtime IDs must be unique")
    if len(set(endpoints)) != len(endpoints):
        raise ValueError("additional Anki runtime endpoints must be unique")
    return tuple(result)


def _additional_anki_runtime_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "additional Anki runtime endpoint must be an HTTP(S) origin"
        )
    return urlunsplit((parsed.scheme.lower(), parsed.netloc, "", "", ""))


def _load_discord_runtime_config(
    reader: _EnvReader,
) -> _DiscordRuntimeConfig:
    return _DiscordRuntimeConfig(
        release_revision=_release_revision(reader),
        readiness_file=reader.path(
            "ANKI_BUILDER_BOT_READY_FILE",
            Path("/tmp/anki-builder/bot-ready"),
        ),
    )


def _load_web_config(reader: _EnvReader) -> _WebConfig:
    activity_application_id = ""
    if reader.bool("WEB_ACTIVITY_CONNECTED_DECKS_ENABLED", False):
        activity_application_id = reader.text("DISCORD_BOT_USER_ID") or ""
        if not (activity_application_id.isascii() and activity_application_id.isdecimal()
                and 6 <= len(activity_application_id) <= 25):
            raise ValueError("Connected decks require DISCORD_BOT_USER_ID to be configured")
    return _WebConfig(
        host=reader.text("WEB_HOST", "0.0.0.0") or "0.0.0.0",
        port=reader.integer("WEB_PORT", 8000, minimum=1),
        session_cookie_name=reader.text("WEB_SESSION_COOKIE_NAME", "anki_builder_web_session") or "anki_builder_web_session",
        profile_cookie_name=reader.text("WEB_PROFILE_COOKIE_NAME", "anki_builder_web_profile") or "anki_builder_web_profile",
        cookie_secure=reader.bool("WEB_COOKIE_SECURE", False),
        session_cookie_max_age_seconds=reader.integer("WEB_SESSION_COOKIE_MAX_AGE_SECONDS", 7 * 24 * 60 * 60, minimum=1),
        default_profile_language_pack_id=reader.text("WEB_DEFAULT_PROFILE_LANGUAGE_PACK_ID", "japanese") or "japanese",
        sync_queue_enabled=reader.bool("ANKI_SYNC_QUEUE_ENABLED", False),
        sync_queue_poll_interval_seconds=reader.integer("ANKI_SYNC_QUEUE_POLL_INTERVAL_SECONDS", 15, minimum=1),
        sync_queue_max_concurrent_runtimes=reader.integer(
            "ANKI_SYNC_QUEUE_MAX_CONCURRENT_RUNTIMES",
            1,
            minimum=1,
        ),
        activity_application_id=activity_application_id,
    )


def _load_registration_config(reader: _EnvReader) -> _RegistrationConfig:
    return _RegistrationConfig(
        instances=_registration_instances(reader),
        reset_namespace=reader.text("ANKI_REGISTRATION_RESET_NAMESPACE"),
        session_ttl_seconds=reader.integer("ANKI_REGISTRATION_SESSION_TTL_SECONDS", 5 * 60, minimum=1),
        vnc_connect_timeout_seconds=reader.float(
            "ANKI_REGISTRATION_VNC_CONNECT_TIMEOUT_SECONDS",
            10.0,
            minimum=0.1,
        ),
        waiting_capacity=reader.integer(
            "ANKI_REGISTRATION_WAITING_CAPACITY", 20, minimum=1,
        ),
        waiting_presence_seconds=reader.integer(
            "ANKI_REGISTRATION_WAITING_PRESENCE_SECONDS", 2 * 60, minimum=5,
        ),
        turn_offer_seconds=reader.integer(
            "ANKI_REGISTRATION_TURN_OFFER_SECONDS", 60, minimum=5,
        ),
        status_poll_seconds=reader.integer(
            "ANKI_REGISTRATION_STATUS_POLL_SECONDS", 5, minimum=1,
        ),
        max_new_entries_per_hour=reader.integer(
            "ANKI_REGISTRATION_MAX_NEW_ENTRIES_PER_HOUR", 5, minimum=1,
        ),
    )


def _load_onboarding_config(reader: _EnvReader) -> _OnboardingConfig:
    config = _OnboardingConfig(
        host=reader.text("ANKI_ONBOARDING_HOST", "0.0.0.0") or "0.0.0.0",
        port=reader.integer("ANKI_ONBOARDING_PORT", 8001, minimum=1),
        public_base_url=_onboarding_public_base_url(
            reader.text("ANKI_ONBOARDING_PUBLIC_BASE_URL")
        ),
        claim_ttl_seconds=reader.integer(
            "ANKI_ONBOARDING_CLAIM_TTL_SECONDS",
            15 * 60,
            minimum=60,
        ),
        browser_session_ttl_seconds=reader.integer(
            "ANKI_ONBOARDING_SESSION_TTL_SECONDS",
            60 * 60,
            minimum=300,
        ),
        self_service_enabled=reader.bool(
            "ANKI_ONBOARDING_SELF_SERVICE_ENABLED", False,
        ),
    )
    if config.self_service_enabled and not config.public_base_url.startswith(
        "https://"
    ):
        raise ValueError(
            "ANKI_ONBOARDING_SELF_SERVICE_ENABLED requires an HTTPS "
            "ANKI_ONBOARDING_PUBLIC_BASE_URL"
        )
    return config


def _onboarding_public_base_url(value: str) -> str:
    cleaned = value.strip().rstrip("/")
    if not cleaned:
        return ""
    parsed = urlsplit(cleaned)
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "ANKI_ONBOARDING_PUBLIC_BASE_URL must be an HTTP(S) origin "
            "without credentials, query, or fragment"
        )
    return urlunsplit(
        (
            parsed.scheme.lower(),
            parsed.netloc,
            "",
            "",
            "",
        )
    )


def _registration_instances(
    reader: _EnvReader,
) -> tuple[_RegistrationInstanceConfig, ...]:
    raw_json = reader.text("ANKI_REGISTRATION_INSTANCES_JSON")
    if raw_json:
        loaded = json.loads(raw_json)
        if not isinstance(loaded, list):
            raise ValueError("ANKI_REGISTRATION_INSTANCES_JSON must be a JSON list")
        return tuple(_instance_from_mapping(item) for item in loaded if isinstance(item, dict))

    url = reader.text("ANKI_REGISTRATION_ANKI_CONNECT_URL")
    vnc_host = reader.text("ANKI_REGISTRATION_VNC_HOST")
    if not url or not vnc_host:
        return ()
    return (
        _RegistrationInstanceConfig(
            id=reader.text("ANKI_REGISTRATION_INSTANCE_ID", "registration"),
            anki_connect_url=url,
            vnc_host=vnc_host,
            vnc_port=reader.integer("ANKI_REGISTRATION_VNC_PORT", 5900, minimum=1),
        ),
    )


def _instance_from_mapping(
    value: Mapping[str, object],
) -> _RegistrationInstanceConfig:
    raw_port = value.get("vnc_port") or value.get("port") or 5900
    if not isinstance(raw_port, (str, bytes, bytearray, int, float)):
        raise ValueError("registration instance vnc_port must be an integer")
    try:
        vnc_port = int(raw_port)
    except (ValueError, OverflowError) as exc:
        raise ValueError("registration instance vnc_port must be an integer") from exc
    return _RegistrationInstanceConfig(
        id=str(value.get("id") or "").strip(),
        anki_connect_url=str(value.get("anki_connect_url") or value.get("url") or "").strip(),
        vnc_host=str(value.get("vnc_host") or value.get("host") or "").strip(),
        vnc_port=vnc_port,
        deployment_name=str(value.get("deployment_name") or "").strip(),
    )


def _load_sense_fallback_config(reader: _EnvReader) -> SenseFallbackProviderConfig:
    model = reader.text("SENSE_FALLBACK_OLLAMA_MODEL", DEFAULT_SENSE_FALLBACK_MODEL) or DEFAULT_SENSE_FALLBACK_MODEL
    thinking = reader.bool("SENSE_FALLBACK_THINKING", False)
    return SenseFallbackProviderConfig(
        enabled=reader.bool("SENSE_FALLBACK_OLLAMA_ENABLED", True),
        model=model,
        base_url=reader.text("SENSE_FALLBACK_OLLAMA_BASE_URL", reader.text("OLLAMA_BASE_URL", "http://localhost:11434"))
        or "http://localhost:11434",
        timeout_seconds=reader.integer("SENSE_FALLBACK_TIMEOUT_SECONDS", DEFAULT_SENSE_FALLBACK_TIMEOUT_SECONDS, minimum=1),
        temperature=reader.float("SENSE_FALLBACK_TEMPERATURE", DEFAULT_SENSE_FALLBACK_TEMPERATURE),
        top_p=reader.float("SENSE_FALLBACK_TOP_P", DEFAULT_SENSE_FALLBACK_TOP_P),
        top_k=reader.integer("SENSE_FALLBACK_TOP_K", DEFAULT_SENSE_FALLBACK_TOP_K, minimum=1),
        seed=reader.integer("SENSE_FALLBACK_SEED", DEFAULT_SENSE_FALLBACK_SEED),
        num_ctx=reader.integer("SENSE_FALLBACK_NUM_CTX", DEFAULT_SENSE_FALLBACK_NUM_CTX, minimum=1),
        num_predict=reader.integer("SENSE_FALLBACK_NUM_PREDICT", DEFAULT_SENSE_FALLBACK_NUM_PREDICT, minimum=1),
        thinking=thinking,
        definition_model=reader.text("SENSE_FALLBACK_DEFINITION_MODEL", model) or model,
        example_generation_model=reader.text("SENSE_FALLBACK_EXAMPLE_GENERATION_MODEL", model) or model,
        example_judge_model=reader.text("SENSE_FALLBACK_EXAMPLE_JUDGE_MODEL", model) or model,
        definition_thinking=reader.bool("SENSE_FALLBACK_DEFINITION_THINKING", thinking),
        example_generation_thinking=reader.bool("SENSE_FALLBACK_EXAMPLE_GENERATION_THINKING", thinking),
        example_judge_thinking=reader.bool("SENSE_FALLBACK_EXAMPLE_JUDGE_THINKING", thinking),
    )


def _load_sense_auto_split_config(reader: _EnvReader) -> _SenseAutoSplitConfig:
    raw_model_path = reader.text("SENSE_AUTO_SPLIT_HANLP_MODEL_PATH")
    enabled = reader.bool("SENSE_AUTO_SPLIT_ENABLED", False)
    raw_exposure = reader.text(
        "SENSE_AUTO_SPLIT_EXPOSURE_MODE",
        "allowlist" if enabled else "disabled",
    )
    try:
        exposure_mode = AutoSplitExposureMode(raw_exposure)
    except ValueError as exc:
        raise ValueError(
            "SENSE_AUTO_SPLIT_EXPOSURE_MODE must be disabled, allowlist, "
            "or all_authorized"
        ) from exc
    return _SenseAutoSplitConfig(
        enabled=enabled,
        allowed_user_ids=reader.strict_int_set(
            "SENSE_AUTO_SPLIT_ALLOWED_USER_IDS"
        ),
        ollama_base_url=reader.text("SENSE_AUTO_SPLIT_OLLAMA_BASE_URL"),
        hanlp_model_path=Path(raw_model_path) if raw_model_path else None,
        cache_max_entries=reader.integer(
            "SENSE_AUTO_SPLIT_CACHE_MAX_ENTRIES",
            256,
            minimum=1,
        ),
        exposure_mode=exposure_mode,
        max_pending=reader.integer(
            "SENSE_AUTO_SPLIT_MAX_PENDING",
            2,
            minimum=0,
        ),
        queue_timeout_seconds=reader.float(
            "SENSE_AUTO_SPLIT_QUEUE_TIMEOUT_SECONDS",
            150.0,
            minimum=0.001,
        ),
        execution_timeout_seconds=reader.float(
            "SENSE_AUTO_SPLIT_EXECUTION_TIMEOUT_SECONDS",
            65.0,
            minimum=0.001,
        ),
    )


def _load_corpus_config(reader: _EnvReader, paths: _RuntimePathConfig) -> CorpusConfig:
    corpus_data_dir = reader.path("CORPUS_DATA_DIR", paths.data_dir / "corpora")
    learning_bundle_dir = reader.text("LEARNING_CORPUS_BUNDLE_DIR")
    return CorpusConfig(
        data_dir=corpus_data_dir,
        learning_corpus_bundle_dir=Path(learning_bundle_dir).expanduser() if learning_bundle_dir else None,
        general_index_path=reader.path("GENERAL_CORPUS_INDEX", corpus_data_dir / "general_index.sqlite3"),
        literary_index_path=reader.path("LITERARY_CORPUS_INDEX", corpus_data_dir / "literary_index.sqlite3"),
        zhwiki_index_path=reader.path("ZHWIKI_CORPUS_INDEX", corpus_data_dir / "zhwiki_index.sqlite3"),
        mnbvc_index_path=reader.path("MNBVC_CORPUS_INDEX", corpus_data_dir / "mnbvc_index.sqlite3"),
        opus_local_index_path=reader.path("OPUS_CORPUS_INDEX", corpus_data_dir / "opus_index.sqlite3"),
        wmt_index_path=reader.path("WMT_CORPUS_INDEX", corpus_data_dir / "wmt_index.sqlite3"),
        word_frequency_db_path=reader.path(
            "WORD_FREQUENCY_DB_PATH",
            corpus_data_dir / "word_frequency.sqlite3",
        ),
        candidate_limit=reader.integer("CORPUS_SEARCH_CANDIDATE_LIMIT", DEFAULT_CANDIDATE_LIMIT, minimum=1),
        query_timeout_seconds=reader.float("CORPUS_SEARCH_QUERY_TIMEOUT_SECONDS", DEFAULT_QUERY_TIMEOUT_SECONDS, minimum=0.0),
        parallelism=reader.integer("CORPUS_SEARCH_PARALLELISM", DEFAULT_SEARCH_PARALLELISM, minimum=1),
        debug=reader.bool("CORPUS_SEARCH_DEBUG", False),
        add_card_lookup_timeout_seconds=reader.float("ADD_CARD_CORPUS_LOOKUP_TIMEOUT_SECONDS", 3.0, minimum=0.1),
        edit_lookup_timeout_seconds=reader.float("EDIT_CORPUS_LOOKUP_TIMEOUT_SECONDS", 10.0, minimum=0.1),
        opus_cwb_enabled=reader.bool("OPUS_CWB_ENABLED", False),
        opus_cwb_corpora=reader.csv_tuple("OPUS_CWB_CORPORA", DEFAULT_OPUS_CWB_CORPORA),
        opus_cwb_cache_dir=reader.path("OPUS_CWB_CACHE_DIR", paths.runtime_root / "cache" / "opus_cwb"),
        opus_cwb_base_url=reader.text("OPUS_CWB_BASE_URL", OPUS_CQP_URL).strip() or OPUS_CQP_URL,
        opus_cwb_showmax=reader.integer("OPUS_CWB_SHOWMAX", 25, minimum=1),
        opus_cwb_timeout_seconds=reader.float("OPUS_CWB_TIMEOUT_SECONDS", 30.0, minimum=1.0),
        opus_cwb_delay_seconds=reader.float("OPUS_CWB_DELAY_SECONDS", 0.5, minimum=0.0),
        opus_cwb_user_agent=reader.text("OPUS_CWB_USER_AGENT", "anki-builder/1.0").strip() or "anki-builder/1.0",
    )


def _is_bearer_credential_text(value: str) -> bool:
    return value.isascii() and all(
        0x21 <= ord(character) <= 0x7E for character in value
    )


def _load_corpus_service_config(reader: _EnvReader) -> CorpusServiceConfig:
    configured_url = reader.text("CORPUS_SERVICE_URL")
    auth_token_value = reader.exact("CORPUS_SERVICE_AUTH_TOKEN")
    previous_auth_token_value = reader.exact("CORPUS_SERVICE_AUTH_PREVIOUS_TOKEN")
    if not isinstance(auth_token_value, str) or not _is_bearer_credential_text(
        auth_token_value
    ):
        raise ValueError(
            "CORPUS_SERVICE_AUTH_TOKEN must contain only printable non-whitespace ASCII"
        )
    if not isinstance(previous_auth_token_value, str) or not _is_bearer_credential_text(
        previous_auth_token_value
    ):
        raise ValueError(
            "CORPUS_SERVICE_AUTH_PREVIOUS_TOKEN must contain only printable "
            "non-whitespace ASCII"
        )
    auth_token = auth_token_value
    previous_auth_token = previous_auth_token_value
    if configured_url and len(auth_token) < 32:
        raise ValueError(
            "CORPUS_SERVICE_AUTH_TOKEN must be at least 32 characters when "
            "CORPUS_SERVICE_URL is configured"
        )
    if previous_auth_token and len(previous_auth_token) < 32:
        raise ValueError(
            "CORPUS_SERVICE_AUTH_PREVIOUS_TOKEN must be at least 32 characters "
            "when configured"
        )
    if previous_auth_token and previous_auth_token == auth_token:
        raise ValueError(
            "CORPUS_SERVICE_AUTH_PREVIOUS_TOKEN must differ from "
            "CORPUS_SERVICE_AUTH_TOKEN"
        )
    return CorpusServiceConfig(
        base_url=_corpus_service_base_url(
            configured_url or "http://127.0.0.1:8792"
        ),
        auth_token=auth_token,
        previous_auth_token=previous_auth_token,
        request_timeout_seconds=reader.float(
            "CORPUS_SERVICE_TIMEOUT_SECONDS",
            15.0,
            minimum=0.1,
        ),
        bind_host=reader.text("CORPUS_SERVICE_BIND_HOST", "127.0.0.1")
        or "127.0.0.1",
        port=reader.integer("CORPUS_SERVICE_PORT", 8792, minimum=1),
        max_active=reader.integer("CORPUS_SERVICE_MAX_ACTIVE", 4, minimum=1),
        max_pending=reader.integer("CORPUS_SERVICE_MAX_PENDING", 16, minimum=0),
        queue_timeout_seconds=reader.float(
            "CORPUS_SERVICE_QUEUE_TIMEOUT_SECONDS",
            10.0,
            minimum=0.1,
        ),
        example_candidate_limit=reader.integer(
            "CORPUS_SERVICE_EXAMPLE_CANDIDATE_LIMIT",
            500,
            minimum=1,
        ),
    )


def _corpus_service_base_url(value: str) -> str:
    cleaned = value.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "CORPUS_SERVICE_URL must be an HTTP(S) origin without credentials, "
            "path, query, or fragment"
        )
    return urlunsplit((parsed.scheme.lower(), parsed.netloc, "", "", ""))


def _load_definition_lookup_config(
    reader: _EnvReader,
    fallback: SenseFallbackProviderConfig,
) -> DefinitionLookupConfig:
    return DefinitionLookupConfig(
        enabled=reader.bool("DEFINITION_LOOKUP_ENABLED", True),
        model=reader.text("DEFINITION_LOOKUP_OLLAMA_MODEL", fallback.definition_model)
        or fallback.definition_model,
        base_url=reader.text("DEFINITION_LOOKUP_OLLAMA_BASE_URL", fallback.base_url)
        or fallback.base_url,
        timeout_seconds=reader.integer(
            "DEFINITION_LOOKUP_TIMEOUT_SECONDS",
            fallback.timeout_seconds,
            minimum=1,
        ),
        max_examples=reader.integer("DEFINITION_LOOKUP_MAX_EXAMPLES", 8, minimum=1),
        candidate_limit=reader.integer("DEFINITION_LOOKUP_CANDIDATE_LIMIT", 50, minimum=1),
        temperature=reader.float("DEFINITION_LOOKUP_TEMPERATURE", fallback.temperature),
        top_p=reader.float("DEFINITION_LOOKUP_TOP_P", fallback.top_p),
        top_k=reader.integer("DEFINITION_LOOKUP_TOP_K", fallback.top_k, minimum=1),
        seed=reader.integer("DEFINITION_LOOKUP_SEED", fallback.seed),
        num_predict=reader.integer(
            "DEFINITION_LOOKUP_NUM_PREDICT",
            fallback.num_predict,
            minimum=1,
        ),
        thinking=reader.bool("DEFINITION_LOOKUP_THINKING", fallback.definition_thinking),
    )


def _load_practice_config(reader: _EnvReader, paths: _RuntimePathConfig) -> PracticeConfig:
    runtime_dir = paths.runtime_root / "practice"
    return PracticeConfig(
        progress_deck_name=reader.text("EXERCISES_PROGRESS_DECK_NAME"),
        paths=PracticeRuntimePaths(
            runtime_dir=runtime_dir,
            database_path=reader.path("EXERCISES_DB_PATH", runtime_dir / "practice.sqlite3"),
            audio_dir=reader.path("EXERCISES_AUDIO_DIR", runtime_dir / "audio"),
        ),
        access=PracticeAccessConfig(
            enabled=reader.bool("EXERCISES_ENABLED", False),
            allowed_user_ids=reader.int_set("EXERCISES_ALLOWED_USER_IDS"),
            allowed_channel_ids=reader.int_set("EXERCISES_ALLOWED_CHANNEL_IDS"),
            default_timezone=reader.text("EXERCISES_DEFAULT_TIMEZONE", "UTC") or "UTC",
            default_drill_count=min(
                10,
                reader.integer("EXERCISES_DEFAULT_DRILL_COUNT", 5, minimum=1),
            ),
        ),
        llm=PracticeLLMConfig(
            provider=_practice_provider(reader.text("EXERCISES_LLM_PROVIDER", "disabled")),
            timeout_seconds=reader.float("EXERCISES_LLM_TIMEOUT_SECONDS", 120.0, minimum=1.0),
            persona_prompt=reader.text("EXERCISES_PERSONA_PROMPT"),
            ollama_base_url=reader.text("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/"),
            ollama_model=reader.text("OLLAMA_MODEL", "qwen3:14b") or "qwen3:14b",
            llama_cpp_base_url=reader.text(
                "LLAMA_CPP_BASE_URL",
                "http://127.0.0.1:8080/v1",
            ).rstrip("/"),
            llama_cpp_model=reader.text("LLAMA_CPP_MODEL", "gemma4-12b") or "gemma4-12b",
            llama_cpp_api_key=reader.text("LLAMA_CPP_API_KEY"),
        ),
        tts=PracticeTTSConfig(
            preload_enabled=reader.bool("EXERCISES_TTS_PRELOAD_ENABLED", False),
            preload_required=reader.bool("EXERCISES_TTS_PRELOAD_REQUIRED", False),
            preload_text=reader.text("EXERCISES_TTS_PRELOAD_TEXT", "\u4f60\u597d\u3002")
            or "\u4f60\u597d\u3002",
            stage_direction_max_chars=reader.integer(
                "EXERCISES_TTS_STAGE_DIRECTION_MAX_CHARS",
                32,
                minimum=0,
            ),
        ),
        sync=PracticeSyncConfig(
            sync_before_progress=reader.bool("EXERCISES_SYNC_BEFORE_PROGRESS", True),
            allow_stale_progress=reader.bool("EXERCISES_ALLOW_STALE_PROGRESS", False),
        ),
        reading_context=PracticeReadingContextConfig(
            enabled=reader.bool("EXERCISES_READING_CONTEXT_ENABLED", False),
            before=reader.integer("EXERCISES_READING_CONTEXT_BEFORE", 2, minimum=0),
            after=reader.integer("EXERCISES_READING_CONTEXT_AFTER", 2, minimum=0),
            consume_prepared_passages=reader.bool("EXERCISES_CONSUME_PREPARED_PASSAGES", True),
        ),
        idle_prefetch=PracticeIdlePrefetchConfig(
            enabled=reader.bool("EXERCISES_IDLE_PREFETCH_ENABLED", False),
            user_id=_optional_int(reader.text("EXERCISES_IDLE_PREFETCH_USER_ID")),
            interval_seconds=reader.integer("EXERCISES_IDLE_PREFETCH_INTERVAL_SECONDS", 1800, minimum=60),
            initial_delay_seconds=reader.integer(
                "EXERCISES_IDLE_PREFETCH_INITIAL_DELAY_SECONDS",
                1800,
                minimum=0,
            ),
            ready_threshold=reader.integer("EXERCISES_IDLE_PREFETCH_READY_THRESHOLD", 6, minimum=0),
            card_limit=reader.integer("EXERCISES_IDLE_PREFETCH_CARDS", 3, minimum=1),
            passages_per_card=reader.integer("EXERCISES_IDLE_PREFETCH_PER_CARD", 2, minimum=1),
            generate_questions=reader.bool("EXERCISES_PASSAGE_PREFETCH_QUESTIONS", False),
        ),
        writing=PracticeWritingConfig(
            target_register=_practice_register(
                reader.lowered("EXERCISES_WRITING_TARGET_REGISTER", "formal")
            ),
            register_grading_enabled=reader.bool(
                "EXERCISES_WRITING_REGISTER_GRADING_ENABLED",
                True,
            ),
        ),
        ui=PracticeUIConfig(
            default_locale=_practice_locale(reader.text("EXERCISES_UI_LOCALE", "zh")),
            locale_overrides=_practice_locale_overrides(
                reader.text("EXERCISES_UI_LOCALE_OVERRIDES")
            ),
        ),
    )


def _load_tts_config(reader: _EnvReader, paths: _RuntimePathConfig) -> TtsConfig:
    backend = reader.text("INDEXTTS_BACKEND", "worker")
    if backend not in {"worker", "service"}:
        raise ValueError("INDEXTTS_BACKEND must be worker or service")
    service_url = reader.text("TTS_SERVICE_BASE_URL")
    service_key = reader.text("TTS_SERVICE_API_KEY")
    service_key_file = reader.text("TTS_SERVICE_API_KEY_FILE")
    service_identity = reader.text("TTS_SERVICE_ENGINE_IDENTITY")
    service_timeout = reader.float("TTS_SERVICE_TIMEOUT_SECONDS", 180.0, minimum=0.1)
    if service_key_file:
        if service_key:
            raise ValueError("Set only one of TTS_SERVICE_API_KEY and TTS_SERVICE_API_KEY_FILE")
        service_key = Path(service_key_file).read_text(encoding="utf-8").strip()
        if not service_key:
            raise ValueError("TTS_SERVICE_API_KEY_FILE must contain a nonempty credential")
    service = None
    if backend == "service":
        service = TtsServiceSettings(service_url, service_key, service_timeout)
        validate_engine_identity(service_identity)
    elif service_url or service_key or service_key_file or service_identity:
        raise ValueError("TTS service settings require INDEXTTS_BACKEND=service")
    indextts_dir = reader.path("INDEXTTS_DIR", paths.workspace_root / "external" / "index-tts")
    checkpoint = reader.text("INDEXTTS_CHECKPOINT_DIR")
    ffmpeg_path = reader.text("FFMPEG_PATH", shutil.which("ffmpeg") or "")
    model_revision = validate_immutable_revision(
        "INDEXTTS_MODEL_REVISION",
        reader.exact("INDEXTTS_MODEL_REVISION", DEFAULT_INDEXTTS_MODEL_REVISION),
    )
    source_revision = validate_immutable_revision(
        "INDEXTTS_SOURCE_REVISION",
        reader.exact("INDEXTTS_SOURCE_REVISION", DEFAULT_INDEXTTS_SOURCE_REVISION),
    )
    return TtsConfig(
        indextts_backend=backend,
        service=service,
        service_engine_identity=service_identity,
        indextts_enabled=reader.text("INDEXTTS_ENABLED", "auto") or "auto",
        indextts_dir=indextts_dir,
        indextts_checkpoint_dir=Path(checkpoint) if checkpoint else indextts_dir / "checkpoints",
        reference_wav=reader.path("REFERENCE_WAV", paths.data_dir / "audio" / "reference.wav"),
        indextts_model_repo=reader.text(
            "INDEXTTS_MODEL_REPO",
            DEFAULT_INDEXTTS_MODEL_REPO,
        )
        or DEFAULT_INDEXTTS_MODEL_REPO,
        indextts_model_revision=model_revision,
        indextts_source_revision=source_revision,
        indextts_required_files=reader.csv_tuple(
            "INDEXTTS_REQUIRED_FILES",
            DEFAULT_REQUIRED_CHECKPOINT_FILES,
        ),
        indextts_use_fp16=reader.bool("INDEXTTS_USE_FP16", False),
        indextts_use_cuda_kernel=reader.bool("INDEXTTS_USE_CUDA_KERNEL", False),
        indextts_use_deepspeed=reader.bool("INDEXTTS_USE_DEEPSPEED", False),
        indextts_debug=reader.bool("INDEXTTS_DEBUG", False),
        indextts_worker_url=reader.text(
            "INDEXTTS_WORKER_URL",
            "http://127.0.0.1:8791",
        )
        or "http://127.0.0.1:8791",
        indextts_worker_bind_host=reader.text(
            "INDEXTTS_WORKER_BIND_HOST",
            "127.0.0.1",
        )
        or "127.0.0.1",
        indextts_worker_port=reader.integer(
            "INDEXTTS_WORKER_PORT",
            8791,
            minimum=1,
        ),
        indextts_worker_timeout_seconds=reader.float(
            "INDEXTTS_WORKER_TIMEOUT_SECONDS",
            180.0,
            minimum=0.1,
        ),
        indextts_worker_max_pending=reader.integer(
            "INDEXTTS_WORKER_MAX_PENDING",
            4,
            minimum=0,
        ),
        indextts_worker_queue_timeout_seconds=reader.float(
            "INDEXTTS_WORKER_QUEUE_TIMEOUT_SECONDS",
            30.0,
            minimum=0.1,
        ),
        edge_fallback_enabled=reader.bool("INDEXTTS_EDGE_FALLBACK", True),
        chinese_sentence_edge_fallback_enabled=reader.bool(
            "CHINESE_SENTENCE_EDGE_FALLBACK",
            False,
        ),
        edge_timeout_seconds=reader.float("EDGE_TTS_TIMEOUT_SECONDS", 30.0, minimum=0.1),
        chinese_edge_tts_voice=reader.text("CHINESE_EDGE_TTS_VOICE", DEFAULT_CHINESE_VOICE)
        or DEFAULT_CHINESE_VOICE,
        japanese_edge_tts_voice=reader.text("JAPANESE_EDGE_TTS_VOICE", DEFAULT_JAPANESE_VOICE)
        or DEFAULT_JAPANESE_VOICE,
        ffmpeg_path=ffmpeg_path or None,
    )


def _load_dictionary_config(reader: _EnvReader, paths: _RuntimePathConfig) -> DictionaryConfig:
    dictionary_dir = paths.data_dir / "dictionaries"
    return DictionaryConfig(
        cedict_path=reader.path("CEDICT_PATH", dictionary_dir / "cedict_ts.u8"),
        unihan_zip_path=reader.path("UNIHAN_ZIP_PATH", dictionary_dir / "Unihan.zip"),
        unihan_download_timeout_seconds=reader.float(
            "UNIHAN_DOWNLOAD_TIMEOUT_SECONDS",
            60.0,
            minimum=0.1,
        ),
        wiktionary_cache_path=reader.path(
            "WIKTIONARY_CACHE_PATH",
            paths.runtime_root / "cache" / "wiktionary_cache.json",
        ),
        wiktionary_timeout_seconds=reader.float(
            "WIKTIONARY_TIMEOUT_SECONDS",
            15.0,
            minimum=0.1,
        ),
        wiktionary_user_agent=reader.text(
            "WIKTIONARY_USER_AGENT",
            "ChineseAnkiBuilder/0.2",
        ) or "ChineseAnkiBuilder/0.2",
        kaikki_verify_ssl=reader.bool("KAIKKI_VERIFY_SSL", True),
        kaikki_timeout_seconds=reader.float("KAIKKI_TIMEOUT_SECONDS", 20.0, minimum=0.1),
    )


def _load_tatoeba_config(reader: _EnvReader, paths: _RuntimePathConfig) -> TatoebaConfig:
    cache_dir = paths.runtime_root / "cache"
    return TatoebaConfig(
        result_cache_path=reader.path("TATOEBA_CACHE_PATH", cache_dir / "tatoeba_cache.json"),
        sentence_cache_path=reader.path(
            "TATOEBA_SENTENCE_CACHE_PATH",
            cache_dir / "tatoeba_sentence_cache.json",
        ),
        api_url=reader.text("TATOEBA_API_URL", DEFAULT_TATOEBA_URL) or DEFAULT_TATOEBA_URL,
        request_delay_seconds=reader.float("TATOEBA_REQUEST_DELAY_SECONDS", 0.5, minimum=0.0),
        request_timeout_seconds=reader.float("TATOEBA_REQUEST_TIMEOUT_SECONDS", 15.0, minimum=0.1),
        max_sentences=reader.integer("TATOEBA_MAX_SENTENCES", 20, minimum=1),
        max_tag_attempts=reader.integer("TATOEBA_MAX_TAG_ATTEMPTS", 10, minimum=1),
        hanlp_model=reader.text("TATOEBA_HANLP_MODEL", DEFAULT_HANLP_MODEL) or DEFAULT_HANLP_MODEL,
    )


def _load_sense_match_config(reader: _EnvReader) -> SenseMatchConfig:
    return SenseMatchConfig(
        model=reader.text("SENSE_MATCH_LLM_MODEL", DEFAULT_SENSE_MATCH_MODEL) or DEFAULT_SENSE_MATCH_MODEL,
        base_url=reader.text("SENSE_MATCH_OLLAMA_BASE_URL", reader.text("OLLAMA_BASE_URL", "http://localhost:11434"))
        or "http://localhost:11434",
        timeout_seconds=reader.integer(
            "SENSE_MATCH_TIMEOUT_SECONDS",
            DEFAULT_SENSE_MATCH_TIMEOUT_SECONDS,
            minimum=1,
        ),
    )


def _optional_int(value: str) -> int | None:
    try:
        return int(value) if value else None
    except ValueError:
        return None


def _optional_discord_id(value: str, name: str) -> int | None:
    cleaned = value.strip()
    if not cleaned:
        return None
    if not cleaned.isascii() or not cleaned.isdigit() or not 15 <= len(cleaned) <= 20:
        raise ValueError(f"{name} must be a 15-20 digit Discord snowflake")
    return int(cleaned)


def _practice_provider(value: str) -> str:
    name = value.strip().casefold() or "disabled"
    normalized = {"llamacpp": "llama_cpp", "llama.cpp": "llama_cpp"}.get(name, name)
    return normalized if normalized in {"disabled", "ollama", "llama_cpp"} else "disabled"


def _practice_register(value: str) -> str:
    return value if value in {"formal", "neutral", "spoken"} else "formal"


def _practice_locale(value: str) -> str:
    cleaned = value.strip().casefold().replace("_", "-")
    if cleaned in {"en", "en-us", "en-gb", "english"}:
        return "en"
    return "zh"


def _practice_locale_overrides(value: str) -> dict[int, str]:
    overrides: dict[int, str] = {}
    for raw_part in value.split(","):
        part = raw_part.strip()
        separator = ":" if ":" in part else "=" if "=" in part else ""
        if not separator:
            continue
        raw_user_id, raw_locale = (piece.strip() for piece in part.split(separator, 1))
        if raw_user_id.isdigit():
            overrides[int(raw_user_id)] = _practice_locale(raw_locale)
    return overrides
