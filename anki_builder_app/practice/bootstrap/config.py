"""Configuration objects for Discord practice exercises."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PracticeRuntimePaths:
    """Writable practice runtime paths."""

    runtime_dir: Path
    database_path: Path
    audio_dir: Path


@dataclass(frozen=True)
class PracticeAccessConfig:
    """Discord practice access and command-registration settings."""

    enabled: bool
    allowed_user_ids: frozenset[int]
    allowed_channel_ids: frozenset[int]
    default_timezone: str
    default_drill_count: int


@dataclass(frozen=True)
class PracticeLLMConfig:
    """Practice text-generation provider settings."""

    provider: str
    timeout_seconds: float
    persona_prompt: str
    ollama_base_url: str
    ollama_model: str
    llama_cpp_base_url: str
    llama_cpp_model: str
    llama_cpp_api_key: str


@dataclass(frozen=True)
class PracticeTTSConfig:
    """Practice TTS startup and presentation settings."""

    preload_enabled: bool
    preload_required: bool
    preload_text: str
    stage_direction_max_chars: int


@dataclass(frozen=True)
class PracticeSyncConfig:
    """Practice progress sync settings."""

    sync_before_progress: bool
    allow_stale_progress: bool


@dataclass(frozen=True)
class PracticeReadingContextConfig:
    """Practice reading-context retrieval settings."""

    enabled: bool
    before: int
    after: int
    consume_prepared_passages: bool


@dataclass(frozen=True)
class PracticeIdlePrefetchConfig:
    """Background idle-prefetch loop settings."""

    enabled: bool
    user_id: int | None
    interval_seconds: int
    initial_delay_seconds: int
    ready_threshold: int
    card_limit: int
    passages_per_card: int
    generate_questions: bool


@dataclass(frozen=True)
class PracticeWritingConfig:
    """Practice writing-drill settings."""

    target_register: str
    register_grading_enabled: bool


@dataclass(frozen=True)
class PracticeUIConfig:
    """Practice Discord UI localization settings."""

    default_locale: str
    locale_overrides: dict[int, str]


@dataclass(frozen=True)
class PracticeConfig:
    """Complete practice runtime configuration."""

    progress_deck_name: str
    paths: PracticeRuntimePaths
    access: PracticeAccessConfig
    llm: PracticeLLMConfig
    tts: PracticeTTSConfig
    sync: PracticeSyncConfig
    reading_context: PracticeReadingContextConfig
    idle_prefetch: PracticeIdlePrefetchConfig
    writing: PracticeWritingConfig
    ui: PracticeUIConfig
