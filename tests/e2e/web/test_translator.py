"""Translator concurrency contracts with real templates and browser JavaScript."""

from pathlib import Path
import unittest

from jinja2 import Environment, FileSystemLoader, select_autoescape

from tests.e2e.web.test_profiles_registration import (
    _browser_unavailable,
    expect,
    sync_playwright,
)


WEB = Path(__file__).resolve().parents[3] / "anki_builder_app/interfaces/web"


class TranslatorConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            _browser_unavailable("playwright is not installed")
        cls.playwright = sync_playwright().start()
        try:
            cls.browser = cls.playwright.chromium.launch()
        except Exception as exc:
            cls.playwright.stop()
            _browser_unavailable(str(exc))

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.requests = []
        template = Environment(
            loader=FileSystemLoader(WEB / "templates"),
            autoescape=select_autoescape(),
        ).get_template("translate.html")
        html = template.render(
            translator_context="fixture-profile",
            translation_language_options=(("zh", "Chinese"), ("ja", "Japanese")),
            selected_language="zh",
            csrf_token="fixture-token",
        )

        def route_request(route):
            if route.request.method == "POST":
                self.requests.append(route)
                self.page.evaluate("n => document.documentElement.dataset.heldPosts = n", len(self.requests))
            elif route.request.url.endswith("/static/translator.js"):
                route.fulfill(path=WEB / "static/translator.js", content_type="text/javascript")
            elif route.request.url.endswith("/translate"):
                route.fulfill(body=html, content_type="text/html")
            else:
                route.fulfill(body="")

        self.page.route("**/*", route_request)
        self.page.goto("http://translator.test/translate")
        self.message = self.page.locator("#translator-message")
        self.send = self.page.get_by_role("button", name="Send", exact=True)
        self.clear = self.page.locator("#translator-clear")
        self.thread = self.page.locator("#translator-thread")

    def post(self, button):
        expected_count = len(self.requests) + 1
        button.click()
        expect(self.page.locator("html")).to_have_attribute("data-held-posts", str(expected_count))

    def submit(self):
        self.message.fill("first draft")
        self.post(self.send)

    def settle(self, *, body="<article>Translated</article>", failure=False):
        if failure:
            self.requests[-1].abort()
        else:
            self.requests[-1].fulfill(body=body, content_type="text/html")

    def test_clear_fences_late_success_and_failure_without_releasing_duplicate_guard(self):
        for failure in (False, True):
            with self.subTest(failure=failure):
                self.submit()
                self.clear.click()
                self.page.locator("#translator-form").dispatch_event("submit")
                self.settle(failure=failure)
                expect(self.send).to_be_enabled()
                expect(self.thread).to_be_empty()
                self.assertEqual(len(self.requests), 1 + int(failure))
                self.assertIsNone(self.page.evaluate(
                    "sessionStorage.getItem('anki_builder.translator.thread.v3')"
                ))

    def test_completion_preserves_edited_draft_and_clears_unchanged_draft(self):
        self.submit()
        self.message.fill("second draft")
        self.settle()
        expect(self.send).to_be_enabled()
        expect(self.message).to_have_value("second draft")
        self.submit()
        self.settle()
        expect(self.send).to_be_enabled()
        expect(self.message).to_have_value("")

    def test_pending_write_blocks_clear_and_duplicate_submission_and_restores_idle_snapshot(self):
        self.thread.evaluate("""thread => thread.innerHTML = '<form action="/translate/add" method="post" data-translator-action="append"><button type="submit">Add to Anki</button></form>'""")
        add = self.thread.get_by_role("button", name="Add to Anki")
        self.post(add)
        expect(self.clear).to_be_disabled()
        expect(self.page.locator("#translator-status")).to_contain_text("Saving to Anki")
        self.clear.dispatch_event("click")
        self.thread.locator("form").dispatch_event("submit")
        expect(self.thread.locator("form")).to_be_visible()
        self.settle(body="<article>Saved</article>")
        expect(self.clear).to_be_enabled()
        expect(self.thread.get_by_role("button", name="Add to Anki")).to_be_enabled()
        self.assertEqual(len(self.requests), 1)
        saved = self.page.evaluate("sessionStorage.getItem('anki_builder.translator.thread.v3')")
        self.assertNotIn("Saving", saved)
        self.assertNotIn("aria-busy", saved)
        self.page.reload()
        expect(self.thread.get_by_role("button", name="Add to Anki")).to_be_enabled()

    def test_language_change_during_translation_preserves_draft_for_next_request(self):
        language = self.page.locator("#translator-language")
        for return_to_original in (False, True):
            with self.subTest(return_to_original=return_to_original):
                language.select_option("zh")
                self.submit()
                language.select_option("ja")
                if return_to_original:
                    language.select_option("zh")
                selected = "zh" if return_to_original else "ja"

                self.settle()
                expect(self.send).to_be_enabled()
                expect(self.message).to_have_value("first draft")
                expect(language).to_have_value(selected)
                expect(self.thread).to_contain_text("Translated")

                # The retained draft can be submitted again without editing it.
                self.post(self.send)
                self.settle()
                expect(self.send).to_be_enabled()
                expect(self.message).to_have_value("")
                expect(language).to_have_value(selected)
                self.clear.click()

    def test_overlapping_saves_keep_clear_blocked_until_both_requests_settle(self):
        for first_index, first_fails in ((0, False), (0, True), (1, False), (1, True)):
            with self.subTest(first_index=first_index, first_fails=first_fails):
                self.thread.evaluate("""thread => thread.innerHTML = `
                    <form id="save-first" action="/translate/add" method="post" data-translator-action="append">
                      <button type="submit">Add first</button>
                    </form>
                    <form id="save-second" action="/translate/add" method="post" data-translator-action="append">
                      <button type="submit">Add second</button>
                    </form>`""")
                forms = [self.thread.locator("#save-first"), self.thread.locator("#save-second")]
                buttons = [form.get_by_role("button") for form in forms]
                request_count = len(self.requests)
                for button in buttons:
                    self.post(button)
                    expect(button).to_be_disabled()
                requests = self.requests[-2:]
                remaining_index = 1 - first_index

                if first_fails:
                    requests[first_index].abort()
                else:
                    requests[first_index].fulfill(body="<article>Saved first result</article>")
                expect(buttons[first_index]).to_be_enabled()
                expect(buttons[remaining_index]).to_be_disabled()
                expect(self.clear).to_be_disabled()
                expect(self.page.locator("#translator-status")).to_contain_text("Saving to Anki")
                self.clear.dispatch_event("click")
                forms[remaining_index].dispatch_event("submit")
                expect(forms[remaining_index]).to_be_visible()

                if first_fails:
                    requests[remaining_index].fulfill(body="<article>Saved last result</article>")
                else:
                    requests[remaining_index].abort()
                expect(buttons[remaining_index]).to_be_enabled()
                expect(self.clear).to_be_enabled()
                expect(self.page.locator("#translator-status")).to_be_empty()
                expect(self.thread).to_contain_text("Saved")
                expect(self.thread.get_by_role("alert")).to_contain_text("Check your deck before trying again")
                self.assertEqual(len(self.requests), request_count + 2)
                self.clear.click()
                expect(self.thread).to_be_empty()

    def test_error_is_plain_text_and_storage_failure_does_not_hide_success(self):
        self.page.evaluate("""() => {
            window.fetch = () => Promise.reject(new Error('<img src=x onerror=alert(1)>'));
        }""")
        self.message.fill("draft")
        self.send.click()
        expect(self.thread.get_by_role("alert")).to_contain_text("<img src=x")
        self.assertEqual(self.thread.locator("img").count(), 0)
        self.page.reload()
        self.page.evaluate("""() => {
            Storage.prototype.setItem = () => { throw new Error('quota'); };
            Storage.prototype.removeItem = () => { throw new Error('disabled'); };
        }""")
        self.submit()
        self.settle()
        expect(self.send).to_be_enabled()
        expect(self.message).to_have_value("")
        expect(self.thread).to_contain_text("Translated")
        self.clear.click()
        expect(self.thread).to_be_empty()

    def test_lost_save_response_keeps_transcript_and_warns_before_retry(self):
        self.thread.evaluate("""thread => thread.innerHTML = '<form action="/translate/add" method="post" data-translator-action="append"><button type="submit">Add to Anki</button></form>'""")
        with self.page.expect_request(lambda request: request.method == "POST"):
            self.thread.get_by_role("button", name="Add to Anki").click()
        expect(self.clear).to_be_disabled()
        self.settle(failure=True)
        expect(self.clear).to_be_enabled()
        expect(self.thread.get_by_role("alert")).to_contain_text("Check your deck before trying again")
        expect(self.thread.get_by_role("button", name="Add to Anki")).to_be_enabled()
        self.assertEqual(len(self.requests), 1)
