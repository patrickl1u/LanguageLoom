"""Real Japanese translation pipeline with an offline translation-provider peer."""

from anki_builder_app.content.translation.workflow import LanguageDirectionDetector, TranslationWorkflow
from anki_builder_app.composition.audio_provider import AudioProvider
from anki_builder_app.languages.chinese.script import cc_s2t
from anki_builder_app.languages.ja.analysis.morphology import tokenize
from anki_builder_app.languages.ja.analysis.reading_hints import (
    JapaneseReadingService, JapaneseVariantCandidates, romanize_kana,
)
from anki_builder_app.languages.ja.sources.jmdict import JapaneseJmDictSource, InstalledJamdictClientFactory
from anki_builder_app.languages.ja.translation import JmDictJapaneseTextEvidence
from anki_builder_app.content.translation.detection import LinguaTextLanguageIdentifier


class TranslationProviderPeer:
    def __init__(self):
        self.calls = []
        self.fail = False
        self.output = "novelist"

    def translate(self, text, target_lang, *, source_lang=None):
        self.calls.append((text, target_lang, source_lang))
        if self.fail:
            raise RuntimeError("private provider diagnostic")
        return self.output


def japanese_translation_workflow(provider):
    evidence = JmDictJapaneseTextEvidence(JapaneseJmDictSource(InstalledJamdictClientFactory()))
    readings = JapaneseReadingService(evidence, JapaneseVariantCandidates(cc_s2t), tokenize, romanize_kana, AudioProvider().japanese_furigana_alignment())
    languages = AudioProvider().translation_languages(evidence, readings)
    return TranslationWorkflow(LanguageDirectionDetector(languages, LinguaTextLanguageIdentifier(languages)), provider, languages)
