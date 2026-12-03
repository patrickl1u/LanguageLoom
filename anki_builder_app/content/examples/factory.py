"""Factories for configured external example sources."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from anki_builder_app.content.llm.ollama import ExternalHttpOllamaClient
from anki_builder_app.external.http import ExternalHttpClient

from .hanlp_tatoeba import TatoebaExampleSource, TatoebaSettings
from .sense_matcher import OllamaSenseMatcher, SenseMatcherSettings


class TatoebaRuntimeConfig(Protocol):
    """Configuration shape required to construct a Tatoeba source."""

    @property
    def result_cache_path(self) -> Path: ...

    @property
    def sentence_cache_path(self) -> Path: ...

    @property
    def api_url(self) -> str: ...

    @property
    def request_delay_seconds(self) -> float: ...

    @property
    def request_timeout_seconds(self) -> float: ...

    @property
    def max_sentences(self) -> int: ...

    @property
    def max_tag_attempts(self) -> int: ...

    @property
    def hanlp_model(self) -> str: ...


class SenseMatchRuntimeConfig(Protocol):
    """Configuration shape required to construct a sense matcher."""

    @property
    def model(self) -> str: ...

    @property
    def base_url(self) -> str: ...

    @property
    def timeout_seconds(self) -> int: ...


def create_configured_tatoeba_source(
    config: TatoebaRuntimeConfig,
    http_client: ExternalHttpClient,
) -> TatoebaExampleSource:
    """Return a Tatoeba source from centrally parsed runtime configuration."""

    return TatoebaExampleSource(
        TatoebaSettings(
            result_cache_path=config.result_cache_path,
            sentence_cache_path=config.sentence_cache_path,
            api_url=config.api_url,
            request_delay_seconds=config.request_delay_seconds,
            request_timeout_seconds=config.request_timeout_seconds,
            max_sentences=config.max_sentences,
            max_tag_attempts=config.max_tag_attempts,
            hanlp_model=config.hanlp_model,
        ),
        http_client,
    )


def create_configured_sense_matcher(
    config: SenseMatchRuntimeConfig,
    http_client: ExternalHttpClient,
    *,
    model: str = "",
) -> OllamaSenseMatcher:
    """Return a sense matcher from central settings and an explicit model override."""

    return OllamaSenseMatcher(
        SenseMatcherSettings(
            model=model.strip() or config.model,
            timeout_seconds=config.timeout_seconds,
        ),
        ExternalHttpOllamaClient(config.base_url, http_client),
    )
