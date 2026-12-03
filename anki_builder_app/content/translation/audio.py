"""Language-explicit pronunciation audio for translated text."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path

from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.audio.service import AudioService
from anki_builder_app.audio.voices import EdgeVoiceSettings, VoicePreset
from anki_builder_app.content.translation.languages import TranslationLanguageRegistry
from anki_builder_app.languages import LanguagePackRegistry


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TranslationAudioService:
    """Synthesize translated-text pronunciation with the selected language pack."""

    audio_service: AudioService
    language_packs: LanguagePackRegistry
    media_dir: Path
    chinese_voice: VoicePreset
    translation_languages: TranslationLanguageRegistry

    def synthesize_pronunciation(
        self,
        text: str,
        card_language_code: str | None = None,
    ) -> tuple[str, Path | None]:
        language = self.translation_languages.study(card_language_code or self.translation_languages.default_study.info.code).info
        if not language.supports_pronunciation or language.pack_id is None:
            raise ValueError(f"Pronunciation is unavailable for {language.name}.")
        language_code = language.code
        language_pack = self.language_packs.get(language.pack_id)
        audio_input = language_pack.translation_pronunciation_audio_input(text)
        audio_facade = AudioSynthesisFacade(
            service=self.audio_service,
            language_id=language_code,
            preset=self.chinese_voice if language_code == "zh" else None,
        )
        result = audio_facade.synthesize_sentence(
            audio_input.sentence_text,
            audio_input.term_text,
            audio_input.pronunciation_hint,
            output_dir=str(self.media_dir / language_code / "pronunciations"),
        )
        if (
            result[1] is None
            and language_code == "zh"
            and isinstance(self.chinese_voice.settings, EdgeVoiceSettings)
        ):
            logger.warning(
                "Chinese translation pronunciation returned no audio for Edge preset %s; "
                "retrying once",
                self.chinese_voice.preset_id,
            )
            result = audio_facade.synthesize_sentence(
                audio_input.sentence_text,
                audio_input.term_text,
                audio_input.pronunciation_hint,
                output_dir=str(self.media_dir / language_code / "pronunciations"),
            )
            if result[1] is None:
                logger.warning(
                    "Chinese translation pronunciation still has no audio after retry "
                    "for Edge preset %s",
                    self.chinese_voice.preset_id,
                )
        return result
