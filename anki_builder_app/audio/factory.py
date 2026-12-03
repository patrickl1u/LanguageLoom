"""Explicit construction of configured language audio services."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from anki_builder_app.audio.cache import AudioCache
from anki_builder_app.audio.chinese.pipeline import (
    ChineseAudioPipeline,
    ChineseTtsSettings,
)
from anki_builder_app.languages.chinese.audio import ChineseAudioAdapter
from anki_builder_app.languages.ja.audio import JapaneseAudioAdapter
from anki_builder_app.languages.registry import (
    LanguageRegistry,
    create_default_language_registry,
)
from anki_builder_app.libs.tts.edge_tts import (
    EdgeTtsClient,
    EdgeTtsEngine,
    EdgeTtsSettings,
)
from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.libs.tts.indextts import (
    IndexTtsBackend,
    IndexTtsEngine,
    IndexTtsSettings,
)
from anki_builder_app.libs.tts.indextts_worker import (
    IndexTtsWorkerClient,
    IndexTtsWorkerSettings,
)
from anki_builder_app.libs.tts.service import TtsServiceClient, TtsServiceSettings
from anki_builder_app.libs.tts.service_backend import IndexTtsServiceBackend


class TtsRuntimeConfig(Protocol):
    """Typed configuration required to construct language audio adapters."""

    @property
    def indextts_backend(self) -> str: ...

    @property
    def service(self) -> TtsServiceSettings | None: ...

    @property
    def service_engine_identity(self) -> str: ...

    @property
    def indextts_enabled(self) -> str: ...

    @property
    def indextts_dir(self) -> Path: ...

    @property
    def indextts_checkpoint_dir(self) -> Path: ...

    @property
    def reference_wav(self) -> Path: ...

    @property
    def indextts_model_repo(self) -> str: ...

    @property
    def indextts_model_revision(self) -> str: ...

    @property
    def indextts_source_revision(self) -> str: ...

    @property
    def indextts_required_files(self) -> tuple[str, ...]: ...

    @property
    def indextts_use_fp16(self) -> bool: ...

    @property
    def indextts_use_cuda_kernel(self) -> bool: ...

    @property
    def indextts_use_deepspeed(self) -> bool: ...

    @property
    def indextts_debug(self) -> bool: ...

    @property
    def indextts_worker_url(self) -> str: ...

    @property
    def indextts_worker_timeout_seconds(self) -> float: ...

    @property
    def edge_fallback_enabled(self) -> bool: ...

    @property
    def chinese_sentence_edge_fallback_enabled(self) -> bool: ...

    @property
    def edge_timeout_seconds(self) -> float: ...

    @property
    def chinese_edge_tts_voice(self) -> str: ...

    @property
    def japanese_edge_tts_voice(self) -> str: ...

    @property
    def ffmpeg_path(self) -> str | None: ...


def create_configured_audio_registry(
    config: TtsRuntimeConfig,
    edge_engine: EdgeTtsEngine,
    index_backend: IndexTtsBackend,
) -> LanguageRegistry:
    """Return language support backed by explicitly configured TTS engines."""

    chinese_audio = ChineseAudioAdapter(
        create_chinese_audio_pipeline(config, edge_engine, index_backend)
    )
    japanese_audio = JapaneseAudioAdapter(
        edge_engine,
        voice=config.japanese_edge_tts_voice,
        ffmpeg_path=config.ffmpeg_path,
        cache=AudioCache(),
    )
    return create_default_language_registry(chinese_audio, japanese_audio)


def create_chinese_audio_pipeline(
    config: TtsRuntimeConfig,
    edge_engine: EdgeTtsEngine,
    index_backend: IndexTtsBackend,
) -> ChineseAudioPipeline:
    """Return a configured Chinese TTS pipeline for app or script bootstraps."""

    return ChineseAudioPipeline(
        index_backend,
        edge_engine,
        ChineseTtsSettings(
            edge_fallback_enabled=config.edge_fallback_enabled,
            sentence_edge_fallback_enabled=(
                config.chinese_sentence_edge_fallback_enabled
            ),
            edge_voice=config.chinese_edge_tts_voice,
            ffmpeg_path=config.ffmpeg_path,
        ),
        AudioCache(),
    )


def create_local_index_tts_engine(config: TtsRuntimeConfig) -> IndexTtsEngine:
    """Construct the local model owner for the dedicated worker process."""

    return IndexTtsEngine(
        IndexTtsSettings(
            mode=config.indextts_enabled,
            install_dir=config.indextts_dir,
            checkpoint_dir=config.indextts_checkpoint_dir,
            reference_wav=config.reference_wav,
            model_repo=config.indextts_model_repo,
            model_revision=config.indextts_model_revision,
            source_revision=config.indextts_source_revision,
            required_checkpoint_files=config.indextts_required_files,
            use_fp16=config.indextts_use_fp16,
            use_cuda_kernel=config.indextts_use_cuda_kernel,
            use_deepspeed=config.indextts_use_deepspeed,
            debug=config.indextts_debug,
        )
    )


def create_index_tts_backend(
    config: TtsRuntimeConfig,
    http_client: ExternalHttpClient,
) -> IndexTtsBackend:
    """Construct the explicitly selected boundary without provider fallback."""

    if config.indextts_backend == "service":
        if config.service is None:
            raise ValueError("TTS service settings are required")
        return IndexTtsServiceBackend(
            TtsServiceClient(config.service, http_client),
            engine_identity=config.service_engine_identity,
            mode=config.indextts_enabled,
        )
    if config.indextts_backend != "worker":
        raise ValueError("Unknown IndexTTS backend")

    return IndexTtsWorkerClient(
        IndexTtsWorkerSettings(
            mode=config.indextts_enabled,
            worker_url=config.indextts_worker_url,
            timeout_seconds=config.indextts_worker_timeout_seconds,
            reference_wav=config.reference_wav,
            model_repo=config.indextts_model_repo,
            model_revision=config.indextts_model_revision,
            source_revision=config.indextts_source_revision,
        ),
        http_client,
    )


def create_edge_tts_engine(
    config: TtsRuntimeConfig,
    client: EdgeTtsClient,
) -> EdgeTtsEngine:
    """Return the configured Edge engine for one explicit client."""

    return EdgeTtsEngine(
        EdgeTtsSettings(timeout_seconds=config.edge_timeout_seconds),
        client,
    )
