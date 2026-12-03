"""Browse context and browser preferences through the real local boundary."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import importlib.util

from playwright.sync_api import expect, sync_playwright

from tests.helpers.web_server import RunningWebServer


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class WorkspacePreferencesTests(unittest.TestCase):
    def test_hierarchy_lesson_scope_and_saved_preferences(self):
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection

        with sync_playwright() as pw:
            for engine, width in (("chromium", 1440), ("chromium", 390), ("webkit", 390)):
                with self.subTest(engine=engine, width=width), TemporaryDirectory() as directory:
                    collection = LocalCollection(Path(directory))
                    collection.open()
                    collection.add_demo()
                    lesson = collection.pathway()["modules"][0]
                    collection.prepare_lesson(lesson["id"], "es", False)
                    collection.close()
                    browser = getattr(pw, engine).launch()
                    try:
                        with RunningWebServer(create_app(collection)) as server:
                            page = browser.new_page(viewport={"width": width, "height": 900})
                            errors = []
                            page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
                            page.goto(server.base_url)
                            page.get_by_role("button", name="Browse", exact=True).click()
                            expect(page.locator("#browse-lesson option")).to_have_count(31)
                            if width < 740:
                                page.locator("#deck-drawer > summary").click()
                            page.get_by_role("button", name="Demo::Travel", exact=True).click()
                            expect(page.locator("#browse-context")).to_contain_text("Demo › Travel")
                            expect(page.locator("#card-rows")).to_contain_text("Demo › Travel")
                            if width < 740:
                                page.locator("#deck-drawer > summary").click()
                            page.get_by_role("button", name="All decks", exact=True).click()
                            page.locator("#browse-lesson").select_option(lesson["id"])
                            expect(page.locator(".lesson-context").first).to_contain_text(lesson["title"])
                            page.get_by_role("button", name="Settings", exact=True).click()
                            expect(page.locator("[data-account-status]")).to_contain_text("reviews save to this device")
                            page.get_by_label("Audio speed").select_option("0.75")
                            page.get_by_role("button", name="Browse", exact=True).click()
                            page.get_by_role("dialog", name="Discard browser preferences?").get_by_role("button", name="Cancel").click()
                            expect(page.locator("#settings-view")).to_be_visible()
                            page.get_by_label("Default progress period").select_option("7")
                            page.get_by_role("button", name="Save preferences", exact=True).click()
                            expect(page.locator("[data-settings-state]")).to_have_text("Saved in this browser.")
                            page.reload()
                            page.get_by_role("button", name="Settings", exact=True).click()
                            expect(page.get_by_label("Audio speed")).to_have_value("0.75")
                            expect(page.get_by_label("Default progress period")).to_have_value("7")
                            page.get_by_role("button", name="Progress", exact=True).click()
                            expect(page.locator("#period")).to_have_value("7")
                            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                            self.assertEqual([], errors)
                    finally:
                        browser.close()
