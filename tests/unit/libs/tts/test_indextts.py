"""Tests for IndexTTS engine settings and state."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
import wave
from unittest.mock import Mock, patch

from anki_builder_app.libs.tts.indextts import (
    EMO_VECTOR,
    IndexTtsEngine,
    IndexTtsSettings,
    emotion_vector_fingerprint,
    index_tts_cache_identity,
    validate_emotion_vector,
    validate_immutable_revision,
    validate_reference_wav,
)
from anki_builder_app.libs.tts.priority import TtsPriority


MODEL_REVISION = "1" * 40
SOURCE_REVISION = "2" * 40
OTHER_MODEL_REVISION = "3" * 40
OTHER_SOURCE_REVISION = "4" * 40


class IndexTtsEngineTests(unittest.TestCase):
    def test_direct_local_background_cannot_bypass_worker_admission(self) -> None:
        engine = IndexTtsEngine(_settings(mode="true"))
        engine.model = Mock()
        with self.assertRaisesRegex(ValueError, "requires the IndexTTS worker"):
            engine.synthesize_to_mp3(
                "audio", Path("unused.mp3"), ffmpeg_path=None, log_prefix="refresh",
                edge_fallback_enabled=False, priority=TtsPriority.BACKGROUND,
            )
        engine.model.infer.assert_not_called()

    def test_inference_diagnostics_do_not_log_spoken_text_or_exception_message(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            reference = root / "reference.wav"
            _write_valid_wav(reference)
            engine = IndexTtsEngine(_settings(mode="true", reference_wav=reference))
            model = Mock()
            model.infer.side_effect = ValueError("provider echoed private synthetic spoken content")
            engine.model = model
            captured = StringIO()
            with redirect_stdout(captured):
                result = engine.synthesize_to_mp3(
                    "private synthetic spoken content", root / "audio.mp3",
                    ffmpeg_path=None, log_prefix="refresh", edge_fallback_enabled=False,
                )
            self.assertFalse(result)
            self.assertFalse((root / "audio.mp3").exists())
            self.assertIn("ValueError", captured.getvalue())
            self.assertNotIn("private synthetic spoken content", captured.getvalue())
            self.assertNotIn("provider echoed", captured.getvalue())

    def test_settings_require_checkpoint_contract(self) -> None:
        with self.assertRaisesRegex(ValueError, "required_checkpoint_files"):
            _settings(required_checkpoint_files=())

        with self.assertRaisesRegex(ValueError, "model_repo"):
            _settings(model_repo=" ")
        for field_name in ("model_revision", "source_revision"):
            for value in (
                " ",
                "main",
                "A" * 40,
                "g" * 40,
                f" {MODEL_REVISION}",
                f"{MODEL_REVISION} ",
                None,
            ):
                with self.subTest(field_name=field_name, value=value), self.assertRaisesRegex(
                    ValueError,
                    field_name,
                ):
                    _settings(**{field_name: value})

        self.assertEqual(
            validate_immutable_revision("revision", MODEL_REVISION),
            MODEL_REVISION,
        )

    def test_failed_engine_does_not_retry_or_repeat_status(self) -> None:
        engine = IndexTtsEngine(_settings(mode="false"))

        with patch("builtins.print") as print_mock:
            self.assertIsNone(engine.load_model(edge_fallback_enabled=False))
            self.assertIsNone(engine.load_model(edge_fallback_enabled=False))

        self.assertTrue(engine.load_failed)
        self.assertEqual(print_mock.call_count, 1)

    def test_engine_requires_explicit_settings(self) -> None:
        with self.assertRaises(TypeError):
            IndexTtsEngine()

    def test_concurrent_first_load_runs_once(self) -> None:
        with TemporaryDirectory() as temp_dir:
            reference = Path(temp_dir) / "reference.wav"
            _write_valid_wav(reference)
            engine = IndexTtsEngine(
                _settings(mode="true", reference_wav=reference)
            )
            model = object()
            calls = 0

            def load_model(*, edge_fallback_enabled: bool):
                nonlocal calls
                self.assertTrue(edge_fallback_enabled)
                calls += 1
                time.sleep(0.02)
                engine.model = model
                return model

            engine._load_model = load_model
            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(
                    executor.map(
                        lambda _index: engine.load_model(edge_fallback_enabled=True),
                        range(2),
                    )
                )

        self.assertEqual(calls, 1)
        self.assertEqual(results, [model, model])

    def test_emotion_vector_matches_legacy_voice_contract(self) -> None:
        self.assertEqual(EMO_VECTOR, [0, 0, 0, 0, 0, 1.0, 0, 1.0])

    def test_explicit_emotion_vector_reaches_model_inference(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            reference_wav = root / "reference.wav"
            _write_valid_wav(reference_wav)
            engine = IndexTtsEngine(
                _settings(mode="true", reference_wav=reference_wav)
            )
            model = Mock()
            model.infer.side_effect = lambda **kwargs: Path(
                kwargs["output_path"]
            ).write_bytes(b"wav")
            engine.model = model
            explicit_vector = tuple(float(value) for value in EMO_VECTOR)

            with patch(
                "anki_builder_app.libs.tts.indextts.transcode_to_mp3",
                side_effect=_copy_transcode,
            ):
                succeeded = engine.synthesize_to_mp3(
                    "sentence",
                    root / "sentence.mp3",
                    ffmpeg_path=None,
                    log_prefix="test_tts",
                    edge_fallback_enabled=True,
                    emotion_vector=explicit_vector,
                )

        self.assertTrue(succeeded)
        self.assertEqual(
            model.infer.call_args.kwargs["emo_vector"],
            list(explicit_vector),
        )

    def test_emotion_vector_validation_and_fingerprint_are_deterministic(self) -> None:
        vector = tuple(float(value) for value in EMO_VECTOR)

        self.assertEqual(validate_emotion_vector(vector), vector)
        self.assertEqual(
            emotion_vector_fingerprint(vector),
            emotion_vector_fingerprint(list(vector)),
        )
        with self.assertRaisesRegex(ValueError, "8 values"):
            validate_emotion_vector((0.1,))
        with self.assertRaisesRegex(ValueError, "between 0 and 1"):
            validate_emotion_vector((0, 0, 0, 0, 0, -0.1, 0, 0))
        with self.assertRaisesRegex(ValueError, "between 0 and 1"):
            validate_emotion_vector((0, 0, 0, 0, 0, 1.1, 0, 0))
        with self.assertRaisesRegex(ValueError, "between 0 and 1"):
            validate_emotion_vector((0, 0, 0, 0, 0, float("inf"), 0, 0))

    def test_cache_identity_changes_with_every_provenance_component(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first_reference = root / "first.wav"
            second_reference = root / "second.wav"
            first_reference.write_bytes(b"first-reference")
            second_reference.write_bytes(b"second-reference")
            baseline = _cache_identity(reference_wav=first_reference)

            identities = {
                _cache_identity(model_repo="other/model", reference_wav=first_reference),
                _cache_identity(
                    model_revision=OTHER_MODEL_REVISION,
                    reference_wav=first_reference,
                ),
                _cache_identity(
                    source_revision=OTHER_SOURCE_REVISION,
                    reference_wav=first_reference,
                ),
                _cache_identity(reference_wav=second_reference),
            }

        self.assertTrue(baseline.startswith("indextts-provenance-v1-"))
        self.assertEqual(len(identities), 4)
        self.assertNotIn(baseline, identities)

    def test_reference_wav_validation_requires_decodable_audio(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            valid = root / "valid.wav"
            _write_valid_wav(valid)
            validate_reference_wav(valid)

            empty = root / "empty.wav"
            empty.touch()
            malformed = root / "malformed.wav"
            malformed.write_bytes(b"not-wave")
            truncated = root / "truncated.wav"
            _write_valid_wav(truncated, frame_count=100)
            truncated.write_bytes(truncated.read_bytes()[:-100])
            for path, message in (
                (root / "missing.wav", "not a regular file"),
                (empty, "file is empty"),
                (malformed, "cannot be decoded"),
                (truncated, "truncated audio data"),
            ):
                with self.subTest(path=path), self.assertRaisesRegex(
                    ValueError,
                    message,
                ):
                    validate_reference_wav(path)

    def test_invalid_reference_wav_prevents_model_readiness(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            checkpoint_dir = root / "checkpoints"
            (checkpoint_dir / "config.yaml").parent.mkdir(parents=True)
            (checkpoint_dir / "config.yaml").write_bytes(b"config")
            malformed = root / "reference.wav"
            malformed.write_bytes(b"not-wave")
            engine = IndexTtsEngine(
                _settings(
                    mode="true",
                    checkpoint_dir=checkpoint_dir,
                    reference_wav=malformed,
                )
            )

            with patch("builtins.print"):
                model = engine.load_model(edge_fallback_enabled=False)

        self.assertIsNone(model)
        self.assertTrue(engine.load_failed)

    def test_loaded_model_stops_reporting_ready_after_reference_corruption(self) -> None:
        with TemporaryDirectory() as temp_dir:
            reference = Path(temp_dir) / "reference.wav"
            _write_valid_wav(reference)
            engine = IndexTtsEngine(
                _settings(mode="true", reference_wav=reference)
            )
            engine.model = object()
            reference.write_bytes(b"corrupt")

            with patch("builtins.print"):
                ready = engine.load_model(edge_fallback_enabled=False)

        self.assertIsNone(ready)
        self.assertTrue(engine.load_failed)
        self.assertIsNone(engine.model)

    def test_concurrent_inference_is_serialized_for_shared_model(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            reference_wav = root / "reference.wav"
            _write_valid_wav(reference_wav)
            engine = IndexTtsEngine(
                _settings(mode="true", reference_wav=reference_wav)
            )
            model = _ConcurrentModel()
            engine.model = model

            with patch(
                "anki_builder_app.libs.tts.indextts.transcode_to_mp3",
                side_effect=_copy_transcode,
            ):
                with ThreadPoolExecutor(max_workers=2) as executor:
                    results = list(
                        executor.map(
                            lambda index: engine.synthesize_to_mp3(
                                f"text-{index}",
                                root / f"out-{index}.mp3",
                                ffmpeg_path=None,
                                log_prefix="test_tts",
                                edge_fallback_enabled=True,
                            ),
                            range(2),
                        )
                    )

        self.assertEqual(results, [True, True])
        self.assertEqual(model.max_active, 1)
        self.assertEqual(model.calls, 2)

    def test_fatal_cuda_failure_disables_model_for_later_requests(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            reference_wav = root / "reference.wav"
            _write_valid_wav(reference_wav)
            engine = IndexTtsEngine(
                _settings(mode="true", reference_wav=reference_wav)
            )
            model = Mock()
            model.infer.side_effect = RuntimeError(
                "CUDA error: device-side assert triggered"
            )
            engine.model = model

            with patch("builtins.print") as print_mock:
                first = engine.synthesize_to_mp3(
                    "first",
                    root / "first.mp3",
                    ffmpeg_path=None,
                    log_prefix="test_tts",
                    edge_fallback_enabled=True,
                )
                second = engine.synthesize_to_mp3(
                    "second",
                    root / "second.mp3",
                    ffmpeg_path=None,
                    log_prefix="test_tts",
                    edge_fallback_enabled=True,
                )

        self.assertFalse(first)
        self.assertFalse(second)
        self.assertTrue(engine.load_failed)
        self.assertIsNone(engine.model)
        model.infer.assert_called_once()
        self.assertTrue(
            any(
                "restart the bot process" in str(call)
                for call in print_mock.call_args_list
            )
        )

    def test_non_cuda_inference_failure_can_retry(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            reference_wav = root / "reference.wav"
            _write_valid_wav(reference_wav)
            engine = IndexTtsEngine(
                _settings(mode="true", reference_wav=reference_wav)
            )
            model = _FailOnceModel()
            engine.model = model

            with patch(
                "anki_builder_app.libs.tts.indextts.transcode_to_mp3",
                side_effect=_copy_transcode,
            ), patch("builtins.print"):
                first = engine.synthesize_to_mp3(
                    "first",
                    root / "first.mp3",
                    ffmpeg_path=None,
                    log_prefix="test_tts",
                    edge_fallback_enabled=True,
                )
                second = engine.synthesize_to_mp3(
                    "second",
                    root / "second.mp3",
                    ffmpeg_path=None,
                    log_prefix="test_tts",
                    edge_fallback_enabled=True,
                )

        self.assertFalse(first)
        self.assertTrue(second)
        self.assertFalse(engine.load_failed)
        self.assertIs(engine.model, model)
        self.assertEqual(model.calls, 2)


class _ConcurrentModel:
    def __init__(self) -> None:
        self.calls = 0
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()

    def infer(self, *, output_path: str, **_kwargs) -> None:
        with self._lock:
            self.calls += 1
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            time.sleep(0.02)
            Path(output_path).write_bytes(b"wav")
        finally:
            with self._lock:
                self.active -= 1


class _FailOnceModel:
    def __init__(self) -> None:
        self.calls = 0

    def infer(self, *, output_path: str, **_kwargs) -> None:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("input-specific synthesis failure")
        Path(output_path).write_bytes(b"wav")


def _copy_transcode(source: Path, destination: Path, **_kwargs) -> bool:
    destination.write_bytes(source.read_bytes())
    return True


def _settings(
    *,
    mode: str = "auto",
    required_checkpoint_files: tuple[str, ...] = ("config.yaml",),
    reference_wav: Path = Path("reference.wav"),
    checkpoint_dir: Path = Path("checkpoints"),
    model_repo: str = "owner/model",
    model_revision: str = MODEL_REVISION,
    source_revision: str = SOURCE_REVISION,
) -> IndexTtsSettings:
    return IndexTtsSettings(
        mode=mode,
        install_dir=Path("index-tts"),
        checkpoint_dir=checkpoint_dir,
        reference_wav=reference_wav,
        required_checkpoint_files=required_checkpoint_files,
        use_fp16=False,
        use_cuda_kernel=False,
        use_deepspeed=False,
        debug=False,
        model_repo=model_repo,
        model_revision=model_revision,
        source_revision=source_revision,
    )


def _cache_identity(
    *,
    model_repo: str = "owner/model",
    model_revision: str = MODEL_REVISION,
    source_revision: str = SOURCE_REVISION,
    reference_wav: Path,
) -> str:
    return index_tts_cache_identity(
        model_repo=model_repo,
        model_revision=model_revision,
        source_revision=source_revision,
        reference_wav=reference_wav,
    )


def _write_valid_wav(path: Path, *, frame_count: int = 16) -> None:
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16_000)
        wav_file.writeframes(b"\x00\x00" * frame_count)


if __name__ == "__main__":
    unittest.main()
