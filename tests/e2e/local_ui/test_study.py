"""Exercise the actual browser and native scheduler at desktop and touch widths."""

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class LocalStudyBrowserTests(unittest.TestCase):
    def test_browse_edit_move_delete_undo_and_progress_on_desktop_and_mobile(self) -> None:
        from playwright.sync_api import expect, sync_playwright

        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        from tests.helpers.web_server import RunningWebServer

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                for width, height in ((1440, 1000), (390, 844)):
                    with self.subTest(width=width), TemporaryDirectory() as directory:
                        collection = LocalCollection(Path(directory))
                        collection.open()
                        collection.add_demo()
                        collection.close()
                        with RunningWebServer(create_app(collection)) as server:
                            page = browser.new_page(viewport={"width": width, "height": height})
                            page.set_default_timeout(7000)
                            try:
                                page.goto(server.base_url)
                                page.get_by_role("button", name="Browse", exact=True).click()
                                page.get_by_role("button", name="Good morning", exact=True).click()
                                page.get_by_role("button", name="Show back", exact=True).click()
                                expect(page.frame_locator("#preview-card").locator("body")).to_contain_text("friendly greeting")
                                if not page.locator("#deck-drawer").evaluate("el => el.open"):
                                    page.locator("#note-editor > summary").click()
                                page.locator('#note-fields textarea[data-field="Front"]').fill("Updated greeting")
                                page.get_by_role("button", name="Progress", exact=True).click()
                                page.get_by_role("dialog", name="Discard note changes?").get_by_role("button", name="Cancel").click()
                                expect(page.locator("#browse-view")).to_be_visible()
                                expect(page.locator('#note-fields textarea[data-field="Front"]')).to_have_value("Updated greeting")
                                page.get_by_role("button", name="Preview changes", exact=True).click()
                                expect(page.frame_locator("#preview-card").locator("body")).to_contain_text("Updated greeting")
                                page.get_by_role("button", name="Save changes", exact=True).click()
                                expect(page.get_by_role("status")).to_contain_text("Note saved")
                                page.get_by_role("checkbox", name="Select Updated greeting", exact=True).check()
                                page.get_by_role("button", name="Move cards", exact=True).click()
                                dialog = page.get_by_role("dialog")
                                dialog.get_by_label("Destination deck").select_option(label="Default")
                                dialog.get_by_role("button", name="Move cards", exact=True).click()
                                expect(page.get_by_role("status")).to_contain_text("Moved 1")
                                page.get_by_label("Search cards").fill('"A return ticket"')
                                page.get_by_role("button", name="Search", exact=True).click()
                                expect(page.locator(".card-link")).to_have_count(2)
                                page.locator("#card-rows input[type=checkbox]").first.check()
                                page.get_by_role("button", name="Delete notes...", exact=True).click()
                                expect(page.get_by_role("dialog")).to_contain_text("all 2 generated card(s)")
                                page.get_by_role("dialog").get_by_role("button", name="Cancel").click()
                                expect(page.locator(".card-link")).to_have_count(2)
                                page.get_by_role("button", name="Delete notes...", exact=True).click()
                                page.locator("#confirm-delete").click()
                                expect(page.locator(".card-link")).to_have_count(0)
                                page.locator("#undo").click()
                                expect(page.locator(".card-link")).to_have_count(2)
                                page.get_by_role("button", name="Progress", exact=True).click()
                                expect(page.locator("#activity-summary")).to_contain_text("8 answers")
                                expect(page.locator("#progress-note")).to_contain_text("8 of these review events")
                                expect(page.locator("#activity-chart .day")).to_have_count(30)
                                if not page.locator("#deck-drawer").evaluate("el => el.open"):
                                    page.locator("#deck-drawer > summary").click()
                                page.get_by_role("button", name="Local sample", exact=False).click()
                                page.get_by_role("button", name="Deck options", exact=True).click()
                                page.get_by_role("dialog").get_by_label("New cards per day").fill("3")
                                page.get_by_role("button", name="Save deck options", exact=True).click()
                                expect(page.get_by_role("status")).to_contain_text("Deck limits saved")
                                page.get_by_role("button", name="Add note", exact=True).click()
                                add = page.locator("#add-dialog")
                                add.get_by_label("Note type").select_option("Cloze")
                                add.locator("textarea").first.fill("Missing cloze syntax")
                                add.get_by_role("button", name="Save note").click()
                                expect(add.get_by_role("alert")).to_have_text("A cloze note needs a {{c1::hidden text}} deletion.")
                                expect(add.locator("textarea").first).to_have_value("Missing cloze syntax")
                                add.get_by_label("Note type").select_option("Basic")
                                page.locator('#add-fields textarea[data-field="Front"]').fill("Browser-created card")
                                page.locator('#add-fields textarea[data-field="Back"]').fill("Verified")
                                page.locator("#add-tags").fill("browser")
                                page.get_by_role("button", name="Save note", exact=True).click()
                                expect(page.get_by_role("status")).to_contain_text("Saved note with 1 card")
                                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                            finally:
                                page.close()
            finally:
                browser.close()

    def test_review_and_deck_creation_at_desktop_and_mobile_widths(self) -> None:
        from playwright.sync_api import expect, sync_playwright

        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        from tests.helpers.web_server import RunningWebServer

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                for width, height in ((1280, 850), (390, 844)):
                    with self.subTest(width=width), TemporaryDirectory() as directory:
                        with RunningWebServer(create_app(LocalCollection(Path(directory)))) as server:
                            page = browser.new_page(viewport={"width": width, "height": height})
                            try:
                                page.goto(server.base_url)
                                if not page.locator("#deck-drawer").evaluate("el => el.open"):
                                    page.locator("#deck-drawer > summary").click()
                                page.get_by_role("button", name="Local sample").click()
                                expect(page.get_by_role("button", name="Show answer")).to_be_visible()
                                expect(page.frame_locator("#card").locator("body")).to_contain_text("A small beginning")
                                page.get_by_role("button", name="Show answer").click()
                                expect(page.frame_locator("#card").locator("body")).to_contain_text("One card at a time.")
                                page.get_by_role("button", name="Good").click()
                                expect(page.frame_locator("#card").locator("body")).to_contain_text("Where does review history live?")
                                if not page.locator("#deck-drawer").evaluate("el => el.open"):
                                    page.locator("#deck-drawer > summary").click()
                                page.locator(".deck-drawer-content > details > summary").click()
                                page.get_by_label("New deck", exact=True).fill("Browser deck")
                                page.get_by_role("button", name="Create deck").click()
                                page.get_by_role("button", name="Browser deck").click()
                                expect(page.get_by_role("status")).to_contain_text("Nothing due right now")
                                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                                page.reload()
                                if not page.locator("#deck-drawer").evaluate("el => el.open"):
                                    page.locator("#deck-drawer > summary").click()
                                expect(page.get_by_role("button", name="Browser deck")).to_be_visible()
                            finally:
                                page.close()
            finally:
                browser.close()
