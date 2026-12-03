"""Tests for the staging Auto-Split proposal-cache maintenance command."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.configuration.runtime import load_app_config
from scripts.clear_auto_split_proposal_cache import (
    clear_authorized_canary_caches,
)


class ClearAutoSplitProposalCacheTests(unittest.TestCase):
    def test_clears_only_exact_enabled_canary_user_profiles(self) -> None:
        with TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            allowed = _cache_path(runtime_root, "discord-123-chinese")
            unrelated = _cache_path(runtime_root, "discord-999-chinese")
            for path in (allowed, unrelated):
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({"opaque": {"status": "ready"}}), encoding="utf-8")
            config = _config(runtime_root, environment="staging", users="123,456")

            cleared = clear_authorized_canary_caches(
                config,
                expected_user_ids=frozenset({123, 456}),
            )

            self.assertEqual(cleared, (allowed,))
            self.assertEqual(json.loads(allowed.read_text(encoding="utf-8")), {})
            self.assertIn("opaque", json.loads(unrelated.read_text(encoding="utf-8")))

    def test_refuses_non_staging_disabled_or_mismatched_user_set(self) -> None:
        with TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            cases = (
                (_config(runtime_root, environment="prod", users="123"), {123}, "staging-only"),
                (_config(runtime_root, environment="staging", users=""), {123}, "not enabled"),
                (_config(runtime_root, environment="staging", users="123"), {456}, "do not match"),
            )
            for config, users, message in cases:
                with self.subTest(message=message), self.assertRaisesRegex(RuntimeError, message):
                    clear_authorized_canary_caches(
                        config,
                        expected_user_ids=frozenset(users),
                    )


def _cache_path(runtime_root: Path, profile_id: str) -> Path:
    return (
        runtime_root
        / "profiles"
        / profile_id
        / "chinese"
        / "chinese-vocab-v1"
        / "cache"
        / "sense_auto_split_cache.json"
    )


def _config(runtime_root: Path, *, environment: str, users: str):
    return load_app_config(
        values={
            "ANKI_BUILDER_ENV": environment,
            "ANKI_BUILDER_RUNTIME_DIR": str(runtime_root),
            "SENSE_AUTO_SPLIT_ENABLED": "true" if users else "false",
            "SENSE_AUTO_SPLIT_ALLOWED_USER_IDS": users,
            "SENSE_AUTO_SPLIT_OLLAMA_BASE_URL": (
                "http://ollama.invalid" if users else ""
            ),
            "SENSE_AUTO_SPLIT_HANLP_MODEL_PATH": (
                "/tmp/hanlp-model" if users else ""
            ),
        }
    )


if __name__ == "__main__":
    unittest.main()
