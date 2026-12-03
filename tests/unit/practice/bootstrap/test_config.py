"""Tests for practice exercise configuration."""

from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import patch

from anki_builder_app.configuration.runtime import load_app_config


class PracticeConfigTests(unittest.TestCase):
    def test_exercises_are_disabled_by_default(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            config = load_app_config().practice

        self.assertFalse(config.access.enabled)
        self.assertEqual(config.llm.provider, "disabled")
        self.assertFalse(config.tts.preload_enabled)
        self.assertEqual(config.access.default_drill_count, 5)
        self.assertTrue(config.reading_context.consume_prepared_passages)
        self.assertEqual(config.ui.default_locale, "zh")
        self.assertEqual(config.ui.locale_overrides, {})

    def test_exercises_use_explicit_env_and_safe_bounds(self) -> None:
        with patch.dict(
            "os.environ",
            {
                "ANKI_BUILDER_RUNTIME_DIR": "/tmp/anki-builder",
                "EXERCISES_ENABLED": "true",
                "EXERCISES_LLM_PROVIDER": "llamacpp",
                "EXERCISES_DEFAULT_DRILL_COUNT": "999",
                "EXERCISES_ALLOWED_USER_IDS": "10, bad, 20",
                "EXERCISES_ALLOWED_CHANNEL_IDS": "30",
                "EXERCISES_TTS_PRELOAD_ENABLED": "true",
                "EXERCISES_IDLE_PREFETCH_ENABLED": "true",
                "EXERCISES_IDLE_PREFETCH_USER_ID": "10",
                "EXERCISES_CONSUME_PREPARED_PASSAGES": "false",
                "EXERCISES_UI_LOCALE": "english",
                "EXERCISES_UI_LOCALE_OVERRIDES": "10:zh-Hans,20=en-US,bad:en,30:invalid",
            },
            clear=True,
        ):
            config = load_app_config().practice

        self.assertTrue(config.access.enabled)
        self.assertEqual(config.llm.provider, "llama_cpp")
        self.assertEqual(config.access.default_drill_count, 10)
        self.assertEqual(config.access.allowed_user_ids, frozenset({10, 20}))
        self.assertEqual(config.access.allowed_channel_ids, frozenset({30}))
        self.assertTrue(config.tts.preload_enabled)
        self.assertTrue(config.idle_prefetch.enabled)
        self.assertEqual(config.idle_prefetch.user_id, 10)
        self.assertEqual(config.paths.database_path, Path("/tmp/anki-builder/practice/practice.sqlite3"))
        self.assertFalse(config.reading_context.consume_prepared_passages)
        self.assertEqual(config.ui.default_locale, "en")
        self.assertEqual(config.ui.locale_overrides, {10: "zh", 20: "en", 30: "zh"})

if __name__ == "__main__":
    unittest.main()
