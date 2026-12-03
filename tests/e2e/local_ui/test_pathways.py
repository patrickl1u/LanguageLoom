"""Aligned language lanes remain stable as visibility and native progress change."""

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class PathwayBrowserTests(unittest.TestCase):
    def test_lanes_visibility_lessons_and_independent_progress(self):
        from playwright.sync_api import expect, sync_playwright
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        from tests.helpers.web_server import RunningWebServer
        with sync_playwright() as pw:
            for engine, width in (("chromium", 1440), ("chromium", 390), ("webkit", 390)):
                with self.subTest(engine=engine, width=width), TemporaryDirectory() as directory:
                    browser = getattr(pw, engine).launch()
                    try:
                        with RunningWebServer(create_app(LocalCollection(Path(directory)))) as server:
                            page = browser.new_page(viewport={"width": width, "height": 1000})
                            page.set_default_timeout(7000)
                            errors = []
                            page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
                            page.on("dialog", lambda dialog: dialog.accept())
                            try:
                                page.goto(server.base_url)
                                page.get_by_role("button", name="Language lab", exact=True).click()
                                expect(page.locator(".pathway-row")).to_have_count(30)
                                expect(page.locator(".path-node")).to_have_count(120)
                                self.assertFalse(page.locator("#lab-vocabulary").evaluate("el => el.open"))
                                self.assertEqual([], page.request.get(server.base_url + "/api/language-sets").json()["sets"])
                                original = page.locator(".pathway-row").evaluate_all("rows => rows.map(row => [row.dataset.module, row.dataset.depth])")
                                page.get_by_role("button", name="Hide English path").click()
                                expect(page.locator('.path-node[data-language="en"]')).to_have_count(0)
                                page.get_by_role("button", name="Show French path").click()
                                expect(page.locator('.path-node[data-language="fr"]')).to_have_count(30)
                                self.assertEqual(original, page.locator(".pathway-row").evaluate_all("rows => rows.map(row => [row.dataset.module, row.dataset.depth])"))
                                aligned = page.locator(".pathway-row").evaluate_all("rows => rows.every(row => { const nodes = [...row.querySelectorAll('.path-node')]; return nodes.every(n => Math.abs(n.getBoundingClientRect().top - nodes[0].getBoundingClientRect().top) < 1); })")
                                self.assertTrue(aligned)
                                page.reload()
                                page.get_by_role("button", name="Language lab", exact=True).click()
                                expect(page.get_by_role("button", name="Show English path")).to_be_visible()
                                expect(page.get_by_role("button", name="Hide French path")).to_be_visible()
                                page.get_by_role("button", name="Spanish: Hello and goodbye", exact=True).click()
                                expect(page.locator("#path-lesson-title")).to_have_text("Hello and goodbye")
                                expect(page.locator("#path-lesson-words")).to_contain_text("hola")
                                page.get_by_role("button", name="Start lesson", exact=True).click()
                                expect(page.locator("#study-view")).to_be_visible()
                                expect(page.frame_locator("#card").locator("body")).to_contain_text("hola")
                                expect(page.locator("#ratings")).to_be_hidden()
                                page.get_by_role("button", name="Show answer", exact=True).click()
                                expect(page.frame_locator("#card").locator("p.reading:not(.example-reading)")).to_contain_text("ˈola")
                                expect(page.frame_locator("#card").locator(".context")).to_contain_text("Hola")
                                expect(page.frame_locator("#card").locator(".example-reading")).not_to_be_empty()
                                for label in ("Again", "Hard", "Good", "Easy"):
                                    expect(page.get_by_role("button", name=label).locator("small")).not_to_be_empty()
                                page.get_by_role("button", name="Good").click()
                                page.get_by_role("button", name="Language lab", exact=True).click()
                                spanish = page.get_by_role("button", name="Spanish: Hello and goodbye", exact=True)
                                expect(spanish).to_contain_text("1 / 4 practiced")
                                expect(page.get_by_role("button", name="Chinese: Hello and goodbye", exact=True)).to_contain_text("0 / 4 practiced")
                                page.get_by_role("button", name="French: Hello and goodbye", exact=True).click()
                                page.get_by_role("button", name="Start lesson", exact=True).click()
                                expect(page.frame_locator("#card").locator("body")).to_contain_text("bonjour")
                                page.get_by_role("button", name="Language lab", exact=True).click()
                                expect(page.get_by_role("button", name="Spanish: Hello and goodbye", exact=True)).to_contain_text("1 / 4 practiced")
                                path = page.request.get(server.base_url + "/api/pathway").json()
                                self.assertEqual(10, len(path["chapters"]))
                                self.assertEqual(4, path["modules"][0]["lessons"]["fr"]["cards"])
                                self.assertEqual(1, path["modules"][0]["lessons"]["es"]["reviews"])
                                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                                self.assertEqual([], errors)
                            finally:
                                page.close()
                    finally:
                        browser.close()
