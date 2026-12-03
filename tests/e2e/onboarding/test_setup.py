"""Browser-level Tailnet onboarding and VNC keyboard flows."""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from anki_builder_app.interfaces.onboarding.app import create_app
from anki_builder_app.persistence.bootstrap import initialize_runtime_database
from anki_builder_app.registration.models import RegistrationResetTicket
from anki_builder_app.registration.cookies import encode_vnc_cookie
from anki_builder_app.registration.ports import RegistrationRepository
from anki_builder_app.user_onboarding.repository import OnboardingRepository
from tests.helpers.web_server import RunningWebServer, free_port

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover - exercised only without dev dependencies
    expect = None
    sync_playwright = None


class OnboardingSetupE2ETests(unittest.TestCase):
    """Verify the capability-authenticated setup flow in a real browser."""

    @classmethod
    def setUpClass(cls) -> None:
        if sync_playwright is None:
            _browser_unavailable("playwright is not installed")
        cls._playwright = sync_playwright().start()
        try:
            cls._browser = cls._playwright.chromium.launch()
        except Exception as exc:
            cls._playwright.stop()
            _browser_unavailable(f"Playwright Chromium is not installed: {exc}")

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "_browser"):
            cls._browser.close()
        if hasattr(cls, "_playwright"):
            cls._playwright.stop()

    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp_dir.cleanup)
        runtime_dir = Path(self._temp_dir.name)
        port = free_port()
        self._env = patch.dict(
            os.environ,
            {
                "ANKI_BUILDER_ENV": "test",
                "ANKI_BUILDER_RUNTIME_DIR": str(runtime_dir),
                "MEDIA_DIR": str(runtime_dir / "media"),
                "IMAGE_MAP_PATH": str(runtime_dir / "image_map.json"),
                "ANKI_DRY_RUN": "true",
                "ANKI_SYNC_QUEUE_ENABLED": "false",
                "ANKI_ONBOARDING_PUBLIC_BASE_URL": f"https://127.0.0.1:{port}",
                "ANKI_REGISTRATION_INSTANCES_JSON": (
                    '[{"id":"onboarding-registration",'
                    '"anki_connect_url":"http://registration:8765",'
                    '"vnc_host":"registration","vnc_port":5900},'
                    '{"id":"onboarding-registration-2",'
                    '"anki_connect_url":"http://registration-2:8765",'
                    '"vnc_host":"registration-2","vnc_port":5900}]'
                ),
            },
            clear=False,
        )
        self._env.start()
        self.addCleanup(self._env.stop)
        # Keyboard/setup composition does not require a real desktop or DNS.
        vnc = patch("anki_builder_app.interfaces.vnc_proxy.open_vnc_connection",
            new=AsyncMock(side_effect=OSError("synthetic desktop unavailable")))
        self.vnc_connect = vnc.start()
        self.addCleanup(vnc.stop)
        initialize_runtime_database()
        # Freeze only admission's injected clock, not browser/server time or auth.
        with patch("anki_builder_app.interfaces.onboarding.app.monotonic", return_value=0.0):
            app = create_app()
        registration = app.state.dishka_container.get(RegistrationRepository)
        self.registration = registration
        for instance_id in ("onboarding-registration", "onboarding-registration-2"):
            reset_claim = registration.claim_instance_cleanup(instance_id)
            reset_ticket = RegistrationResetTicket(instance_id, "deployment", "old-pod", "old-uid")
            registration.save_reset_ticket(reset_claim, reset_ticket)
            registration.complete_instance_replacement(reset_claim, reset_ticket, "new-uid")
        repository = app.state.dishka_container.get(OnboardingRepository)
        self.repository = repository
        requested = repository.request_access(
            discord_user_id=120000000000000101,
            display_name="Mobile Study User",
        )
        administrator = repository.identities.ensure_user_for_identity(
            "discord",
            "111111111111111111",
            "Administrator",
        )
        repository.approve(
            app_user_id=requested.app_user_id,
            approved_by_app_user_id=administrator.id,
        )
        self.claim = repository.issue_claim(
            app_user_id=requested.app_user_id,
            ttl_seconds=900,
        )
        self._server = RunningWebServer(app, port=port, tls_directory=runtime_dir)
        self._server.start()
        self.addCleanup(self._server.close)
        self.base_url = self._server.base_url
        self.context = self._browser.new_context(
            viewport={"width": 390, "height": 844},
            ignore_https_errors=True,
        )
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()

    def test_two_browsers_cannot_use_each_others_desktop_capability(self) -> None:
        other = self.repository.request_access(discord_user_id=222222222222222222,
                                               display_name="Second synthetic user")
        administrator = self.repository.identities.ensure_user_for_identity(
            "discord", "111111111111111111", "Administrator",
        )
        self.repository.approve(app_user_id=other.app_user_id, approved_by_app_user_id=administrator.id)
        other_claim = self.repository.issue_claim(app_user_id=other.app_user_id, ttl_seconds=900)
        second = self._browser.new_context(ignore_https_errors=True)
        self.addCleanup(second.close)
        browsers = ((self.context, self.page, self.claim), (second, second.new_page(), other_claim))
        capabilities = []
        desktop_hosts = []
        for context, page, claim in browsers:
            page.goto(f"{self.base_url}/claim/{claim}")
            page.get_by_role("button", name="Continue").click()
            expect(page.locator('input[name="csrf_token"]')).to_be_attached()
            cookie = next(item["value"] for item in context.cookies()
                          if item["name"] == "anki_builder_onboarding_session")
            owner = self.repository.resolve_browser_session(cookie)
            self.assertIsNotNone(owner)
            self.registration.request_session(app_user_id=owner.app_user_id, web_session_id=cookie)
            session = self.registration.accept_session(app_user_id=owner.app_user_id, web_session_id=cookie)
            self.assertTrue(session.started)
            capabilities.append(encode_vnc_cookie(session.session.id, session.token))
            desktop_hosts.append(session.instance.vnc_host)
        self.assertEqual(len(set(desktop_hosts)), 2)

        def try_vnc(context, page, capability):
            context.add_cookies([{
                "name": "anki_builder_onboarding_vnc", "value": capability,
                "url": self.base_url + "/", "secure": True, "httpOnly": True, "sameSite": "Strict",
            }])
            return page.evaluate('''() => new Promise((resolve, reject) => {
                const ws = new WebSocket(location.origin.replace('https:', 'wss:') + '/setup/vnc');
                const timer = setTimeout(() => { ws.close(); reject(new Error('VNC check timed out')); }, 5000);
                ws.onclose = event => { clearTimeout(timer); resolve(event.code); };
            })''')

        # Real HTTPS cookies, routes and SQLite authorization; only the TCP port is fake.
        for index, (context, page, _) in enumerate(browsers):
            self.assertEqual(try_vnc(context, page, capabilities[1 - index]), 1006)
        self.vnc_connect.assert_not_awaited()
        for index, (context, page, _) in enumerate(browsers):
            try_vnc(context, page, capabilities[index])
            self.assertEqual(self.vnc_connect.await_count, index + 1)
            self.assertEqual(self.vnc_connect.await_args.args[:2], (desktop_hosts[index], 5900))

    def test_mobile_claim_flow_mounts_shared_vnc_keyboard(self) -> None:
        self.page.goto(f"{self.base_url}/claim/{self.claim}")
        expect(
            self.page.get_by_role("heading", name="Continue Anki setup")
        ).to_be_visible()
        with self.page.expect_request(lambda req: req.method == "POST") as submitted:
            self.page.get_by_role("button", name="Continue").click()
        self.assertEqual(submitted.value.headers.get("origin"), self.base_url)
        self.assertEqual(submitted.value.headers.get("referer"), self.base_url + "/")

        expect(self.page.get_by_role("heading", name="Mobile Study User")).to_be_visible()
        cookies = [cookie for cookie in self.context.cookies() if cookie["name"].startswith("anki_builder_onboarding")]
        self.assertEqual(len(cookies), 2)
        self.assertTrue(all(cookie["secure"] and cookie["httpOnly"] and cookie["sameSite"] == "Strict" for cookie in cookies))
        csrf = self.page.locator('input[name="csrf_token"]').input_value()
        for origin in ("null", "https://foreign.example", ""):
            denied = self.page.request.post(f"{self.base_url}/setup/language",
                headers={"Origin": origin}, form={"csrf_token": csrf, "language_pack_id": "japanese", "deck_name": "Unwanted"})
            self.assertEqual(denied.status, 403)
        self.page.get_by_label("Initial language").select_option("japanese")
        self.page.get_by_label("Deck name").fill("Japanese::Mobile")
        self.page.get_by_role("button", name="Continue").click()

        expect(self.page.get_by_text("Initial study target selected")).to_be_visible()
        self.page.get_by_role("button", name="Open AnkiWeb Login").click()
        accept = self.page.get_by_role(
            "button",
            name="Accept Turn and Open AnkiWeb Login",
        )
        expect(accept).to_be_visible()
        accept.click()

        expect(self.page.get_by_text("AnkiWeb registration started")).to_be_visible()
        expect(self.page.locator("#registration-vnc-screen")).to_be_visible()
        expect(self.page.get_by_role("button", name="Open keyboard")).to_be_visible()
        expect(self.page.get_by_role("button", name="Open keyboard")).to_be_disabled()
        expect(self.page.locator("#registration-vnc-screen")).to_have_attribute(
            "data-vnc-ws",
            "/setup/vnc",
        )
        expect(self.page.locator("#registration-vnc-screen")).to_have_attribute(
            "data-vnc-timeout-seconds",
            re.compile(r"^[1-9][0-9]*$"),
        )

        controller = self.page.request.get(f"{self.base_url}/static/vnc_keyboard.js")
        self.assertTrue(controller.ok)
        self.assertIn("export function mountVncKeyboard", controller.text())

        layout = self.page.evaluate(
            """() => {
                const keyboard = document.querySelector('.vnc-keyboard');
                const screen = document.querySelector('#registration-vnc-screen');
                const keyboardBounds = keyboard.getBoundingClientRect();
                const screenBounds = screen.getBoundingClientRect();
                return {
                    keyboardBottom: keyboardBounds.bottom,
                    screenTop: screenBounds.top,
                    documentWidth: document.documentElement.scrollWidth,
                    viewportWidth: document.documentElement.clientWidth,
                };
            }"""
        )
        self.assertLessEqual(layout["keyboardBottom"], layout["screenTop"])
        self.assertLessEqual(layout["documentWidth"], layout["viewportWidth"])
        self.assertGreater(
            len(self._capture_screenshot("onboarding-vnc-keyboard-mobile.png")),
            1_000,
        )

    def test_status_poll_recovers_transient_failures_and_stops_on_expired_session(self) -> None:
        self.page.goto(f"{self.base_url}/health")
        self.page.clock.install(time=1_700_000_000)
        # Installing a clock still lets it advance in real time. Freeze it
        # before polling so a busy runner cannot consume the next response
        # before the intermediate queue-position assertion observes it.
        self.page.clock.pause_at(1_700_000_100)
        self.page.set_content('''<section data-registration-status-root
            data-registration-status-url="/setup/status"
            data-registration-status-state="waiting"
            data-registration-status-poll-seconds="5"></section>''')
        responses = [503, "network", "malformed", 200, 401]
        received: list[object] = []

        def status_response(route):
            outcome = responses.pop(0)
            received.append(outcome)
            if outcome == "network":
                route.abort()
            elif outcome == "malformed":
                route.fulfill(status=200, json={"unexpected": "value"})
            elif outcome == 200:
                route.fulfill(status=200, json={"state": "waiting", "position": 2})
            else:
                route.fulfill(status=outcome, json={"detail": "unavailable"})

        self.page.route("**/setup/status", status_response)
        self.page.add_script_tag(url=f"{self.base_url}/static/registration_queue.js")
        status = self.page.get_by_role("status")
        # All three transient responses render the same message. Count completed
        # renders so that each clock advance starts exactly one settled poll.
        status.evaluate("""node => {
            let count = 0;
            new MutationObserver(() => { node.dataset.pollCount = String(++count); })
                .observe(node, {childList: true});
        }""")
        for count, message in enumerate(["Reconnecting"] * 3 + ["Queue position: 2", "/setup"], start=1):
            self.page.clock.fast_forward(5000)
            expect(status).to_have_attribute("data-poll-count", str(count))
            expect(status).to_contain_text(message)
        self.page.clock.run_for(60000)
        self.assertEqual(received, [503, "network", "malformed", 200, 401])

    def test_public_openapi_is_not_exposed(self) -> None:
        self.assertEqual(self.page.request.get(f"{self.base_url}/openapi.json").status, 404)

    def test_throttled_claim_is_not_consumed(self) -> None:
        for _ in range(10):
            self.page.request.post(f"{self.base_url}/claim", headers={"Origin": self.base_url},
                form={"token": "invalid"}, max_redirects=0)
        rejected = self.page.request.post(f"{self.base_url}/claim", headers={"Origin": self.base_url},
            form={"token": self.claim}, max_redirects=0)
        self.assertEqual(rejected.status, 429)
        self.assertIn("request was not submitted", rejected.text())
        self.assertIn("retry-after", rejected.headers)
        session = self.repository.redeem_claim(self.claim, session_ttl_seconds=3600)
        self.assertEqual(session.request.display_name, "Mobile Study User")

    def test_polling_honors_bounded_retry_after_without_replaying_mutations(self) -> None:
        self.page.goto(f"{self.base_url}/health")
        self.page.clock.install()
        self.page.set_content('''<section data-registration-status-root
            data-registration-status-url="/setup/status"
            data-registration-status-state="waiting"
            data-registration-status-poll-seconds="5"></section>''')
        requests = []

        def respond(route):
            requests.append(route.request.method)
            if len(requests) == 1:
                route.fulfill(status=429, headers={"Retry-After": "99999"}, json={"detail": "busy"})
            else:
                route.fulfill(status=200, json={"state": "waiting", "position": 1})

        self.page.route("**/setup/status", respond)
        self.page.add_script_tag(url=f"{self.base_url}/static/registration_queue.js")
        self.page.clock.run_for(5001)
        expect(self.page.get_by_role("status")).to_contain_text("Checking again in 60 seconds")
        self.page.clock.run_for(59000)
        self.assertEqual(requests, ["GET"])
        self.page.clock.run_for(1001)
        expect(self.page.get_by_role("status")).to_contain_text("Queue position: 1")
        self.assertEqual(requests, ["GET", "GET"])

    def test_hung_status_fetch_is_bounded_and_pagehide_stops_retries(self) -> None:
        self.page.goto(f"{self.base_url}/health")
        self.page.clock.install()
        self.page.set_content('''<section data-registration-status-root
            data-registration-status-url="/setup/status"
            data-registration-status-state="waiting"
            data-registration-status-poll-seconds="5"></section>''')
        self.page.evaluate('''() => {
            window.polls = 0; window.activePolls = 0; window.maxActivePolls = 0;
            window.fetch = (_url, options) => new Promise((_resolve, reject) => {
                window.polls++; window.activePolls++;
                window.maxActivePolls = Math.max(window.maxActivePolls, window.activePolls);
                options.signal.addEventListener('abort', () => {
                    window.activePolls--;
                    reject(new DOMException('Aborted', 'AbortError'));
                }, {once: true});
            });
        }''')
        self.page.add_script_tag(url=f"{self.base_url}/static/registration_queue.js")
        self.page.clock.run_for(15001)
        expect(self.page.get_by_role("status")).to_contain_text("Reconnecting")
        self.assertEqual(self.page.evaluate("window.polls"), 1)
        self.page.clock.run_for(5001)
        self.assertEqual(self.page.evaluate("window.activePolls"), 1)
        self.page.evaluate("window.dispatchEvent(new Event('pagehide'))")
        self.page.clock.run_for(60000)
        self.assertEqual(self.page.evaluate("[window.polls, window.activePolls, window.maxActivePolls]"), [2, 0, 1])

    def _capture_screenshot(self, filename: str) -> bytes:
        screenshot = self.page.screenshot(full_page=True)
        output_dir = os.environ.get("ANKI_BUILDER_E2E_SCREENSHOT_DIR", "").strip()
        if output_dir:
            destination = Path(output_dir)
            destination.mkdir(parents=True, exist_ok=True)
            (destination / filename).write_bytes(screenshot)
        return screenshot


def _browser_unavailable(message: str) -> None:
    if os.environ.get("ANKI_BUILDER_REQUIRE_BROWSER_E2E", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        raise RuntimeError(message)
    raise unittest.SkipTest(message)


if __name__ == "__main__":
    unittest.main()
