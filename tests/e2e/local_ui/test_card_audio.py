"""Playback must not move card content, audio controls or rating actions."""

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class CardAudioBrowserTests(unittest.TestCase):
    def test_play_stop_switch_and_finish_preserve_layout_on_both_card_sides(self):
        from playwright.sync_api import expect, sync_playwright
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        from tests.helpers.web_server import RunningWebServer

        geometry = """() => [...document.querySelectorAll('#card, #card-audio, #study-card-stage .card-audio, #reveal, #ratings button')]
            .filter(el => el.getClientRects().length).map(el => {
                const r = el.getBoundingClientRect();
                const sticky = el.closest('.review-actions');
                const y = sticky ? r.y - sticky.getBoundingClientRect().y : r.y + scrollY;
                return [el.id, el.textContent, r.x + scrollX, y, r.width, r.height];
            })"""
        aligned = """() => {
            const frame = document.querySelector('#card');
            const slots = [...frame.contentDocument.querySelectorAll('.inline-audio-slot')];
            const buttons = [...document.querySelectorAll('.inline-card-audio')];
            return slots.every((slot, i) => {
                const s = slot.getBoundingClientRect(), b = buttons[i].getBoundingClientRect();
                const f = frame.getBoundingClientRect();
                return Math.abs(f.x + s.x - b.x) < 1 && Math.abs(f.y + s.y - b.y) < 1;
            });
        }"""
        with sync_playwright() as pw:
            for engine, width, height in (("chromium", 1440, 900), ("chromium", 768, 1024),
                                          ("chromium", 390, 844), ("chromium", 320, 740),
                                          ("webkit", 390, 844)):
                with self.subTest(engine=engine, width=width), TemporaryDirectory() as directory:
                    collection = LocalCollection(Path(directory))
                    collection.open()
                    collection.create_language_set("Audio layout", "everyday", ["es", "en", "zh", "ja", "fr"])
                    collection.close()
                    browser = getattr(pw, engine).launch()
                    try:
                        with RunningWebServer(create_app(collection)) as server:
                            page = browser.new_page(viewport={"width": width, "height": height})
                            errors = []
                            page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
                            page.add_init_script("""
                                window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
                                Object.defineProperty(window, 'speechSynthesis', {value: {
                                    getVoices: () => ['es-ES', 'en-US', 'zh-CN', 'ja-JP', 'fr-FR'].map(lang => ({lang})),
                                    speak: utterance => window.lastUtterance = utterance,
                                    cancel: () => {},
                                }});
                            """)
                            page.goto(server.base_url)
                            page.get_by_role("button", name="Language lab", exact=True).click()
                            expect(page.locator(".pathway-row")).to_have_count(30)
                            expect(page.locator("#path-chapter")).to_have_count(0)
                            self.assertAlmostEqual(128 if width > 740 else 76, page.locator(".path-node").first.evaluate("el => el.getBoundingClientRect().height"), places=2)
                            page.locator("#lab-vocabulary").evaluate("el => el.open = true")
                            page.get_by_role("button", name="Study this language", exact=True).click()
                            expect(page.locator("#study-view")).to_be_visible()
                            expect(page.locator("#deck-drawer")).to_have_js_property("open", False)
                            wide = width >= 860 and width / height >= 4 / 3
                            stage = page.locator("#study-card-stage")
                            panel = page.locator("#card-audio")
                            for back in (False, True):
                                if back:
                                    page.get_by_role("button", name="Show answer", exact=True).click()
                                buttons = page.locator("#study-card-stage .card-audio")
                                expect(buttons).to_have_count(6 if back else 1)
                                page.wait_for_function("""() => {
                                    const frame = document.querySelector('#card');
                                    return frame.contentDocument?.body && frame.clientHeight >= frame.contentDocument.body.getBoundingClientRect().height;
                                }""")
                                if not back:
                                    self.assertLessEqual(page.locator("#reveal").evaluate("el => el.getBoundingClientRect().bottom"), height)
                                    self.assertGreaterEqual(page.locator(".workspace").evaluate("el => el.clientWidth"), width - 48)
                                if back:
                                    expect(panel.locator("button")).to_have_count(6 if wide else 2)
                                    expect(page.locator(".inline-card-audio")).to_have_count(0 if wide else 4)
                                    if wide:
                                        card_box, panel_box = page.locator("#card").bounding_box(), panel.bounding_box()
                                        self.assertGreaterEqual(panel_box["x"], card_box["x"] + card_box["width"])
                                        expect(page.frame_locator("#card").locator("body")).to_have_css("text-align", "left")
                                        expect(panel.get_by_role("button", name="Listen in Spanish: agua")).to_be_in_viewport()
                                    else:
                                        page.wait_for_function(aligned)
                                # Scroll once before measuring so button clicks need not reposition the page.
                                buttons.first.scroll_into_view_if_needed()
                                before = page.evaluate(geometry)
                                first = buttons.first
                                first.click()
                                expect(first).to_have_attribute("aria-pressed", "true")
                                word = page.frame_locator("#card").locator(".word").inner_text()
                                self.assertEqual(word, page.evaluate("window.lastUtterance.text"))
                                self.assertEqual(before, page.evaluate(geometry))
                                first.click()
                                expect(first).to_have_attribute("aria-pressed", "false")
                                self.assertEqual(before, page.evaluate(geometry))
                                first.click()
                                if back:
                                    buttons.nth(1).click()
                                    expect(first).to_have_attribute("aria-pressed", "false")
                                    expect(buttons.nth(1)).to_have_attribute("aria-pressed", "true")
                                    sentence = page.frame_locator("#card").locator(".context").inner_text()
                                    self.assertNotEqual(word, sentence)
                                    self.assertEqual(sentence, page.evaluate("window.lastUtterance.text"))
                                    self.assertEqual(before, page.evaluate(geometry))
                                page.evaluate("window.lastUtterance.onend()")
                                expect(page.locator('#study-card-stage [aria-pressed="true"]')).to_have_count(0)
                                self.assertEqual(before, page.evaluate(geometry))
                                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                            references = page.frame_locator("#card").get_by_text("Other languages", exact=True)
                            references.click()
                            expect(page.locator(".inline-card-audio:visible")).to_have_count(0)
                            expect(panel.get_by_role("button")).to_have_count(2)
                            references.click()
                            if wide:
                                reference_audio = panel.get_by_role("button", name="Listen in Japanese: 水")
                                reference_audio.click()
                                expect(reference_audio).to_have_attribute("aria-pressed", "true")
                                page.set_viewport_size({"width": width, "height": width})
                                expect(stage).not_to_have_attribute("data-side-audio", "")
                                expect(page.locator(".inline-card-audio:visible")).to_have_count(4)
                                page.wait_for_function(aligned)
                                expect(stage.get_by_role("button", name="Listen in Japanese: 水")).to_have_attribute("aria-pressed", "true")
                                page.set_viewport_size({"width": width, "height": height})
                                expect(reference_audio).to_have_attribute("aria-pressed", "true")
                            else:
                                expect(page.locator(".inline-card-audio:visible")).to_have_count(4)
                                page.set_viewport_size({"width": width + 20, "height": height - 60})
                                page.wait_for_function(aligned)
                            self.assertEqual([], errors)
                    finally:
                        browser.close()
