"""Tests for the staging-only Chinese TTS smoke command."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.audio.models import AudioResult
from anki_builder_app.configuration.runtime import load_app_config
from scripts.smoke_chinese_tts import (
    _staging_smoke_config,
    run_smoke,
)


class SmokeChineseTtsTests(unittest.TestCase):
    def test_uses_uncached_chinese_provider_and_checks_readiness_twice(self) -> None:
        backend = Mock()
        backend.load_model.return_value = backend
        observed_dirs: list[Path] = []

        def synthesize(request) -> AudioResult:
            self.assertEqual(request.language_id, "zh")
            self.assertEqual(request.role.value, "sentence")
            self.assertTrue(request.force_refresh)
            output_dir = Path(request.output_dir)
            observed_dirs.append(output_dir)
            output = output_dir / "smoke.mp3"
            output.write_bytes(b"valid-mp3")
            return AudioResult("[sound:smoke.mp3]", output)

        audio_service = Mock()
        audio_service.synthesize.side_effect = synthesize
        with TemporaryDirectory() as temp_dir, patch(
            "scripts.smoke_chinese_tts._validate_mp3"
        ) as validate:
            byte_count = run_smoke(
                audio_service=audio_service,
                backend=backend,
                tts_config=load_app_config(values={}).tts,
                temp_root=Path(temp_dir),
            )

            self.assertEqual(byte_count, len(b"valid-mp3"))
            self.assertEqual(backend.load_model.call_count, 2)
            self.assertFalse(observed_dirs[0].exists())
            validate.assert_called_once()

    def test_worker_unavailability_fails_before_synthesis(self) -> None:
        backend = Mock()
        backend.load_model.return_value = None
        audio_service = Mock()
        with TemporaryDirectory() as temp_dir, self.assertRaisesRegex(
            RuntimeError,
            "not ready before",
        ):
            run_smoke(
                audio_service=audio_service,
                backend=backend,
                tts_config=load_app_config(values={}).tts,
                temp_root=Path(temp_dir),
            )
        audio_service.synthesize.assert_not_called()

    def test_worker_loss_after_synthesis_fails_and_removes_smoke_directory(
        self,
    ) -> None:
        backend = Mock()
        backend.load_model.side_effect = [backend, None]
        observed_dirs: list[Path] = []

        def synthesize(request) -> AudioResult:
            output_dir = Path(request.output_dir)
            observed_dirs.append(output_dir)
            output = output_dir / "smoke.mp3"
            output.write_bytes(b"valid-mp3")
            return AudioResult("[sound:smoke.mp3]", output)

        audio_service = Mock()
        audio_service.synthesize.side_effect = synthesize
        with TemporaryDirectory() as temp_dir, patch(
            "scripts.smoke_chinese_tts._validate_mp3"
        ) as validate:
            root = Path(temp_dir)
            with self.assertRaisesRegex(RuntimeError, "not ready after synthesis"):
                run_smoke(
                    audio_service=audio_service,
                    backend=backend,
                    tts_config=load_app_config(values={}).tts,
                    temp_root=root,
                )

            self.assertEqual(backend.load_model.call_count, 2)
            self.assertEqual(len(observed_dirs), 1)
            self.assertFalse(observed_dirs[0].exists())
            self.assertFalse(list(root.glob("anki-builder-indextts-smoke-*")))
            validate.assert_called_once()

    def test_rejects_output_outside_temporary_directory(self) -> None:
        backend = Mock()
        backend.load_model.return_value = backend
        audio_service = Mock()
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            outside = root / "outside.mp3"
            outside.write_bytes(b"audio")
            audio_service.synthesize.return_value = AudioResult(
                "[sound:outside.mp3]",
                outside,
            )
            with self.assertRaisesRegex(RuntimeError, "outside"):
                run_smoke(
                    audio_service=audio_service,
                    backend=backend,
                    tts_config=load_app_config(values={}).tts,
                    temp_root=root,
                )
            self.assertTrue(outside.exists())
            self.assertFalse(list(root.glob("anki-builder-indextts-smoke-*")))

    def test_smoke_config_is_staging_only_and_disables_fallbacks(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "restricted to staging"):
            _staging_smoke_config(load_app_config(values={}))

        config = _staging_smoke_config(
            load_app_config(values={"ANKI_BUILDER_ENV": "staging"})
        )
        self.assertFalse(config.tts.edge_fallback_enabled)
        self.assertFalse(config.tts.chinese_sentence_edge_fallback_enabled)


if __name__ == "__main__":
    unittest.main()
