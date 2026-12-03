"""Read-only audio progress polling with real templates and browser JavaScript."""

import json
from pathlib import Path
import unittest

from jinja2 import Environment, FileSystemLoader, select_autoescape

from anki_builder_app.interfaces.web.admin.audio_refresh import job_row
from anki_builder_app.interfaces.audio_refresh_presentation import STATE_LABELS
from tests.helpers.audio_refresh import audio_job
from tests.e2e.web.test_profiles_registration import _browser_unavailable, expect, sync_playwright


WEB = Path(__file__).resolve().parents[3] / "anki_builder_app/interfaces/web"


class AudioRefreshPollingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            _browser_unavailable("playwright is not installed")
        cls.playwright = sync_playwright().start()
        try:
            cls.browser = cls.playwright.chromium.launch()
        except Exception as error:
            cls.playwright.stop()
            _browser_unavailable(str(error))

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.clock.install()
        self.requests = []
        self.routes = []

    def open_page(self, *, detail=False):
        row = job_row(audio_job())
        template_name = "audio_refresh_detail.html" if detail else "audio_refresh.html"
        status_url = "/admin/audio-refresh/refresh-one/status" if detail else "/admin/audio-refresh/status?state=running&app_user_id=7&offset=25"
        template = Environment(loader=FileSystemLoader(WEB / "templates"), autoescape=select_autoescape()).get_template(template_name)
        html = template.render(
            job=row, jobs=[row], states=STATE_LABELS, status_url=status_url,
            state_filter="running", owner_filter="7", has_next=False,
            previous_url="/admin/audio-refresh?offset=0", next_url="/admin/audio-refresh?offset=50",
        )
        def route_request(route):
            if "/status" in route.request.url:
                self.requests.append(route.request)
                self.routes.append(route)
                self.page.evaluate("count => window.audioTestRequests = count", len(self.routes))
            elif route.request.url.endswith("/static/audio_refresh.js"):
                route.fulfill(path=WEB / "static/audio_refresh.js", content_type="text/javascript")
            elif route.request.url.endswith("/admin/audio-refresh"):
                route.fulfill(body=html, content_type="text/html")
            else:
                route.fulfill(body="")
        self.page.route("**/*", route_request)
        self.page.goto("http://audio.test/admin/audio-refresh")
        self.status = self.page.locator("[data-audio-refresh-status]")

    def tick(self):
        expected = len(self.routes) + 1
        with self.page.expect_request(lambda request: "/status" in request.url):
            self.page.clock.run_for(5001)
        self.page.wait_for_function("count => window.audioTestRequests >= count", arg=expected)

    def settle(self, payload, *, status=200):
        self.routes[-1].fulfill(body=json.dumps(payload), content_type="application/json", status=status)

    def test_filter_bound_polling_does_not_overlap_and_renders_text_safely(self):
        self.open_page()
        self.assertEqual(self.requests, [])
        self.tick()
        self.page.clock.run_for(7000)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0].method, "GET")
        self.assertTrue(self.requests[0].url.endswith("state=running&app_user_id=7&offset=25"))
        row = job_row(audio_job())
        row["deck_name"] = '<img src=x onerror="window.injected=true">'
        row["notes"] = "3 / 9"
        self.settle({"jobs": [row], "has_next": True})
        expect(self.page.locator("[data-audio-jobs]")).to_contain_text(row["deck_name"])
        expect(self.page.locator("[data-audio-jobs]")).to_contain_text("3 / 9")
        expect(self.page.locator("[data-audio-next]")).to_be_visible()
        self.assertEqual(self.page.locator("[data-audio-jobs] img").count(), 0)
        self.assertIsNone(self.page.evaluate("window.injected"))
        self.tick()
        self.assertEqual(len(self.requests), 2)
        self.settle({"jobs": [], "has_next": False})
        expect(self.page.locator("[data-audio-jobs]")).to_contain_text("No audio updates")

    def test_three_failed_reads_stop_polling_without_mutation(self):
        self.open_page()
        for attempt in range(3):
            self.tick()
            self.settle({}, status=503)
            expect(self.status).to_contain_text("paused" if attempt == 2 else "temporarily unavailable")
        self.page.clock.run_for(60000)
        self.assertEqual(len(self.requests), 3)
        self.assertTrue(all(request.method == "GET" for request in self.requests))

    def test_upload_pending_continues_until_sync_completion(self):
        self.open_page(detail=True)
        self.tick()
        row = job_row(audio_job(state="completed", generation_state="completed", sync_state="media_pending"))
        self.settle({"job": row})
        expect(self.page.locator('[data-audio-field="sync"]')).to_contain_text("Audio upload pending")
        self.tick()
        row = job_row(audio_job(state="completed", generation_state="completed", sync_state="synchronized"))
        self.settle({"job": row})
        expect(self.status).to_contain_text("settled")
        expect(self.page.locator('[data-audio-field="sync"]')).to_contain_text("Sync complete")
        self.page.clock.run_for(60000)
        self.assertEqual(len(self.requests), 2)

    def test_pagehide_discards_late_reply_and_deadline_stops_future_reads(self):
        self.open_page()
        self.tick()
        self.page.evaluate("window.dispatchEvent(new Event('pagehide'))")
        self.settle({"jobs": [], "has_next": False})
        self.page.clock.run_for(60000)
        expect(self.page.locator("[data-audio-jobs]")).to_contain_text("one")
        self.assertEqual(len(self.requests), 1)

    def test_fifteen_minute_budget_stops_before_a_new_request(self):
        self.open_page()
        # Advancing wall time also simulates a backgrounded browser waking later.
        self.page.clock.fast_forward(15 * 60 * 1000)
        expect(self.status).to_contain_text("paused after 15 minutes")
        self.assertEqual(self.requests, [])
