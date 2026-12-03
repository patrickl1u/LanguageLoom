"""Chinese translation readings and source-script policy."""

from dataclasses import dataclass

from anki_builder_app.content.translation.languages import TranslationSourceRules
from anki_builder_app.content.translation.models import TranslationReading
from .formatting import PinyinFormatter

# Preserve profile-selected treatment of Han and kana in live translation.
HAN_KANA_PATTERN = r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af々〆〇\u3040-\u30ff\u31f0-\u31ff]"


@dataclass(frozen=True)
class ChineseTranslationReadings:
    formatter: PinyinFormatter

    def analyze(
        self, text: str, *, suggest_correction: bool = False
    ) -> TranslationReading:
        return TranslationReading(text, self.formatter.format(text))


def chinese_translation_source_rules() -> TranslationSourceRules:
    # Kana is unambiguous Japanese in the detector, but the selected Chinese
    # profile remains authoritative in explicitly sourced live operations.
    return TranslationSourceRules(script_pattern=HAN_KANA_PATTERN)
