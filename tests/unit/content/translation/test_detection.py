"""Registered-language detection and dictionary ambiguity regressions."""

import unittest
from anki_builder_app.content.translation import LanguageDirectionDetector
from tests.helpers.translation import translation_languages, NoLanguageMatch


class LanguageDirectionDetectorTests(unittest.TestCase):
    """Verify target-language selection drives short-text translation direction."""

    def test_constructor_retains_explicit_japanese_dictionary_evidence(
        self,
    ) -> None:
        evidence = _FakeJapaneseTextEvidence()

        detector = LanguageDirectionDetector(
            translation_languages(evidence=evidence), NoLanguageMatch()
        )

        self.assertIsNone(detector.detect("unknown漢", "ja"))
        self.assertEqual(evidence.calls, ["unknown漢"])

    def test_japanese_target_treats_kana_as_japanese_to_english(self) -> None:
        evidence = _FakeJapaneseTextEvidence()
        detected = _detector_without_lingua_match(evidence=evidence).detect(
            "\u306d\u3053", "ja"
        )

        self.assertIsNotNone(detected)
        assert detected is not None
        self.assertEqual(detected.source_language, "ja")
        self.assertEqual(detected.target_language, "en")
        self.assertEqual(evidence.calls, [])

    def test_japanese_target_accepts_exact_jmdict_kanji_form(self) -> None:
        evidence = _FakeJapaneseTextEvidence({"\u732b"})
        detected = _detector_without_lingua_match(evidence=evidence).detect(
            "\u732b", "ja"
        )

        self.assertIsNotNone(detected)
        assert detected is not None
        self.assertEqual(evidence.calls, ["\u732b"])

    def test_japanese_target_rejects_han_text_without_exact_jmdict_form(
        self,
    ) -> None:
        text = "\u4e0d\u77e5\u9053\u6709\u6ca1\u6709\u529e\u6cd5"
        evidence = _FakeJapaneseTextEvidence()

        detected = _detector_without_lingua_match(evidence=evidence).detect(text, "ja")

        self.assertIsNone(detected)
        self.assertEqual(evidence.calls, [text])

    def test_japanese_target_falls_back_to_english_for_unknown_latin_text(self) -> None:
        detected = _detector_without_lingua_match(
            evidence=_FakeJapaneseTextEvidence()
        ).detect("hello", "ja")

        self.assertIsNotNone(detected)
        assert detected is not None
        self.assertEqual(detected.target_language, "ja")

    def test_chinese_target_treats_han_text_as_chinese_without_jmdict(
        self,
    ) -> None:
        evidence = _FakeJapaneseTextEvidence()

        detected = _detector_without_lingua_match(evidence=evidence).detect(
            "\u52d9\u5be6", "zh"
        )

        self.assertIsNotNone(detected)
        assert detected is not None
        self.assertEqual(evidence.calls, [])


def _detector_without_lingua_match(
    *,
    evidence: "_FakeJapaneseTextEvidence",
) -> LanguageDirectionDetector:
    return LanguageDirectionDetector(
        translation_languages(evidence=evidence), NoLanguageMatch()
    )


class _FakeJapaneseTextEvidence:
    def __init__(self, exact_entries: set[str] | None = None) -> None:
        self.exact_entries = exact_entries or set()
        self.calls: list[str] = []

    def has_exact_entry(self, text: str) -> bool:
        self.calls.append(text)
        return text in self.exact_entries
