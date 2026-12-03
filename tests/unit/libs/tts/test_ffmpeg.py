"""Tests for language-neutral FFmpeg conversion helpers."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from anki_builder_app.libs.tts.ffmpeg import (
    audio_basename,
    sound_tag,
    transcode_to_mp3,
)


class FfmpegTests(unittest.TestCase):
    def test_cache_name_and_sound_tag_are_deterministic(self) -> None:
        self.assertEqual(audio_basename("same text"), audio_basename("same text"))
        self.assertNotEqual(audio_basename("same text"), audio_basename("other text"))
        self.assertRegex(audio_basename("same text"), r"^tts_[0-9a-f]{16}\.mp3$")
        self.assertEqual(sound_tag("word.mp3"), "[sound:word.mp3]")

    def test_missing_ffmpeg_copies_existing_mp3_but_rejects_wav(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_mp3 = root / "source.mp3"
            source_mp3.write_bytes(b"mp3")
            copied = root / "copied.mp3"

            self.assertTrue(transcode_to_mp3(source_mp3, copied, ffmpeg_path=None))
            self.assertEqual(copied.read_bytes(), b"mp3")

            source_wav = root / "source.wav"
            source_wav.write_bytes(b"wav")
            self.assertFalse(
                transcode_to_mp3(source_wav, root / "wav.mp3", ffmpeg_path=None)
            )

    def test_ffmpeg_command_includes_optional_padding_and_validates_output(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            ffmpeg = root / "ffmpeg"
            ffmpeg.write_text("binary", encoding="ascii")
            source = root / "source.wav"
            source.write_bytes(b"wav")
            destination = root / "output.mp3"

            def run(command: list[str], **_kwargs: object) -> None:
                Path(command[-1]).write_bytes(b"encoded")

            with patch(
                "anki_builder_app.libs.tts.ffmpeg.subprocess.run",
                side_effect=run,
            ) as execute:
                result = transcode_to_mp3(
                    source,
                    destination,
                    ffmpeg_path=str(ffmpeg),
                    pad_seconds=0.25,
                )

            self.assertTrue(result)
            command = execute.call_args.args[0]
            self.assertIn("-af", command)
            self.assertIn("apad=pad_dur=0.25", command)
            self.assertEqual(command[-1], str(destination))

    def test_ffmpeg_failure_returns_false(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            ffmpeg = root / "ffmpeg"
            ffmpeg.write_text("binary", encoding="ascii")

            with patch(
                "anki_builder_app.libs.tts.ffmpeg.subprocess.run",
                side_effect=OSError("cannot execute"),
            ):
                self.assertFalse(
                    transcode_to_mp3(
                        root / "source.wav",
                        root / "output.mp3",
                        ffmpeg_path=str(ffmpeg),
                    )
                )


if __name__ == "__main__":
    unittest.main()
