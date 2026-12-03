from __future__ import annotations

from pathlib import Path
import unittest

from anki_builder_app.content.auto_split.config import (
    AutoSplitExposureMode,
    SenseAutoSplitConfig,
)


class SenseAutoSplitConfigTests(unittest.TestCase):
    def test_disabled_defaults_need_no_runtime_dependencies(self) -> None:
        source = {1}
        config = SenseAutoSplitConfig(False, source, "", None)  # type: ignore[arg-type]
        source.add(2)

        self.assertFalse(config.enabled)
        self.assertEqual(config.allowed_user_ids, frozenset({1}))
        self.assertEqual(config.cache_max_entries, 256)
        self.assertIs(config.exposure_mode, AutoSplitExposureMode.DISABLED)

    def test_enabled_config_requires_dedicated_endpoint_and_artifact(self) -> None:
        with self.assertRaisesRegex(ValueError, "OLLAMA_BASE_URL"):
            SenseAutoSplitConfig(
                True,
                frozenset({1}),
                "",
                Path("model"),
                exposure_mode=AutoSplitExposureMode.ALLOWLIST,
            )
        with self.assertRaisesRegex(ValueError, "HANLP_MODEL_PATH"):
            SenseAutoSplitConfig(
                True,
                frozenset({1}),
                "http://ollama",
                None,
                exposure_mode=AutoSplitExposureMode.ALLOWLIST,
            )
        with self.assertRaisesRegex(ValueError, "positive"):
            SenseAutoSplitConfig(False, frozenset(), "", None, 0)

    def test_exposure_mode_is_explicit_and_fail_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "non-disabled exposure"):
            SenseAutoSplitConfig(
                True,
                frozenset({1}),
                "http://ollama",
                Path("model"),
            )
        config = SenseAutoSplitConfig(
            True,
            frozenset(),
            "http://ollama",
            Path("model"),
            exposure_mode=AutoSplitExposureMode.ALL_AUTHORIZED,
        )
        self.assertIs(config.exposure_mode, AutoSplitExposureMode.ALL_AUTHORIZED)


if __name__ == "__main__":
    unittest.main()
