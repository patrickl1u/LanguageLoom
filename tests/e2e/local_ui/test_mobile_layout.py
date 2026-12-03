"""Phone layout uses one page scroller and keeps card content script-free."""

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class MobileLayoutTests(unittest.TestCase):
    def test_phone_map_and_card_backs_fit_without_nested_scrollers(self):
        from playwright.sync_api import expect, sync_playwright
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        from tests.helpers.web_server import RunningWebServer
        with sync_playwright() as pw:
            for engine, width, device in (("chromium", 320, None), ("chromium", 390, None),
                                           ("webkit", 390, "iPhone 13"), ("chromium", 412, "Pixel 7")):
                with self.subTest(engine=engine, width=width, device=device), TemporaryDirectory() as directory:
                    collection = LocalCollection(Path(directory))
                    collection.open()
                    collection.create_language_set("Phone words", "everyday", ["es", "en", "zh", "ja"])
                    collection.close()
                    browser = getattr(pw, engine).launch()
                    try:
                        with RunningWebServer(create_app(collection)) as server:
                            page = browser.new_page(**(pw.devices[device] if device else {"viewport": {"width": width, "height": 844}}))
                            page.set_default_timeout(7000)
                            try:
                                page.goto(server.base_url)
                                page.get_by_role("button", name="Language lab", exact=True).click()
                                expect(page.locator(".path-node")).to_have_count(120)
                                first_top = page.locator(".path-node").first.evaluate("el => el.getBoundingClientRect().top")
                                self.assertLess(first_top, 520, "First lesson should appear on the first phone screen")
                                self.assertTrue(page.locator("#path-scroll").evaluate("el => el.scrollWidth <= el.clientWidth + 1"))
                                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                                page.locator("#deck-drawer > summary").click()
                                self.assertTrue(page.locator("#decks").evaluate("el => el.scrollHeight <= el.clientHeight + 1"))
                                page.locator("#deck-drawer > summary").click()
                                page.locator("#lab-vocabulary > summary").click()
                                page.locator("#lab-flip").click()
                                expect(page.frame_locator("#lab-card").locator('strong[lang="ja"]')).to_be_visible()
                                page.wait_for_function("""() => {
                                  const f = document.querySelector('#lab-card');
                                  const d = f.contentDocument;
                                  return d && f.clientHeight >= d.documentElement.scrollHeight - 2;
                                }""")
                                back_height = page.locator("#lab-card").evaluate("el => el.clientHeight")
                                page.locator("#lab-flip").click()
                                page.wait_for_function("() => document.querySelector('#lab-card').clientHeight < 240")
                                self.assertGreater(back_height, page.locator("#lab-card").evaluate("el => el.clientHeight"))
                                page.get_by_role("button", name="Study this language", exact=True).click()
                                page.get_by_role("button", name="Show answer", exact=True).click()
                                page.wait_for_function("""() => {
                                  const f = document.querySelector('#card');
                                  return f.contentDocument?.documentElement && f.clientHeight >= f.contentDocument.documentElement.scrollHeight - 2;
                                }""")
                                self.assertEqual("repeat(4, 1fr)", page.locator("#ratings").evaluate("el => getComputedStyle(el).getPropertyValue('--rating-columns').trim()"))
                                self.assertLessEqual(page.locator("#ratings").evaluate("el => el.clientHeight"), 58)
                                page.get_by_role("button", name="Browse", exact=True).click()
                                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"))
                                self.assertTrue(page.locator(".table-scroll").evaluate("el => el.scrollHeight <= el.clientHeight + 1"))
                                page.locator(".card-link").first.click()
                                page.get_by_role("button", name="Show back", exact=True).click()
                                page.wait_for_function("""() => {
                                  const f = document.querySelector('#preview-card');
                                  return f.contentDocument?.documentElement && f.clientHeight >= f.contentDocument.documentElement.scrollHeight - 2;
                                }""")
                            finally:
                                page.close()
                    finally:
                        browser.close()

    def test_auto_sized_cards_cannot_execute_scripts_or_load_network_resources(self):
        from playwright.sync_api import expect, sync_playwright
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        from tests.helpers.web_server import RunningWebServer
        with TemporaryDirectory() as directory:
            collection = LocalCollection(Path(directory))
            collection.open()
            deck = next(d for d in collection.decks() if d["name"] == "Local sample")
            collection.add_note(deck["id"], "Basic", {"Front": "Isolation test", "Back": (
                '<script>parent.document.body.dataset.cardScript="executed"</script>'
                '<img src="https://example.invalid/blocked" onerror="parent.document.body.dataset.cardEvent=1">'
                '<details open><summary>References</summary>' + '<p>More content</p>' * 30 + '</details>'
            )}, [])
            collection.close()
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                try:
                    with RunningWebServer(create_app(collection)) as server:
                        page = browser.new_page(viewport={"width": 390, "height": 844})
                        requests = []
                        page.route("https://example.invalid/**", lambda route: (requests.append(route.request.url), route.abort()))
                        page.goto(server.base_url)
                        page.get_by_role("button", name="Browse", exact=True).click()
                        page.get_by_role("button", name="Isolation test", exact=True).click()
                        page.get_by_role("button", name="Show back", exact=True).click()
                        expect(page.frame_locator("#preview-card").locator("summary")).to_be_visible()
                        page.wait_for_function("() => document.querySelector('#preview-card').clientHeight > 500")
                        self.assertFalse(page.locator("#preview-card").evaluate("el => el.sandbox.contains('allow-scripts')"))
                        self.assertIsNone(page.locator("body").get_attribute("data-card-script"))
                        self.assertIsNone(page.locator("body").get_attribute("data-card-event"))
                        self.assertEqual([], requests)
                finally:
                    browser.close()
