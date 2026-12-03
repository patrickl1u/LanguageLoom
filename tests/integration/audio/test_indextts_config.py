"""Tests for explicit IndexTTS loading behavior."""

from __future__ import annotations

import sys
import tempfile
import types
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

from anki_builder_app.audio.cache import AudioCache
from anki_builder_app.audio.chinese.pipeline import (
    ChineseAudioPipeline,
    ChineseTtsSettings,
)
from anki_builder_app.libs.tts import indextts
from anki_builder_app.libs.tts.indextts import (
    IndexTtsEngine,
    IndexTtsSettings,
)


class IndexTTSConfigTests(unittest.TestCase):
    """Verify unavailable IndexTTS installations fail predictably."""

    def test_load_model_skips_when_indextts_is_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            engine = _engine(Path(temp_dir), mode="false")
            with patch.object(indextts.importlib.util, "find_spec") as find_spec:
                model = engine.load_model(edge_fallback_enabled=True)

        self.assertIsNone(model)
        self.assertTrue(engine.load_failed)
        find_spec.assert_not_called()

    def test_auto_mode_skips_when_indextts_package_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            engine = _engine(Path(temp_dir), mode="auto")
            with patch.object(indextts.importlib.util, "find_spec", return_value=None):
                model = engine.load_model(edge_fallback_enabled=True)

        self.assertIsNone(model)
        self.assertTrue(engine.load_failed)

    def test_load_model_skips_when_checkpoints_are_missing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            engine = _engine(Path(temp_dir), mode="true")

            model = engine.load_model(edge_fallback_enabled=True)

        self.assertIsNone(model)
        self.assertTrue(engine.load_failed)

    def test_load_model_passes_explicit_runtime_flags_to_indextts(self) -> None:
        captured_kwargs = {}

        class FakeIndexTTS2:
            def __init__(self, **kwargs):
                captured_kwargs.update(kwargs)

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            checkpoint_dir = root / "checkpoints"
            _write_checkpoints(checkpoint_dir)
            _write_wav(root / "reference.wav")
            package = types.ModuleType("indextts")
            package.__path__ = []
            infer_v2 = types.ModuleType("indextts.infer_v2")
            infer_v2.IndexTTS2 = FakeIndexTTS2
            engine = IndexTtsEngine(
                _settings(
                    root,
                    mode="true",
                    checkpoint_dir=checkpoint_dir,
                    use_fp16=True,
                    use_cuda_kernel=False,
                    use_deepspeed=True,
                )
            )

            with (
                patch.dict(
                    sys.modules,
                    {"indextts": package, "indextts.infer_v2": infer_v2},
                ),
                patch.object(indextts, "patch_transformers_tp_plan_bug"),
            ):
                model = engine.load_model(edge_fallback_enabled=True)

        self.assertIsInstance(model, FakeIndexTTS2)
        self.assertEqual(str(checkpoint_dir / "config.yaml"), captured_kwargs["cfg_path"])
        self.assertEqual(str(checkpoint_dir), captured_kwargs["model_dir"])
        self.assertTrue(captured_kwargs["use_fp16"])
        self.assertFalse(captured_kwargs["use_cuda_kernel"])
        self.assertTrue(captured_kwargs["use_deepspeed"])

    def test_reference_wav_prefers_configured_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            reference = root / "custom.wav"
            reference.write_bytes(b"wav")
            engine = IndexTtsEngine(_settings(root, reference_wav=reference))

            self.assertEqual(engine.reference_wav_path(), reference)

    def test_reference_wav_never_substitutes_the_configured_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            configured = root / "missing.wav"
            engine = IndexTtsEngine(
                _settings(root, reference_wav=configured)
            )

            self.assertEqual(engine.reference_wav_path(), configured)

    def test_synthesize_raw_skips_edge_when_fallback_is_disabled(self) -> None:
        index_engine = Mock()
        index_engine.reference_wav_path.return_value = Path("reference.wav")
        index_engine.cache_identity.return_value = "indextts-provenance"
        index_engine.synthesize_to_mp3.return_value = False
        edge_engine = Mock()
        pipeline = ChineseAudioPipeline(
            index_engine,
            edge_engine,
            ChineseTtsSettings(
                edge_fallback_enabled=False,
                sentence_edge_fallback_enabled=False,
                edge_voice="zh-TW-HsiaoChenNeural",
                ffmpeg_path=None,
            ),
            AudioCache(),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            tag, path = pipeline.synthesize_raw("\u6e2c\u8a66", output_dir=temp_dir)

        self.assertEqual("", tag)
        self.assertIsNone(path)
        edge_engine.synthesize_to_mp3.assert_not_called()


def _engine(root: Path, *, mode: str) -> IndexTtsEngine:
    return IndexTtsEngine(_settings(root, mode=mode))


def _settings(
    root: Path,
    *,
    mode: str = "auto",
    checkpoint_dir: Path | None = None,
    reference_wav: Path | None = None,
    use_fp16: bool = False,
    use_cuda_kernel: bool = False,
    use_deepspeed: bool = False,
) -> IndexTtsSettings:
    return IndexTtsSettings(
        mode=mode,
        install_dir=root,
        checkpoint_dir=checkpoint_dir or root / "checkpoints",
        reference_wav=reference_wav or root / "reference.wav",
        required_checkpoint_files=indextts.DEFAULT_REQUIRED_CHECKPOINT_FILES,
        use_fp16=use_fp16,
        use_cuda_kernel=use_cuda_kernel,
        use_deepspeed=use_deepspeed,
        debug=False,
    )


def _write_checkpoints(checkpoint_dir: Path) -> None:
    for relative_path in indextts.DEFAULT_REQUIRED_CHECKPOINT_FILES:
        file_path = checkpoint_dir / relative_path
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text("placeholder", encoding="utf-8")


def _write_wav(path: Path) -> None:
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16_000)
        wav_file.writeframes(b"\x00\x00" * 16)


if __name__ == "__main__":
    unittest.main()
