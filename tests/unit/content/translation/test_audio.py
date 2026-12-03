"""Tests for translated-text pronunciation audio."""

from __future__ import annotations

from tests.helpers.translation import translation_languages

import unittest
from pathlib import Path

from anki_builder_app.audio.models import AudioResult
from anki_builder_app.audio.voices import CHINESE_DEFAULT_VOICE, CHINESE_INDEX_VOICE
from anki_builder_app.content.translation import TranslationAudioService
from anki_builder_app.languages import LanguagePackRegistry, PreparedSentenceAudioInput


class TranslationAudioServiceTests(unittest.TestCase):
    def test_defaults_to_chinese_language_pack(self) -> None:
        audio_service = _FakeAudioService()
        chinese_pack = _FakeTranslationLanguagePack("zh")
        japanese_pack = _FakeTranslationLanguagePack("ja")
        service = TranslationAudioService(
            audio_service=audio_service,
            language_packs=LanguagePackRegistry(
                {"chinese": chinese_pack, "japanese": japanese_pack}
            ),
            media_dir=Path("/translation-media"),
            chinese_voice=CHINESE_DEFAULT_VOICE,
            translation_languages=translation_languages(),
        )

        with self.assertLogs(
            "anki_builder_app.content.translation.audio", level="WARNING"
        ):
            result = service.synthesize_pronunciation("\u8c93")

        self.assertEqual(result, ("sentence-field", None))
        self.assertEqual(chinese_pack.calls, ["\u8c93"])
        self.assertEqual(japanese_pack.calls, [])
        self.assertEqual(len(audio_service.requests), 2)
        request = audio_service.requests[0]
        self.assertEqual(request.language_id, "zh")
        self.assertEqual(request.preset, CHINESE_DEFAULT_VOICE)
        self.assertEqual(request.text, "zh:\u8c93")
        self.assertEqual(
            str(request.output_dir), "/translation-media/zh/pronunciations"
        )

    def test_uses_selected_language_pack_and_scoped_output_directory(self) -> None:
        audio_service = _FakeAudioService()
        chinese_pack = _FakeTranslationLanguagePack("zh")
        japanese_pack = _FakeTranslationLanguagePack("ja")
        service = TranslationAudioService(
            audio_service=audio_service,
            language_packs=LanguagePackRegistry(
                {"chinese": chinese_pack, "japanese": japanese_pack}
            ),
            media_dir=Path("/translation-media"),
            chinese_voice=CHINESE_DEFAULT_VOICE,
            translation_languages=translation_languages(),
        )

        result = service.synthesize_pronunciation("\u732b", "ja")

        self.assertEqual(result, ("sentence-field", None))
        self.assertEqual(chinese_pack.calls, [])
        self.assertEqual(japanese_pack.calls, ["\u732b"])
        self.assertEqual(len(audio_service.requests), 1)
        request = audio_service.requests[0]
        self.assertEqual(request.language_id, "ja")
        self.assertIsNone(request.preset)
        self.assertEqual(request.text, "ja:\u732b")
        self.assertEqual(request.term, "\u732b")
        self.assertEqual(request.reading, "ja-reading")
        self.assertEqual(
            str(request.output_dir), "/translation-media/ja/pronunciations"
        )

    def test_selected_edge_voice_retries_one_missing_pronunciation(self) -> None:
        audio_path = Path("/translation-media/zh/pronunciations/retry.mp3")
        audio_service = _FakeAudioService(
            [
                AudioResult(sound_field="", path=None),
                AudioResult(sound_field="[sound:retry.mp3]", path=audio_path),
            ]
        )
        service = TranslationAudioService(
            audio_service=audio_service,
            language_packs=LanguagePackRegistry(
                {
                    "chinese": _FakeTranslationLanguagePack("zh"),
                }
            ),
            media_dir=Path("/translation-media"),
            chinese_voice=CHINESE_DEFAULT_VOICE,
            translation_languages=translation_languages(),
        )

        with self.assertLogs(
            "anki_builder_app.content.translation.audio", level="WARNING"
        ):
            result = service.synthesize_pronunciation("\u732b")

        self.assertEqual(result, ("[sound:retry.mp3]", audio_path))
        self.assertEqual(len(audio_service.requests), 2)
        self.assertEqual(audio_service.requests[0], audio_service.requests[1])
        self.assertEqual(audio_service.requests[0].preset, CHINESE_DEFAULT_VOICE)

    def test_index_voice_does_not_retry_missing_pronunciation(self) -> None:
        audio_service = _FakeAudioService()
        service = TranslationAudioService(
            audio_service=audio_service,
            language_packs=LanguagePackRegistry(
                {
                    "chinese": _FakeTranslationLanguagePack("zh"),
                }
            ),
            media_dir=Path("/translation-media"),
            chinese_voice=CHINESE_INDEX_VOICE,
            translation_languages=translation_languages(),
        )

        self.assertEqual(
            service.synthesize_pronunciation("\u732b"), ("sentence-field", None)
        )
        self.assertEqual(len(audio_service.requests), 1)


class _FakeAudioService:
    def __init__(self, results: list[AudioResult] | None = None) -> None:
        self.requests = []
        self.results = list(results) if results is not None else []

    def synthesize(self, request) -> AudioResult:
        self.requests.append(request)
        if self.results:
            return self.results.pop(0)
        return AudioResult(sound_field="sentence-field", path=None)


class _FakeTranslationLanguagePack:
    def __init__(self, label: str) -> None:
        self.label = label
        self.calls: list[str] = []

    def translation_pronunciation_audio_input(
        self, text: str
    ) -> PreparedSentenceAudioInput:
        self.calls.append(text)
        return PreparedSentenceAudioInput(
            sentence_text=f"{self.label}:{text}",
            term_text=text,
            pronunciation_hint=f"{self.label}-reading",
        )


class TranslationAudioExtensionTests(unittest.TestCase):
    def test_registered_pack_is_used_and_unavailable_audio_fails_before_synthesis(self):
        from dataclasses import replace
        from tests.helpers.translation import spanish_translation_language

        language = spanish_translation_language()
        audio = _FakeAudioService()
        pack = _FakeTranslationLanguagePack("es")
        unavailable = TranslationAudioService(
            audio,
            LanguagePackRegistry({}),
            Path("/translation-media"),
            CHINESE_DEFAULT_VOICE,
            translation_languages(extra=(language,)),
        )
        with self.assertRaisesRegex(
            ValueError, "Pronunciation is unavailable for Spanish"
        ):
            unavailable.synthesize_pronunciation("hola", "es")
        self.assertEqual(audio.requests, [])
        supported = replace(
            language,
            info=replace(
                language.info, pack_id="spanish-test", supports_pronunciation=True
            ),
        )
        service = TranslationAudioService(
            audio,
            LanguagePackRegistry({"spanish-test": pack}),
            Path("/translation-media"),
            CHINESE_DEFAULT_VOICE,
            translation_languages(extra=(supported,)),
        )
        service.synthesize_pronunciation("hola", "SPANISH")
        self.assertEqual(pack.calls, ["hola"])
        self.assertEqual(len(audio.requests), 1)
        self.assertEqual(audio.requests[0].language_id, "es")
        self.assertIsNone(audio.requests[0].preset)
        self.assertEqual(
            str(audio.requests[0].output_dir), "/translation-media/es/pronunciations"
        )


if __name__ == "__main__":
    unittest.main()
