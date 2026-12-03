"""Tests for language-aware audio routing."""

from __future__ import annotations

from pathlib import Path
import unittest

from anki_builder_app.audio.cache import AudioCache
from anki_builder_app.audio.models import AudioRequest, AudioResult, AudioRole
from anki_builder_app.audio.service import AudioService


class FakeAudioAdapter:
    engine_id = "fake-engine"
    version = "v1"

    def __init__(self) -> None:
        self.requests: list[AudioRequest] = []

    def synthesize(self, request: AudioRequest) -> AudioResult:
        self.requests.append(request)
        return AudioResult(sound_field="[sound:fake.mp3]", path=Path("fake.mp3"))

    def strip_html_for_tts(self, text: str) -> str:
        return text.replace("<b>", "").replace("</b>", "")


class FakeLanguageRegistry:
    def __init__(self, language_id: str, adapter: FakeAudioAdapter) -> None:
        self.language_id = language_id
        self.adapter = adapter

    def get(self, language_id: str) -> FakeAudioAdapter:
        if language_id != self.language_id:
            raise KeyError(language_id)
        return self.adapter


class AudioServiceTests(unittest.TestCase):
    """Verify audio service routes through registered language adapters."""

    def test_synthesize_routes_to_language_adapter(self) -> None:
        adapter = FakeAudioAdapter()
        service = AudioService(FakeLanguageRegistry("ja", adapter))
        request = AudioRequest(language_id="ja", role=AudioRole.WORD, text="猫")

        result = service.synthesize(request)

        self.assertEqual(result.sound_field, "[sound:fake.mp3]")
        self.assertEqual(adapter.requests, [request])

    def test_cache_filename_includes_language_role_engine_backend_voice_text_and_reading(self) -> None:
        cache = AudioCache()

        name_one = cache.filename(
            AudioRequest(
                language_id="zh",
                role=AudioRole.WORD,
                text="勞動",
                reading="láodòng",
                voice="voice-a",
            ),
            engine_id="fake-engine",
            adapter_version="v1",
            backend="indextts",
            pad_seconds=0.6,
        )
        name_two = cache.filename(
            AudioRequest(
                language_id="zh",
                role=AudioRole.WORD,
                text="勞動",
                reading="laodong",
                voice="voice-a",
            ),
            engine_id="fake-engine",
            adapter_version="v1",
            backend="indextts",
            pad_seconds=0.6,
        )

        self.assertNotEqual(name_one, name_two)
        self.assertTrue(name_one.startswith("zh_tts_"))
        self.assertTrue(name_one.endswith(".mp3"))


if __name__ == "__main__":
    unittest.main()
