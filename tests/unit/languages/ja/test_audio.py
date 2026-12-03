"""Tests for Japanese audio routing."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from anki_builder_app.audio.cache import AudioCache
from anki_builder_app.audio.models import AudioRequest, AudioRole
from anki_builder_app.external.calls import ExternalCallFailureKind
from anki_builder_app.languages.ja.audio import JapaneseAudioAdapter
from anki_builder_app.libs.tts.edge_tts import EdgeTtsError


class JapaneseAudioAdapterTests(unittest.TestCase):
    """Verify Japanese audio uses Japanese Edge voices."""

    def test_word_audio_uses_edge_with_reading_text(self) -> None:
        captured: dict[str, object] = {}

        def fake_edge(text: str, out_mp3: Path, **kwargs: object) -> None:
            captured["text"] = text
            captured["kwargs"] = kwargs
            out_mp3.write_bytes(b"index")

        edge_engine = Mock()
        edge_engine.synthesize_to_mp3.side_effect = fake_edge
        adapter = JapaneseAudioAdapter(
            edge_engine,
            voice="ja-JP-NanamiNeural",
            ffmpeg_path=None,
            cache=AudioCache(),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            result = adapter.synthesize(
                AudioRequest(
                    language_id="ja",
                    role=AudioRole.WORD,
                    text="\u52c9\u5f37",
                    term="\u52c9\u5f37",
                    reading="\u3079\u3093\u304d\u3087\u3046",
                    output_dir=temp_dir,
                )
            )

        self.assertTrue(result.sound_field.startswith("[sound:ja_tts_"))
        self.assertIsNotNone(result.path)
        self.assertEqual(captured["text"], "\u3079\u3093\u304d\u3087\u3046")
        self.assertEqual(captured["kwargs"]["voice"], "ja-JP-NanamiNeural")
        self.assertEqual(captured["kwargs"]["pad_seconds"], 0.6)

    def test_sentence_audio_uses_japanese_edge_voice(self) -> None:
        captured: dict[str, object] = {}

        def fake_edge(text: str, out_mp3: Path, **kwargs: object) -> None:
            captured["text"] = text
            captured["kwargs"] = kwargs
            out_mp3.write_bytes(b"edge")

        edge_engine = Mock()
        edge_engine.synthesize_to_mp3.side_effect = fake_edge
        adapter = JapaneseAudioAdapter(
            edge_engine,
            voice="ja-JP-KeitaNeural",
            ffmpeg_path=None,
            cache=AudioCache(),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            result = adapter.synthesize(
                AudioRequest(
                    language_id="ja",
                    role=AudioRole.SENTENCE,
                    text=(
                        "\u6bce\u65e5<ruby>\u65e5\u672c\u8a9e"
                        "<rt>\u306b\u307b\u3093\u3054</rt></ruby>"
                        "\u3092\u52c9\u5f37\u3057\u307e\u3059\u3002"
                    ),
                    output_dir=temp_dir,
                )
            )

        self.assertTrue(result.sound_field.startswith("[sound:ja_tts_"))
        self.assertIsNotNone(result.path)
        self.assertEqual(captured["text"], "\u6bce\u65e5\u65e5\u672c\u8a9e\u3092\u52c9\u5f37\u3057\u307e\u3059\u3002")
        self.assertEqual(captured["kwargs"]["voice"], "ja-JP-KeitaNeural")
        self.assertEqual(captured["kwargs"]["pad_seconds"], 0)

    def test_raw_audio_uses_configured_edge_engine(self) -> None:
        captured: dict[str, object] = {}

        def fake_edge(text: str, out_mp3: Path, **kwargs: object) -> None:
            captured["text"] = text
            captured["kwargs"] = kwargs
            out_mp3.write_bytes(b"edge")

        edge_engine = Mock()
        edge_engine.synthesize_to_mp3.side_effect = fake_edge
        adapter = JapaneseAudioAdapter(
            edge_engine,
            voice="ja-JP-NanamiNeural",
            ffmpeg_path=None,
            cache=AudioCache(),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            result = adapter.synthesize(
                AudioRequest(
                    language_id="ja",
                    role=AudioRole.RAW,
                    text="\u30c6\u30b9\u30c8",
                    output_dir=temp_dir,
                )
            )

        self.assertTrue(result.sound_field.startswith("[sound:ja_tts_"))
        self.assertIsNotNone(result.path)
        self.assertEqual(captured["text"], "\u30c6\u30b9\u30c8")

    def test_deadline_reaches_edge_engine(self) -> None:
        edge_engine = Mock()

        def write_audio(_text: str, path: Path, **_kwargs: object) -> None:
            path.write_bytes(b"edge")

        edge_engine.synthesize_to_mp3.side_effect = write_audio
        adapter = JapaneseAudioAdapter(
            edge_engine,
            voice="ja-JP-NanamiNeural",
            ffmpeg_path=None,
            cache=AudioCache(),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            adapter.synthesize(
                AudioRequest(
                    language_id="ja",
                    role=AudioRole.RAW,
                    text="text",
                    output_dir=temp_dir,
                    deadline_monotonic=456.0,
                )
            )

        self.assertEqual(
            edge_engine.synthesize_to_mp3.call_args.kwargs["deadline_monotonic"],
            456.0,
        )

    def test_expected_edge_failure_returns_empty_audio(self) -> None:
        edge_engine = Mock()
        edge_engine.synthesize_to_mp3.side_effect = EdgeTtsError(
            provider_id="edge_tts",
            operation="synthesize",
            kind=ExternalCallFailureKind.TIMEOUT,
            message="timeout",
            retryable=True,
        )
        adapter = JapaneseAudioAdapter(
            edge_engine,
            voice="ja-JP-NanamiNeural",
            ffmpeg_path=None,
            cache=AudioCache(),
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertLogs("anki_builder_app.languages.ja.audio", level="WARNING"):
                result = adapter.synthesize(
                    AudioRequest(
                        language_id="ja",
                        role=AudioRole.RAW,
                        text="text",
                        output_dir=temp_dir,
                    )
                )

        self.assertEqual(result.sound_field, "")
        self.assertIsNone(result.path)

    def test_unexpected_edge_failure_propagates(self) -> None:
        edge_engine = Mock()
        edge_engine.synthesize_to_mp3.side_effect = OSError("disk failed")
        adapter = JapaneseAudioAdapter(
            edge_engine,
            voice="ja-JP-NanamiNeural",
            ffmpeg_path=None,
            cache=AudioCache(),
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(OSError, "disk failed"):
                adapter.synthesize(
                    AudioRequest(
                        language_id="ja",
                        role=AudioRole.RAW,
                        text="text",
                        output_dir=temp_dir,
                    )
                )


if __name__ == "__main__":
    unittest.main()
