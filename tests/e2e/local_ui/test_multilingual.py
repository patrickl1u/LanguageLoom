"""Real browser flows for shared notes and independently scheduled language decks."""

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class MultilingualBrowserTests(unittest.TestCase):
    def test_create_switch_review_expand_and_keep_sets_isolated(self):
        from playwright.sync_api import expect, sync_playwright
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        from tests.helpers.web_server import RunningWebServer

        with sync_playwright() as pw:
            for engine, width, height in [("chromium", 1440, 1000), ("chromium", 390, 844), ("webkit", 390, 844)]:
                with self.subTest(engine=engine, width=width), TemporaryDirectory() as directory:
                    browser = getattr(pw, engine).launch()
                    try:
                        with RunningWebServer(create_app(LocalCollection(Path(directory)))) as server:
                            page = browser.new_page(viewport={"width": width, "height": height})
                            page.set_default_timeout(7000)
                            errors = []
                            page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
                            page.add_init_script("""
                                window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
                                window.spoken = [];
                                window.audioCanceled = 0;
                                Object.defineProperty(window, 'speechSynthesis', {value: {
                                    getVoices: () => ['es-ES', 'en-US', 'zh-CN', 'ja-JP', 'fr-FR'].map(lang => ({lang})),
                                    speak: utterance => window.spoken.push({text: utterance.text, lang: utterance.lang}),
                                    cancel: () => window.audioCanceled++,
                                }});
                            """)
                            page.goto(server.base_url)
                            page.get_by_role("button", name="Language lab", exact=True).click()
                            page.locator("#lab-vocabulary").evaluate("el => el.open = true")
                            expect(page.locator("#lab-empty")).to_be_visible()
                            page.locator("#lab-create-panel summary").click()
                            page.get_by_role("button", name="Create language set", exact=True).click()
                            page.get_by_role("dialog", name="Create vocabulary set?").get_by_role("button", name="Create set").click()
                            expect(page.locator("#lab-set-summary")).to_have_text("6 shared notes / 24 cards / 4 directions")
                            expect(page.frame_locator("#lab-card").locator("body")).to_contain_text("agua")
                            audio = page.locator("#lab-card-audio")
                            audio.get_by_role("button", name="Listen in Spanish: agua", exact=True).click()
                            self.assertEqual([{"text": "agua", "lang": "es-ES"}], page.evaluate("window.spoken"), errors)
                            page.locator("#lab-flip").click()
                            self.assertGreater(page.evaluate("window.audioCanceled"), 0)
                            audio.get_by_role("button", name="Listen in Chinese: 水", exact=True).click()
                            self.assertEqual({"text": "水", "lang": "zh-CN"}, page.evaluate("window.spoken.at(-1)"))
                            audio.get_by_role("button", name="Listen in Japanese: 水", exact=True).click()
                            self.assertEqual({"text": "水", "lang": "ja-JP"}, page.evaluate("window.spoken.at(-1)"))
                            audio.get_by_role("button", name="Listen in Japanese: 水", exact=True).click()
                            expect(audio.get_by_role("button", name="Listen in Japanese: 水", exact=True)).to_have_text("Listen in Japanese: 水")
                            page.evaluate("window.savedVoices = speechSynthesis.getVoices; speechSynthesis.getVoices = () => [{lang: 'fr-FR'}]")
                            audio.get_by_role("button", name="Listen in Chinese: 水", exact=True).click()
                            expect(audio).to_contain_text("No Chinese voice is available on this device.")
                            page.evaluate("speechSynthesis.getVoices = window.savedVoices")
                            references = page.frame_locator("#lab-card").locator("details.references")
                            expect(references).to_have_attribute("open", "")
                            expect(references.locator('strong[lang="zh"]')).to_be_visible()
                            expect(references.locator('strong[lang="ja"]')).to_be_visible()
                            expect(page.frame_locator("#lab-card").locator(".meaning-check")).to_contain_text("Water")
                            page.frame_locator("#lab-card").get_by_text("Other languages", exact=True).click()
                            expect(references).not_to_have_attribute("open", "")
                            page.frame_locator("#lab-card").get_by_text("Other languages", exact=True).click()
                            expect(references).to_have_attribute("open", "")
                            for text in ("English", "water", "Chinese", "Japanese"):
                                expect(page.frame_locator("#lab-card").locator("body")).to_contain_text(text)
                            page.get_by_role("button", name="Chinese comprehension", exact=True).click()
                            expect(page.locator("#lab-route")).to_contain_text("Chinese comprehension")
                            expect(page.frame_locator("#lab-card").locator("body")).to_contain_text("Chinese")
                            page.get_by_role("button", name="Spanish comprehension", exact=True).click()
                            page.get_by_role("button", name="Study this language", exact=True).click()
                            expect(page.locator("#status")).to_have_text("Spanish / Comprehension")
                            expect(page.locator("#comprehension-guidance")).to_have_count(0)
                            expect(page.locator("#comprehension-rubric")).to_have_count(0)
                            page.get_by_role("button", name="Show answer", exact=True).click()
                            expect(page.locator("#status")).to_have_text("Spanish / Answer")
                            expect(page.frame_locator("#card").locator(".grading")).to_have_count(0)
                            reference = page.frame_locator("#card").locator("details.references")
                            expect(reference).to_have_attribute("open", "")
                            expect(reference.locator('strong[lang="ja"]')).to_be_visible()
                            page.frame_locator("#card").get_by_text("Other languages", exact=True).click()
                            expect(reference).not_to_have_attribute("open", "")
                            page.get_by_role("button", name="Good").click()
                            page.get_by_role("button", name="Language lab", exact=True).click()
                            expect(page.locator("#lab-deck-stats")).to_contain_text("1 saved reviews")
                            page.get_by_role("button", name="Add French", exact=True).click()
                            page.get_by_role("dialog", name="Add French?").get_by_role("button", name="Add French").click()
                            expect(page.locator("#lab-set-summary")).to_have_text("6 shared notes / 30 cards / 5 directions")
                            expect(page.locator("#lab-deck-stats")).to_contain_text("1 saved reviews")
                            expect(page.get_by_role("button", name="French comprehension", exact=True)).to_contain_text("0 reviews")
                            expect(page.get_by_role("button", name="French included", exact=True)).to_be_disabled()
                            page.locator("#lab-flip").click()
                            expect(page.frame_locator("#lab-card").locator("body")).to_contain_text("French")
                            page.locator("#lab-create-panel summary").click()
                            page.get_by_label("Sample vocabulary").select_option("travel")
                            page.get_by_role("button", name="Create language set", exact=True).click()
                            page.get_by_role("dialog", name="Create vocabulary set?").get_by_role("button", name="Create set").click()
                            expect(page.locator("#lab-set-summary")).to_have_text("6 shared notes / 24 cards / 4 directions")
                            page.get_by_label("Vocabulary set", exact=True).select_option(label="Everyday essentials")
                            expect(page.locator("#lab-set-summary")).to_have_text("6 shared notes / 30 cards / 5 directions")
                            page.get_by_role("button", name="Chinese comprehension", exact=True).click()
                            page.get_by_role("button", name="Browse shared notes", exact=True).click()
                            expect(page.locator(".card-link")).to_have_count(6)
                            page.locator(".card-link").first.click()
                            expect(page.locator("#sibling-warning")).to_contain_text("5 card(s)")
                            page.get_by_role("button", name="Language lab", exact=True).click()
                            page.get_by_role("button", name="View deck progress", exact=True).click()
                            expect(page.locator("#status")).to_contain_text("6 cards")
                            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                            self.assertEqual([], errors)
                            page.close()
                    finally:
                        browser.close()

    def test_existing_sets_update_only_after_confirmation_without_recreating_cards(self):
        from playwright.sync_api import expect, sync_playwright
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        from anki_builder_app.interfaces.local_ui.multilingual import CONFIG_KEY
        from tests.helpers.web_server import RunningWebServer

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                for width in (1440, 390):
                    with self.subTest(width=width), TemporaryDirectory() as directory:
                        collection = LocalCollection(Path(directory))
                        collection.open()
                        collection.create_language_set("Existing vocabulary", "everyday", ["es", "en", "zh", "ja"])
                        before = collection.language_sets()["sets"][0]
                        col = collection.collection
                        registry = col.get_config(CONFIG_KEY)
                        model = col.models.get(registry[0]["model_id"])
                        for template, lang in zip(model["tmpls"], before["languages"], strict=True):
                            template["name"] = lang["name"] + " prompt"
                            template["qfmt"] = "{{" + lang["name"] + "}}"
                            template["afmt"] = "{{Meaning}}"
                        col.models.update_dict(model)
                        registry[0].pop("layout_version")
                        col.set_config(CONFIG_KEY, registry, undoable=True)
                        collection.close()
                        with RunningWebServer(create_app(collection)) as server:
                            page = browser.new_page(viewport={"width": width, "height": 1000})
                            page.set_default_timeout(7000)
                            try:
                                page.goto(server.base_url)
                                page.get_by_role("button", name="Language lab", exact=True).click()
                                page.locator("#lab-vocabulary").evaluate("el => el.open = true")
                                expect(page.locator("#lab-upgrade")).to_be_enabled()
                                expect(page.locator("#lab-study")).to_be_disabled()
                                confirmation = page.get_by_role("dialog", name="Update card layouts?")
                                page.locator("#lab-upgrade").click()
                                confirmation.get_by_role("button", name="Cancel").click()
                                expect(page.locator("#lab-upgrade")).to_be_enabled()
                                page.locator("#lab-upgrade").click()
                                confirmation.get_by_role("button", name="Update layouts").click()
                                expect(page.locator("#lab-upgrade")).to_be_hidden()
                                expect(page.locator("#lab-study")).to_be_enabled()
                                expect(page.frame_locator("#lab-card").locator("body")).to_contain_text("Spanish")
                                after = page.request.get(server.base_url + "/api/language-sets").json()["sets"][0]
                                self.assertEqual(before["entries"], after["entries"])
                                self.assertEqual(before["languages"], after["languages"])
                                self.assertEqual(24, after["cards"])
                            finally:
                                page.close()
            finally:
                browser.close()
