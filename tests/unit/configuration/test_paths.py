"""Tests for typed runtime filesystem path policy."""

from __future__ import annotations

import unittest
from pathlib import Path

from anki_builder_app.configuration.paths import RuntimePathConfig


class RuntimePathConfigTests(unittest.TestCase):
    def test_profile_paths_sanitize_components_and_stay_under_runtime_root(
        self,
    ) -> None:
        paths = _runtime_paths()

        self.assertEqual(
            paths.profile_runtime_dir(" user/id ", "ja pan", "template/v1"),
            Path("/tmp/anki-runtime/profiles/user-id/ja-pan/template-v1"),
        )
        self.assertEqual(
            paths.profile_runtime_dir("../", " / ", "template/v1"),
            Path("/tmp/anki-runtime/profiles/default/default/template-v1"),
        )
        self.assertEqual(
            paths.profile_cache_dir("user"),
            Path("/tmp/anki-runtime/profiles/user/cache"),
        )
        self.assertEqual(
            paths.profile_media_dir("user", "japanese"),
            Path("/tmp/anki-runtime/profiles/user/japanese/media"),
        )
        self.assertEqual(
            paths.profile_sense_fallback_cache_path(
                "user",
                "japanese",
                "template/v1",
            ),
            Path(
                "/tmp/anki-runtime/profiles/user/japanese/"
                "template-v1/cache/sense_fallback_cache.json"
            ),
        )
        self.assertEqual(
            paths.profile_sense_auto_split_cache_path(
                "user",
                "japanese",
                "template/v1",
            ),
            Path(
                "/tmp/anki-runtime/profiles/user/japanese/"
                "template-v1/cache/sense_auto_split_cache.json"
            ),
        )


def _runtime_paths() -> RuntimePathConfig:
    root = Path("/workspace")
    runtime_root = Path("/tmp/anki-runtime")
    return RuntimePathConfig(
        workspace_root=root,
        data_dir=root / "data",
        runtime_root=runtime_root,
        media_dir=runtime_root / "media",
        default_image_map_json=root / "data" / "image_map.json",
    )


if __name__ == "__main__":
    unittest.main()
