"""Recover real review queues and present media already owned by the collection."""

import importlib.util
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import wave


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class ReviewRecoveryTests(unittest.TestCase):
    def test_review_survives_lost_response_reload_and_changed_guided_queue(self):
        from playwright.sync_api import expect, sync_playwright

        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        from tests.helpers.web_server import RunningWebServer

        with TemporaryDirectory() as directory, sync_playwright() as pw:
            with RunningWebServer(create_app(LocalCollection(Path(directory)))) as server:
                browser = pw.chromium.launch()
                try:
                    page = browser.new_page(viewport={"width": 1280, "height": 720})
                    page.goto(server.base_url)
                    page.get_by_role("button", name="Language lab", exact=True).click()
                    page.get_by_role("button", name="Show Shanghainese path").click()
                    page.get_by_role("button", name="Shanghainese: Hello and goodbye").click()
                    page.locator("#path-start").click()
                    expect(page.locator("#deck-current")).to_have_text("Shanghainese · Hello and goodbye")
                    expect(page.locator("#deck-options")).to_be_hidden()
                    expect(page.locator("#reveal")).to_be_enabled()
                    page.keyboard.press("Space")
                    expect(page.frame_locator("#card").locator(".example-reading")).to_have_text("zy sio lin a, non ho!")
                    for width, height in ((1280, 720), (390, 844), (844, 390)):
                        page.set_viewport_size({"width": width, "height": height})
                        for interval in page.locator("#ratings small").all():
                            expect(interval).to_be_in_viewport(ratio=1)
                    deck_list = page.request.get(server.base_url + "/api/decks").json()
                    parent = next(deck for deck in deck_list if deck["name"] == "Language Lab")
                    self.assertEqual(4, parent["cards"])

                    def lose_saved_response(route):
                        self.assertEqual(200, route.fetch().status)
                        route.abort()

                    page.route("**/api/answer", lose_saved_response)
                    page.keyboard.press("3")
                    expect(page.locator("#status")).to_contain_text("rating could not be confirmed")
                    expect(page.locator("#ratings")).to_be_hidden()
                    self.assertEqual(1, page.request.get(server.base_url + "/api/progress").json()["reviews"])
                    page.unroute("**/api/answer")

                    page.reload()
                    expect(page.locator("#deck-current")).to_have_text("Shanghainese · Hello and goodbye")
                    expect(page.locator("#reveal")).to_be_enabled()
                    other = browser.new_page()
                    try:
                        other.goto(server.base_url)
                        other.get_by_role("button", name="Language lab", exact=True).click()
                        other.get_by_role("button", name="Spanish: Hello and goodbye").click()
                        other.locator("#path-start").click()
                        expect(other.locator("#reveal")).to_be_enabled()
                        page.locator("#reveal").click()
                        expect(page.locator("#status")).to_contain_text("This guided queue changed.")
                        expect(page.locator("#ratings")).to_be_hidden()
                        page.locator("#return-to-lesson").click()
                        expect(page.locator("#path-lesson-title")).to_have_text("Hello and goodbye")
                        expect(page.locator("#path-lesson-language")).to_contain_text("Shanghainese")
                    finally:
                        other.close()
                finally:
                    browser.close()

    def test_anki_image_and_recording_play_in_study_and_preview(self):
        from playwright.sync_api import expect, sync_playwright

        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        from tests.helpers.web_server import RunningWebServer

        with TemporaryDirectory() as directory, sync_playwright() as pw:
            collection = LocalCollection(Path(directory))
            collection.open()
            try:
                deck = next(item for item in collection.create_deck("Media practice") if item["name"] == "Media practice")
                collection.add_note(deck["id"], "Basic", {
                    "Front": 'Recognize this <img src="diagram%20one.svg" alt="Diagram">',
                    "Back": 'A square [sound:square.wav]',
                }, [])
                media = collection.collection.media
                media.write_data("diagram one.svg", b'<svg xmlns="http://www.w3.org/2000/svg" width="30" height="30"><rect width="30" height="30"/></svg>')
                buffer = BytesIO()
                with wave.open(buffer, "wb") as audio:
                    audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                    audio.writeframes(b"\x00\x00" * 1600)
                media.write_data("square.wav", buffer.getvalue())
            finally:
                collection.close()

            with RunningWebServer(create_app(collection)) as server:
                for engine in ("chromium", "webkit"):
                    with self.subTest(engine=engine):
                        browser = getattr(pw, engine).launch()
                        try:
                            page = browser.new_page()
                            page.goto(server.base_url)
                            page.set_default_timeout(7000)
                            page.locator("#deck-drawer > summary").click()
                            page.get_by_role("button", name="Local sample", exact=True).click()
                            page.locator("#deck-drawer > summary").click()
                            page.get_by_role("button", name="Media practice", exact=True).click()
                            prompt = page.frame_locator("#card")
                            expect(prompt.get_by_alt_text("Diagram")).to_have_js_property("naturalWidth", 30)
                            page.locator("#reveal").click()
                            expect(prompt.locator("body")).to_contain_text("A square")
                            expect(prompt.locator("body")).not_to_contain_text("[anki:play")
                            clip = page.get_by_role("button", name="Play recording")
                            with page.expect_response(lambda response: "name=square.wav" in response.url) as recording:
                                clip.click()
                            self.assertEqual("audio/wav", recording.value.headers["content-type"])
                            expect(clip).to_have_attribute("aria-pressed", "false")
                            expect(page.locator("#card-audio .audio-status")).to_be_empty()

                            page.get_by_role("button", name="Browse", exact=True).click()
                            page.locator(".card-link").click()
                            expect(page.frame_locator("#preview-card").get_by_alt_text("Diagram")).to_have_js_property("naturalWidth", 30)
                            page.locator("#flip-preview").click()
                            expect(page.locator("#preview-card-audio").get_by_role("button", name="Play recording")).to_be_visible()
                            self.assertEqual(0, page.request.get(server.base_url + "/api/progress").json()["reviews"])
                        finally:
                            browser.close()
