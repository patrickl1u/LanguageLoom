"""Translation layout, contextual readings and lossless Discord pagination."""

from anki_builder_app.content.translation import TranslationReading
from tests.helpers.translation import language_info
from dataclasses import replace
import unittest

from anki_builder_app.content.translation import TranslationResult
from anki_builder_app.interfaces.discord.presentation.budget import fit_discord_payload
from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter
from anki_builder_app.interfaces.discord.presentation.translation import translation_payloads
from tests.helpers.japanese_translation import TranslationProviderPeer, japanese_translation_workflow


class TranslationPresentationTests(unittest.TestCase):
    def setUp(self):
        self.provider = TranslationProviderPeer()
        self.workflow = japanese_translation_workflow(self.provider)
        self.japanese = ChineseDisplayFormatter("traditional", "ja")

    def render(self, text):
        result = self.workflow.translate_message(text, "ja")
        return translation_payloads(result, self.japanese)[0].embeds[0]

    def test_verified_spelling_preview_is_immediate_without_partial_original_reading(self):
        embed = self.render("小说家")
        self.assertEqual(embed.description, "小说家\n\nnovelist\n\nSuggested Japanese spelling: **小説家**\n小（しょう）説（せつ）家（か）\nRomaji: shousetsuka\n\nChoose **Use 小説家** for a private corrected translation. This does not add a card.")
        self.assertEqual(embed.footer, "Japanese · Japanese → English")
        self.assertEqual(self.provider.calls, [("小说家", "en-US", "JA")])

    def test_confirmation_guidance_uses_each_verified_spelling(self):
        for original, corrected, reading, romaji in (
            ("小说家", "小説家", "小（しょう）説（せつ）家（か）", "shousetsuka"),
            ("图书馆", "図書館", "図（と）書（しょ）館（かん）", "toshokan"),
        ):
            with self.subTest(original=original):
                embed = self.render(original)
                self.assertIn(f"Suggested Japanese spelling: **{corrected}**", embed.description)
                self.assertIn(reading, embed.description)
                self.assertIn(f"Romaji: {romaji}", embed.description)
                self.assertIn(
                    f"Choose **Use {corrected}** for a private corrected translation. This does not add a card.",
                    embed.description,
                )
                self.assertTrue(embed.description.startswith(original + "\n\n"))

    def test_confirmation_guidance_is_absent_without_a_suggestion(self):
        for text in ("小説家", "今日", "𠮷田"):
            with self.subTest(text=text):
                description = self.render(text).description
                self.assertNotIn("Choose **Use", description)
                self.assertNotIn("This does not add a card.", description)

    def test_known_words_irregular_groups_and_okurigana_are_copyable(self):
        for text, expected in (("小説家", "小（しょう）説（せつ）家（か）"), ("今日", "今日（きょう）"), ("大人", "大人（おとな）"), ("食べる", "食（た）べる")):
            with self.subTest(text=text):
                embed = self.render(text)
                self.assertTrue(embed.description.startswith(expected + "\nRomaji: "))
                self.assertEqual(embed.description.count("novelist"), 1)

    def test_english_to_japanese_has_one_target_and_actual_direction(self):
        self.provider.output = "小説家"
        result = self.workflow.translate_message("novelist", "ja")
        embed = translation_payloads(result, self.japanese)[0].embeds[0]
        self.assertEqual(embed.description, "小（しょう）説（せつ）家（か）\nRomaji: shousetsuka")
        self.assertEqual(embed.footer, "Japanese · English → Japanese")
        self.assertEqual(result.source_text_for_anki, "小説家")

    def test_missing_alignment_keeps_whole_word_known_reading(self):
        class Missing:
            def segments(self, text, reading):
                return ()
        self.workflow = workflow_with_alignment(Missing())
        self.assertTrue(self.render("小説家").description.startswith("小説家（しょうせつか）"))

    def test_chinese_modes_format_before_budgeting_and_preserve_pinyin_and_destinations(self):
        result = TranslationResult(source_language=language_info('zh'), target_language=language_info('en'), study_language=language_info("zh"), translated_text="[學習](https://example.test/學習)", source_text_for_anki="學習", reading=TranslationReading("學習", "學習 / 学习 (xué xí)"))
        for mode, expected in (("both", "學習 / 学习"), ("simplified", "学习"), ("traditional", "學習")):
            with self.subTest(mode=mode):
                embed = translation_payloads(result, ChineseDisplayFormatter(mode, "zh"))[0].embeds[0]
                self.assertIn(expected + " (xué xí)", embed.description)
                self.assertIn("https://example.test/學習", embed.description)
                self.assertEqual(embed.footer, "Chinese · Chinese → English")
        self.assertEqual(result.source_text_for_anki, "學習")

    def test_long_text_is_lossless_links_and_annotation_are_not_split_or_truncated(self):
        result = self.workflow.translate_message("小説家" * 400, "ja")
        result = replace(result, translated_text="[learn](https://example.test/學習) " * 300)
        payloads = translation_payloads(result, self.japanese)
        self.assertGreater(len(payloads), 1)
        text = "".join(payload.embeds[0].description for payload in payloads)
        self.assertEqual(text.count("小（しょう）説（せつ）家（か）"), 400)
        self.assertEqual(text.count("[learn](https://example.test/學習)"), 300)
        for payload in payloads:
            self.assertEqual(fit_discord_payload(payload), payload)
            self.assertLessEqual(len(payload.embeds[0].description), 4096)
            self.assertEqual(payload.embeds[0].description.count("（"), payload.embeds[0].description.count("）"))
        self.assertEqual(result.source_text_for_anki, "小説家" * 400)

    def test_unknown_text_has_one_coarse_notice_and_no_guessed_romaji(self):
        embed = self.render("𠮷田")
        self.assertIn("𠮷田", embed.description)
        self.assertNotIn("Romaji:", embed.description)
        self.assertNotIn("Reading unavailable for:", embed.description)
        self.assertNotIn("Suggested Japanese", embed.description)


# Construct the application workflow explicitly, retaining its real direction
# detection and translation provider; only the external alignment port changes.
def workflow_with_alignment(alignment):
    from anki_builder_app.content.translation.workflow import LanguageDirectionDetector, TranslationWorkflow
    from anki_builder_app.composition.audio_provider import AudioProvider
    from anki_builder_app.content.translation.detection import LinguaTextLanguageIdentifier
    from tests.unit.languages.ja.analysis.test_reading_hints import reading_service
    readings = replace(reading_service(), alignment=alignment)
    from anki_builder_app.languages.ja.translation import JmDictJapaneseTextEvidence
    from anki_builder_app.languages.ja.sources.jmdict import JapaneseJmDictSource, InstalledJamdictClientFactory
    languages = AudioProvider().translation_languages(JmDictJapaneseTextEvidence(JapaneseJmDictSource(InstalledJamdictClientFactory())), readings)
    return TranslationWorkflow(LanguageDirectionDetector(languages, LinguaTextLanguageIdentifier(languages)), TranslationProviderPeer(), languages)


class TranslationExtensionPresentationTests(unittest.TestCase):
    def test_plain_third_language_preserves_direction_links_and_pagination(self):
        from tests.helpers.translation import spanish_translation_language, translation_languages, NoLanguageMatch
        from anki_builder_app.content.translation import LanguageDirectionDetector, TranslationWorkflow
        languages = translation_languages(extra=(spanish_translation_language(),))
        provider = TranslationProviderPeer()
        provider.output = "¡Hola! [learn](https://example.test/學習) " * 250
        workflow = TranslationWorkflow(LanguageDirectionDetector(languages, NoLanguageMatch()), provider, languages)
        result = workflow.translate_message("hello", "es")
        payloads = translation_payloads(result, ChineseDisplayFormatter("simplified", "es"))
        self.assertEqual("".join(payload.embeds[0].description for payload in payloads), provider.output.strip())
        self.assertGreater(len(payloads), 1)
        for payload in payloads:
            self.assertEqual(fit_discord_payload(payload), payload)
            self.assertTrue(payload.embeds[0].footer.startswith("Spanish · English → Spanish · "))
