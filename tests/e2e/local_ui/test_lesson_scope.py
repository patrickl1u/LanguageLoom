"""Cumulative default and lesson-only views reuse the same native cards."""

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class LessonScopeBrowserTests(unittest.TestCase):
    def test_toggle_sync_persistence_and_native_study_scope(self):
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
                            page = browser.new_page(viewport={"width": width, "height": 844})
                            page.set_default_timeout(7000)
                            page.on("dialog", lambda dialog: dialog.accept())
                            try:
                                page.goto(server.base_url)
                                page.get_by_role("button", name="Language lab", exact=True).click()
                                expect(page.locator("#path-cumulative")).to_be_checked()
                                page.get_by_role("button", name="Spanish: Keep a conversation going", exact=True).click()
                                expect(page.locator("#path-lesson-cumulative")).to_be_checked()
                                expect(page.locator("#path-lesson-words li")).to_have_count(10)
                                page.locator("#path-lesson-cumulative").uncheck()
                                expect(page.locator("#path-lesson-words li")).to_have_count(6)
                                expect(page.locator("#path-lesson-progress")).to_contain_text("Lesson only")
                                page.locator("#path-browse").click()
                                draft = page.get_by_role("dialog", name="Keep a conversation going")
                                draft.locator("#path-cards-list button").first.click()
                                expect(draft.get_by_role("status")).to_have_text("Card 1 of 6")
                                expect(draft.get_by_role("button", name="Previous", exact=True)).to_be_disabled()
                                draft.get_by_role("button", name="Hide meaning").click()
                                draft.get_by_role("button", name="Next", exact=True).click()
                                expect(draft.get_by_role("status")).to_have_text("Card 2 of 6")
                                expect(draft.get_by_role("button", name="Show meaning")).to_be_visible()
                                draft.get_by_role("button", name="Previous", exact=True).click()
                                expect(draft.get_by_role("status")).to_have_text("Card 1 of 6")
                                draft.get_by_role("button", name="Back to lesson").click()
                                page.get_by_role("button", name="Close lesson", exact=True).click()
                                expect(page.locator("#path-cumulative")).not_to_be_checked()
                                page.reload()
                                page.get_by_role("button", name="Language lab", exact=True).click()
                                expect(page.locator("#path-cumulative")).not_to_be_checked()
                                page.get_by_role("button", name="Spanish: Keep a conversation going", exact=True).click()
                                page.get_by_role("button", name="Start lesson", exact=True).click()
                                expect(page.locator("#study-view")).to_be_visible()
                                data = page.request.get(server.base_url + "/api/pathway").json()
                                before = set(data["modules"][1]["lessons"]["es"]["card_ids"])
                                self.assertEqual(6, len(before))
                                self.assertEqual(0, data["modules"][0]["lessons"]["es"]["cards"])
                                page.get_by_role("button", name="Language lab", exact=True).click()
                                page.locator("#path-cumulative").check()
                                page.get_by_role("button", name="Spanish: Keep a conversation going", exact=True).click()
                                expect(page.locator("#path-lesson-words li")).to_have_count(10)
                                page.get_by_role("button", name="Start lesson", exact=True).click()
                                expect(page.locator("#study-view")).to_be_visible()
                                after = page.request.get(server.base_url + "/api/pathway").json()
                                self.assertEqual(before, set(after["modules"][1]["lessons"]["es"]["card_ids"]))
                                self.assertEqual(4, after["modules"][0]["lessons"]["es"]["cards"])
                                self.assertTrue(all(m["lessons"]["es"]["reviews"] == 0 for m in after["modules"]))
                                page.get_by_role("button", name="Language lab", exact=True).click()
                                page.get_by_role("button", name="Spanish: Keep a conversation going", exact=True).click()
                                page.get_by_role("button", name="Preview cards", exact=True).click()
                                preview = page.locator("#path-cards-dialog")
                                position = preview.locator("#path-cards-position")
                                previous = preview.get_by_role("button", name="Previous", exact=True)
                                following = preview.get_by_role("button", name="Next", exact=True)
                                card = preview.frame_locator("iframe").locator("body")
                                expect(position).to_have_text("Card 1 of 10")
                                expect(previous).to_be_disabled()
                                expect(card.locator(".word")).not_to_be_empty()
                                first_word = card.locator(".word").inner_text()
                                preview.get_by_role("button", name="Show meaning", exact=True).click()
                                following.click()
                                expect(position).to_have_text("Card 2 of 10")
                                expect(card.locator(".word")).not_to_have_text(first_word)
                                expect(preview.get_by_role("button", name="Hide meaning", exact=True)).to_be_visible()
                                expect(page.locator("#browse-view")).to_be_hidden()
                                previous.click()
                                expect(position).to_have_text("Card 1 of 10")
                                expect(card.locator(".word")).to_have_text(first_word)
                                preview.get_by_role("button", name="Back to lesson").click()
                                page.locator("#path-browse").click()
                                expect(page.locator(".card-link")).to_have_count(10)
                                expect(page.locator("#search")).to_have_value("")
                                expect(page.locator("#delete")).to_be_disabled()
                                if width < 740:
                                    page.locator("#deck-drawer > summary").click()
                                page.get_by_role("button", name="Local sample", exact=True).click()
                                expect(page.locator(".card-link")).to_have_count(3)
                                expect(page.locator("#search")).to_have_value("")
                                self.assertEqual(0, page.request.get(server.base_url + "/api/progress").json()["reviews"])
                                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                            finally:
                                page.close()
                    finally:
                        browser.close()


    def test_browse_cards_cross_result_pages_without_recording_reviews(self):
        from playwright.sync_api import expect, sync_playwright
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        from tests.helpers.web_server import RunningWebServer

        with TemporaryDirectory() as directory, sync_playwright() as pw:
            collection = LocalCollection(Path(directory))
            collection.open()
            try:
                collection.prepare_lesson("storytelling.reflection", "wuu")
            finally:
                collection.close()
            with RunningWebServer(create_app(collection)) as server:
                browser = pw.chromium.launch()
                try:
                    page = browser.new_page()
                    page.goto(server.base_url)
                    page.get_by_role("button", name="Language lab", exact=True).click()
                    page.get_by_role("button", name="Show Shanghainese path").click()
                    page.locator('button[data-module="storytelling.reflection"][data-language="wuu"]').click()
                    page.locator("#path-browse").click()
                    rows = page.locator(".card-link")
                    expect(rows).to_have_count(30)
                    preview = page.get_by_role("region", name="Card preview")
                    position = preview.locator("#preview-position")
                    expect(position).to_have_text("Card 1 of 91")
                    last_on_page = rows.last.inner_text()
                    rows.last.click()
                    expect(position).to_have_text("Card 30 of 91")
                    page.get_by_label("Search cards").fill("unsubmitted search text")
                    preview.get_by_role("button", name="Next card", exact=True).click()
                    expect(position).to_have_text("Card 31 of 91")
                    expect(page.locator("#page-label")).to_contain_text("Page 2")
                    expect(rows.first).to_have_text(page.locator("#inspector-title").inner_text())
                    preview.get_by_role("button", name="Previous card", exact=True).click()
                    expect(position).to_have_text("Card 30 of 91")
                    expect(page.locator("#inspector-title")).to_have_text(last_on_page)
                    next_page = page.get_by_role("button", name="Next page", exact=True)
                    for number in (2, 3, 4):
                        next_page.click()
                        expect(page.locator("#page-label")).to_contain_text(f"Page {number} of 4")
                    rows.last.click()
                    expect(position).to_have_text("Card 91 of 91")
                    expect(preview.get_by_role("button", name="Next card", exact=True)).to_be_disabled()
                    self.assertEqual(0, page.request.get(server.base_url + "/api/progress").json()["reviews"])
                finally:
                    browser.close()
