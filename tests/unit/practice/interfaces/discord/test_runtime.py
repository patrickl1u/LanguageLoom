"""Tests for the Discord practice runtime boundary."""

from __future__ import annotations

from types import SimpleNamespace
import unittest

from anki_builder_app.composition import DiscordRequestContext
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.practice.application.service import PracticeService
from anki_builder_app.practice.bootstrap.config import PracticeConfig
from anki_builder_app.practice.infrastructure.audio.service import PracticeAudioService
from anki_builder_app.practice.infrastructure.audio.tts import PracticeTTSService
from anki_builder_app.practice.infrastructure.persistence.activity_log import PracticeActivityLog
from anki_builder_app.practice.interfaces.discord.runtime import (
    PracticeDiscordRuntime,
    practice_text_from_interaction,
)


class PracticeDiscordRuntimeTests(unittest.TestCase):
    def test_runtime_resolves_only_command_level_dependencies(self) -> None:
        config = load_app_config(
            values={
                "EXERCISES_ALLOWED_USER_IDS": "10",
                "EXERCISES_ALLOWED_CHANNEL_IDS": "20",
                "EXERCISES_UI_LOCALE": "en",
                "EXERCISES_UI_LOCALE_OVERRIDES": "10:zh",
            }
        ).practice
        service = SimpleNamespace()
        activity_log = SimpleNamespace()
        audio = SimpleNamespace()
        tts = SimpleNamespace()
        container = FakeContainer(
            {
                PracticeConfig: config,
                PracticeService: service,
                PracticeActivityLog: activity_log,
                PracticeAudioService: audio,
                PracticeTTSService: tts,
            }
        )

        runtime = PracticeDiscordRuntime.from_container(
            container,
            DiscordRequestContext(user_id=10),
        )

        self.assertIs(runtime.config, config)
        self.assertIs(runtime.service, service)
        self.assertIs(runtime.activity_log, activity_log)
        self.assertIs(runtime.audio, audio)
        self.assertIs(runtime.tts, tts)
        self.assertEqual(
            container.context,
            {DiscordRequestContext: DiscordRequestContext(user_id=10)},
        )
        self.assertEqual(
            container.requests,
            [
                PracticeConfig,
                PracticeService,
                PracticeActivityLog,
                PracticeAudioService,
                PracticeTTSService,
            ],
        )
        self.assertTrue(runtime.allows(user_id=10, channel_id=20))
        self.assertFalse(runtime.allows(user_id=11, channel_id=20))
        self.assertFalse(runtime.allows(user_id=10, channel_id=21))
        self.assertEqual(runtime.text_for_user(10).locale, "zh")
        self.assertEqual(runtime.text_for_user(11).locale, "en")

    def test_interaction_text_requires_the_injected_bot_container(self) -> None:
        interaction = SimpleNamespace(client=SimpleNamespace(), user=SimpleNamespace(id=10))

        with self.assertRaisesRegex(RuntimeError, "injected app container"):
            practice_text_from_interaction(interaction)


class FakeContainer:
    def __init__(self, dependencies: dict[type, object]) -> None:
        self.dependencies = dependencies
        self.requests: list[type] = []
        self.context = None

    def __call__(self, context):
        self.context = context
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return None

    def get(self, dependency):
        self.requests.append(dependency)
        return self.dependencies[dependency]


if __name__ == "__main__":
    unittest.main()
