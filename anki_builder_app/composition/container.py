"""Dishka container factory for production wiring."""

from __future__ import annotations

from typing import TypeAlias

from dishka import Container, Provider, make_container

from anki_builder_app.configuration.runtime import AppConfig
from anki_builder_app.content.translation.languages import TranslationLanguage


ApplicationProviders: TypeAlias = tuple[Provider, ...]


def create_app_container(
    config: AppConfig, *,
    extra_translation_languages: tuple[TranslationLanguage, ...] = (),
    providers: ApplicationProviders = (),
) -> Container:
    """Return the application-scoped Dishka container."""

    from .administration_provider import AdministrationProvider
    from .app_provider import AppProvider
    from .audio_provider import AudioProvider
    from .audio_refresh_provider import AudioRefreshProvider
    from .auto_split_provider import AutoSplitProvider
    from .card_example_provider import CardExampleProvider
    from .card_workflow_provider import CardWorkflowProvider
    from .content_provider import ContentProvider
    from .edit_learning_provider import EditLearningProvider
    from .practice_provider import PracticeProvider
    from .profile_provider import ProfileProvider
    from .registry_provider import RegistryProvider
    from .web_provider import WebProvider

    return make_container(
        AdministrationProvider(),
        AudioProvider(extra_translation_languages),
        AutoSplitProvider(),
        CardWorkflowProvider(),
        CardExampleProvider(),
        ContentProvider(),
        EditLearningProvider(),
        PracticeProvider(),
        ProfileProvider(),
        RegistryProvider(),
        WebProvider(),
        AppProvider(),
        AudioRefreshProvider(),
        *providers,
        context={AppConfig: config},
    )
