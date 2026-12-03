"""Prepared samples are local assets, never an on-demand synthesis operation."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from anki_builder_app.audio.previews import PREVIEW_ASSETS, PREVIEW_TEXT, VoicePreviews, VoicePreviewUnavailable
from anki_builder_app.audio.voices import CHINESE_INDEX_VOICE, CHINESE_VOICES


EDGE_VOICES = tuple(voice for voice in CHINESE_VOICES if voice != CHINESE_INDEX_VOICE)


class VoicePreviewTests(unittest.TestCase):
    def test_packaged_edge_samples_match_manifest(self):
        manifest = json.loads((PREVIEW_ASSETS / "manifest.json").read_text())
        backend = Mock()
        previews = VoicePreviews(PREVIEW_ASSETS, backend)
        self.assertEqual(manifest["text"], PREVIEW_TEXT)
        self.assertEqual(set(manifest["samples"]), {preset.preset_id for preset in EDGE_VOICES})
        for preset in EDGE_VOICES:
            with self.subTest(voice=preset.preset_id):
                audio = previews.read(preset)
                self.assertEqual(previews.read(preset), audio)
                self.assertEqual(hashlib.sha256(audio).hexdigest(), manifest["samples"][preset.preset_id]["sha256"])
                self.assertGreater(len(audio), 1000)
        backend.synthesize_to_mp3.assert_not_called()
        backend.load_model.assert_not_called()
        backend.cache_identity.assert_not_called()

    def test_packaged_samples_decode(self):
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None:
            self.skipTest("MP3 decode requires ffmpeg (present in the CI test image)")
        for preset in EDGE_VOICES:
            with self.subTest(voice=preset.preset_id):
                subprocess.run(
                    [ffmpeg, "-v", "error", "-nostdin", "-i", str(PREVIEW_ASSETS / f"{preset.preset_id}.mp3"), "-f", "null", "-"],
                    check=True, capture_output=True, timeout=15,
                )

    def test_missing_corrupt_or_changed_samples_never_synthesize(self):
        for failure in ("missing", "corrupt", "settings"):
            with self.subTest(failure=failure), TemporaryDirectory() as directory:
                root = Path(directory)
                shutil.copytree(PREVIEW_ASSETS, root, dirs_exist_ok=True)
                manifest_path = root / "manifest.json"
                manifest = json.loads(manifest_path.read_text())
                preset = EDGE_VOICES[0]
                sample_path = root / f"{preset.preset_id}.mp3"
                if failure == "missing":
                    sample_path.unlink()
                elif failure == "corrupt":
                    sample_path.write_bytes(b"corrupt")
                elif failure == "settings":
                    manifest["samples"][preset.preset_id]["settings"]["voice"] = "different"
                    manifest_path.write_text(json.dumps(manifest))
                backend = Mock()
                backend.cache_identity.return_value = "different-reference"
                with self.assertRaises(VoicePreviewUnavailable):
                    VoicePreviews(root, backend).read(preset)
                backend.synthesize_to_mp3.assert_not_called()
                backend.load_model.assert_not_called()

    def test_unbundled_index_preview_is_unavailable_without_synthesis(self):
        backend = Mock()
        previews = VoicePreviews(PREVIEW_ASSETS, backend)
        with self.assertRaises(VoicePreviewUnavailable):
            previews.read(CHINESE_INDEX_VOICE)
        backend.cache_identity.assert_not_called()
        backend.synthesize_to_mp3.assert_not_called()
